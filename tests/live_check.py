#!/usr/bin/env python3
"""Slack 实机验收（管理员 2026-10-17 方案第 1 条）：读真实线程，逐条检查人类 @ bot 之后
  ① 30 秒内有回执  ② 当队长时 60 秒内出进度条  ③ 没有 {:thought 内部思考泄漏  ④ 回执引用的是本条消息（不串台）
  ⑤ 🇨🇳 只出现在当时的队长身上：同一时段只有一个 bot 带旗（含进度条被改写的时刻）
用法：python3 tests/live_check.py <channel> <thread_ts> [--since <unix_ts>] [--json]
只读，不发消息。没有这份实机结果，不许说"通过"。"""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import captains

ACK_SEC, BAR_SEC = 30, 60
THOUGHT = re.compile(r"^\W{0,6}(?:\{:thought|<thought>|\[thought\])", re.I)  # 消息以思考块开头才算泄漏（引用不算）


def fetch(channel, ts):
    tok = captains._token("cursor")
    out, cursor = [], ""
    while True:
        p = {"channel": channel, "ts": ts, "limit": 200}
        if cursor: p["cursor"] = cursor
        r = captains.slack(tok, "conversations.replies", p)
        if not r.get("ok"): raise SystemExit(f"conversations.replies: {r.get('error')}")
        out += r.get("messages") or []
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor: return out


def strip(t):
    return re.sub(r"\s+", "", re.sub(r"<@U[A-Z0-9]+>", "", t or ""))


def check(channel, ts, since=0.0):
    ids = captains.bot_ids(); name = {v: k for k, v in ids.items()}
    msgs = sorted(fetch(channel, ts), key=lambda m: float(m["ts"]))
    humans = [m for m in msgs if m.get("user") not in name and not m.get("bot_id") and not m.get("subtype")]
    rows = []
    for i, h in enumerate(humans):
        t0 = float(h["ts"])
        if t0 < since: continue
        t1 = float(humans[i + 1]["ts"]) if i + 1 < len(humans) else 9e12
        captain_word = captains.detect(h.get("text") or "")
        for uid in dict.fromkeys(re.findall(r"<@(U[A-Z0-9]+)>", h.get("text") or "")):
            if uid not in name: continue
            mine = [m for m in msgs if m.get("user") == uid and t0 < float(m["ts"]) < t1]
            ack = mine[0] if mine else None
            ack_s = round(float(ack["ts"]) - t0) if ack else None
            bar = next((m for m in msgs if t0 < float(m["ts"]) < t1 and "任务进度" in (m.get("text") or "")), None)
            bar_s = round(float(bar["ts"]) - t0) if bar else None
            want_bar = bool(captain_word) and (captain_word == f"<@{uid}>" or captains.resolve(captain_word)[0] == uid)
            leak = any(THOUGHT.match(m.get("text") or "") for m in mine)
            ack_t = (ack or {}).get("text") or ""
            q = re.search(r"「(.+?)(?:…|」)", ack_t) if "收到" in ack_t[:80] else None  # 只看回执
            cross = bool(q) and not strip(h.get("text")).startswith(strip(q.group(1))[:12])
            fails = []
            if ack_s is None or ack_s > ACK_SEC: fails.append("回执超时" if ack else "无回复")
            if want_bar and (bar_s is None or bar_s > BAR_SEC): fails.append("进度条超时" if bar else "无进度条")
            if leak: fails.append("思考泄漏")
            if cross: fails.append("回执串台")
            rows.append({"ts": h["ts"], "bot": name[uid], "text": (h.get("text") or "")[:30], "ack_s": ack_s,
                         "bar_s": bar_s if want_bar else "-", "leak": leak, "cross": cross,
                         "ok": not fails, "fail": "、".join(fails)})
    leaks = [{"ts": m["ts"], "bot": name.get(m.get("user"), "?"), "text": (m.get("text") or "")[:40]}
             for m in msgs if m.get("user") in name and float(m["ts"]) >= since and THOUGHT.match(m.get("text") or "")]
    return rows, leaks


FLAGGED = re.compile(r"^\W{0,3}(?::cn:|🇨🇳)|^(?!我是)[^\n]{0,80}?(?::cn:|🇨🇳)\s*任务进度")  # 开头带旗，或进度条（标题｜🇨🇳 任务进度）


def flag_check(msgs, since=0.0):
    """⑤ 队长旗唯一：按人类点名（新的为准）推出每个时刻的队长，带旗的 bot 不是当时队长就算错。
    进度条会被 chat.update 改写，改写时刻也要查。"""
    ids = captains.bot_ids(); name = {v: k for k, v in ids.items()}
    d = captains.default(); cap = d.get("user_id") or ""
    events = []
    for m in msgs:
        u = m.get("user")
        if u not in name and not m.get("bot_id") and not m.get("subtype"):
            w = captains.detect(m.get("text") or "")
            if w:
                uid = w[2:-1] if w.startswith("<@") else captains.resolve(w)[0]
                if uid: events.append((float(m["ts"]), 0, "cap", uid, m))
        elif u in name and FLAGGED.search(m.get("text") or ""):
            events.append((float(m["ts"]), 1, "flag", u, m))
            e = (m.get("edited") or {}).get("ts")
            if e: events.append((float(e), 1, "flag-edit", u, m))
    bad = []
    for t, _, kind, uid, m in sorted(events, key=lambda x: (x[0], x[1])):
        if kind == "cap":
            cap = uid; continue
        if t >= since and uid != cap:
            bad.append({"ts": f"{t:.6f}", "bot": name.get(uid, uid), "captain": name.get(cap, cap or "?"),
                        "edit": kind == "flag-edit", "text": (m.get("text") or "")[:40]})
    return bad


def main(argv):
    if len(argv) < 2: print(__doc__); return 1
    since = float(argv[argv.index("--since") + 1]) if "--since" in argv else 0.0
    rows, leaks = check(argv[0], argv[1], since)
    flags = flag_check(sorted(fetch(argv[0], argv[1]), key=lambda m: float(m["ts"])), since)
    if "--json" in argv:
        print(json.dumps({"rows": rows, "leaks": leaks, "flags": flags}, ensure_ascii=False, indent=1)); return 0
    import time
    print("时间      bot          回执s  进度条s  结果")
    for r in rows:
        tm = time.strftime("%H:%M:%S", time.localtime(float(r["ts"])))
        print(f"{tm}  {r['bot']:<12} {str(r['ack_s']):>5}  {str(r['bar_s']):>6}  {'✅' if r['ok'] else '❌ ' + r['fail']}")
    for lk in leaks:
        print(f"❌ 思考泄漏 {time.strftime('%H:%M:%S', time.localtime(float(lk['ts'])))} {lk['bot']}: {lk['text']}")
    for f in flags:
        print(f"❌ 错误带旗 {time.strftime('%H:%M:%S', time.localtime(float(f['ts'])))} {f['bot']}"
              f"{'（进度条改写）' if f['edit'] else ''}，当时队长是 {f['captain']}: {f['text']}")
    bad = sum(not r["ok"] for r in rows)
    print(f"共 {len(rows)} 条 @，通过 {len(rows) - bad}，失败 {bad}；思考泄漏 {len(leaks)} 条；错误带旗 {len(flags)} 条")
    return 0 if not (bad or leaks or flags) else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

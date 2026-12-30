#!/usr/bin/env python3
"""Post a reply as a grokbot app (--app main|pro1|..., default main = grokbot-think16). Text from stdin."""
import argparse, sys, os, time, json
import slackapi as S
import memory

def chunks(t, n=3500):
    out = []
    while len(t) > n:
        cut = t.rfind("\n", 0, n)
        if cut < n // 2: cut = n
        out.append(t[:cut]); t = t[cut:].lstrip("\n")
    if t: out.append(t)
    return out

def cleanup_inflight(app: str, ts: str | None) -> None:
    if not ts:
        return
    try:
        inf_path = os.environ.get("OPENAB_INFLIGHT_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "inflight.json")
        lock_path = inf_path + ".lock"
        import fcntl
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "w") as lock_f:
            fcntl.flock(lock_f, fcntl.LOCK_EX)
            try:
                if os.path.exists(inf_path):
                    import json
                    with open(inf_path, "r") as f:
                        inf = json.load(f)
                    keys_to_remove = []
                    target_key = f"{app}:{ts}"
                    for k in list(inf.keys()):
                        if k == target_key or (k == ts and (inf[k].get("app") == app or not inf[k].get("app"))):
                            keys_to_remove.append(k)
                    if keys_to_remove:
                        for k in keys_to_remove:
                            inf.pop(k, None)
                        tmp = inf_path + f".tmp.{os.getpid()}"
                        with open(tmp, "w") as f:
                            json.dump(inf, f, indent=1)
                        os.replace(tmp, inf_path)
            finally:
                fcntl.flock(lock_f, fcntl.LOCK_UN)
    except Exception:
        pass

def log_call(app: str, channel: str, thread_ts: str, ts: str | None, text_len: int, status: str, dry_run: bool = False, err: str = "") -> None:
    try:
        log_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "send_reply_calls.log")
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "app": app,
            "channel": channel,
            "thread_ts": thread_ts,
            "ts": ts,
            "text_len": text_len,
            "dry_run": dry_run,
            "status": status,
            "error": err
        }
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True); ap.add_argument("--thread_ts", required=True)
    ap.add_argument("--ts"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--app", default="main")
    a = ap.parse_args()
    text = sys.stdin.read()
    uid = ""
    try:  # 🇨🇳 只由 captains.json 决定：是队长才加一面，不是队长就去掉模型自己写的
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import captains
        uid = S.call("auth.test", S.app_token(a.app, "bot")).get("user_id") or ""
        rec = captains.captain(a.thread_ts) or {}
        body = captains.strip_flag(text)
        text = f"{captains.FLAG} {body}" if (uid and rec.get("user_id") == uid) else body
    except Exception as e:
        print("captain flag check failed:", e, file=sys.stderr)
    parts = chunks(text)
    if not parts: sys.exit("empty reply text")
    if a.dry_run:
        print(f"[dry-run] app={a.app}")
        for i, p in enumerate(parts): print(f"[dry-run] part {i+1}/{len(parts)} -> {a.channel}/{a.thread_ts}: {len(p)} chars")
        if a.ts: print(f"[dry-run] would remove :eyes: and add :white_check_mark: on {a.ts}")
        cleanup_inflight(a.app, a.ts)
        log_call(a.app, a.channel, a.thread_ts, a.ts, len(text), "dry_run", dry_run=True)
        sys.exit(0)
    tok = S.app_token(a.app, "bot")
    if not tok:
        log_call(a.app, a.channel, a.thread_ts, a.ts, len(text), "error", err=f"bot token for app {a.app!r} missing")
        sys.exit(f"bot token for app {a.app!r} missing")
    # 与其他 bot 统一（TEAM_RULES 第三节）：先过 bin/slack_format.normalize，再用 Block Kit markdown 块发；失败回退纯文本
    try:
        import slack_format as F
    except Exception as e:
        F = None; print("slack_format unavailable:", e, file=sys.stderr)
    for p in parts:
        md = F.normalize(p) if F else p
        r = S.call("chat.postMessage", tok, {"channel": a.channel, "thread_ts": a.thread_ts, "text": md[:3000],
                                             "blocks": [{"type": "markdown", "text": md}]})
        if not r.get("ok"):
            print("markdown post failed:", r.get("error"), file=sys.stderr)
            r = S.call("chat.postMessage", tok, {"channel": a.channel, "thread_ts": a.thread_ts, "text": p, "mrkdwn": True})
        if not r.get("ok"):
            log_call(a.app, a.channel, a.thread_ts, a.ts, len(text), "error", err=f"postMessage error: {r.get('error')}")
            sys.exit("postMessage error: " + str(r.get("error")))
    try:
        memory.append(a.app, a.thread_ts, "bot", "\n".join(parts), r.get("ts"))
    except Exception as e:
        print("memory append failed:", e, file=sys.stderr)
    print("posted", len(parts), "message(s)")
    cleanup_inflight(a.app, a.ts)
    log_call(a.app, a.channel, a.thread_ts, a.ts, len(text), "success")
    try:  # 只有本 bot 是队长时才收尾进度条；以前不管是不是队长都把整张进度条标成 100%（会误关 Gemini 等队长的进度条）
        import progress_template as PT
        PT.mark_live(uid, a.thread_ts, False)
        if uid and (captains.captain(a.thread_ts) or {}).get("user_id") == uid:
            PT.write(a.channel, a.thread_ts, "", "done", os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.log"))
            PT.take_bar(a.thread_ts, "grokbot", reopen=False)
    except Exception as e:
        print("progress cleanup failed:", e, file=sys.stderr)
    if a.ts:
        S.call("reactions.remove", tok, {"channel": a.channel, "timestamp": a.ts, "name": "eyes"})
        S.call("reactions.add", tok, {"channel": a.channel, "timestamp": a.ts, "name": "white_check_mark"})

if __name__ == "__main__":
    main()

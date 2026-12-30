#!/usr/bin/env python3
"""Group-chat directory: free pinned message「📂 群聊目录」per indexed channel (default).

Every POLL s (default 90): list top-level threads with replies (conversations.history, paginated),
read replies ONLY of threads whose latest_reply changed (cached in state/thread_index.json) to pick up
human「命名：xxx」messages, render Block Kit tables matching the old Canvas layout, and chat.update
the pinned message only when content changed.

Default output: THREAD_INDEX_OUTPUT=pin (free). Set canvas|both for paid Canvas tab.
Columns (same as old Canvas): 名字 | 打开 | 队长 | 状态 | 最后更新 (UTC+8). Only threads named via「命名：」.
Main channel also shows full account tables (grok/agy/gemini/deepseek/chatgptweb/chatgpt ECS).
Name: state/thread_names.json. Captain: captains.py. Status: progress-bar + debate.
Token: default captain bot (rules/CAPTAIN). Channels: THREAD_INDEX_CHANNELS or state; default
C0EXAMPLE004,C0EXAMPLE006,C0EXAMPLE005. CLI: thread_index.py [--once] [--dry-run]
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import captains  # noqa: E402

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
STATE = ROOT / "state" / "thread_index.json"
NAMES = ROOT / "state" / "thread_names.json"
PIN_STATE = ROOT / "state" / "thread_index_pin_preview.json"
POLL = int(os.environ.get("THREAD_INDEX_POLL", "60"))
MAIN = "C0EXAMPLE004"
TITLE = "📂 全网消息串与Bot账号池看板"
CHANNEL_NAMES = {
    "C0EXAMPLE002": "总部主机雷神",
    "C0EXAMPLE004": "管理员电脑",
    "C0EXAMPLE006": "雷神笔记本",
    "C0EXAMPLE005": "think16-pc",
}
CHANNEL_ORDER = ["C0EXAMPLE002", "C0EXAMPLE004", "C0EXAMPLE006", "C0EXAMPLE005"]
MIA = os.environ.get("THREAD_INDEX_OWNER", "U0EXAMPLE015")
MAX_ROWS = int(os.environ.get("THREAD_INDEX_MAX", "400"))
MAX_PAGES = 10
PAUSE = 1.3  # between Slack reads: stays well under tier-3 limits
ACCOUNT_STALE_AFTER_SEC = int(os.environ.get("THREAD_INDEX_ACCOUNT_STALE_SEC", "21600"))
TZ = dt.timezone(dt.timedelta(hours=8))
NAME_RE = re.compile(r"^\s*(?:命名|回复)\s*[：:]\s*(.+?)\s*$", re.S)
MENTION_RE = re.compile(r"<@[A-Z0-9]+>|<!(?:here|channel|everyone)>")
# 默认免费置顶（与旧 Canvas 同列同表）；canvas 仍可用 THREAD_INDEX_OUTPUT=canvas|both 打开
OUTPUT = (os.environ.get("THREAD_INDEX_OUTPUT") or "pin").strip().lower()


def log(msg: str) -> None:
    print(time.strftime("%F %T ") + msg, flush=True)


def load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ---------- naming (also used by the adapters: acp_common calls naming_only via this module) ----------

def parse_name(text: str) -> str:
    body = MENTION_RE.sub("", text or "").strip()
    m = NAME_RE.match(body)
    if not m:
        return ""
    name = " ".join(m.group(1).split())
    return name[:60]


def set_name(channel: str, thread_ts: str, name: str, msg_ts: str = "") -> bool:
    """Newest naming message wins. Returns True if stored/changed."""
    lock = NAMES.with_suffix(".json.lock")
    NAMES.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load(NAMES)
        key = f"{channel}:{thread_ts}"
        old = data.get(key) or {}
        if msg_ts and float(old.get("msg_ts") or 0) > float(msg_ts):
            return False
        if old.get("name") == name and old.get("msg_ts") == msg_ts:
            return False
        data[key] = {**old, "name": name, "msg_ts": msg_ts, "at": time.time()}
        save(NAMES, data)
        return True


def default_name(root_text: str) -> str:
    body = " ".join(MENTION_RE.sub("", root_text or "").split())
    body = re.sub(r"<(https?://[^|>]+)(?:\|([^>]+))?>", lambda m: m.group(2) or m.group(1), body)
    return (body[:15] + ("…" if len(body) > 15 else "")) or "（无文字）"


# ---------- status ----------

def signed(ts: str) -> bool:
    """Signed only for the CURRENT task (管理员 2026-10-17): signatures must carry the title of the
    progress plan now in workspace/PROGRESS_<ts>.json; old signatures never carry over to a new task.
    Debate switched off for this thread -> never shows 已签字."""
    try:
        import debate_mode
        if not debate_mode.enabled(ts):
            return False
    except Exception:
        pass
    side = load(ROOT / "state" / "debate" / f"{ts}.json")
    parts = [p for p in (side.get("participants") or []) if not (side.get("absent") or {}).get(p, {}).get("active")]
    sigs = side.get("signatures") or {}
    if not (parts and all(p in sigs for p in parts)):
        return False
    plan = load(ROOT / "workspace" / f"PROGRESS_{ts}.json")
    title = str(plan.get("title") or "")
    turn = str(plan.get("turn") or plan.get("started_at") or "")
    return bool(title) and all(
        str((sigs[p] or {}).get("task") or "") == title
        and str((sigs[p] or {}).get("task_turn") or "") == turn
        for p in parts
    )


def show_name(channel: str, ts: str, name: str, token_name: str = "", call=None) -> str:
    """Make the name visible inside the thread. Thread has a progress bar -> ask openab-progress to
    re-render it (first line「📌 name｜status」) and move it to the bottom. Else post ONE small
    message「📌 本串：name」, edited in place on later renames (ts + poster stored in thread_names.json)."""
    if (ROOT / "workspace" / f"PROGRESS_{ts}.json").exists():
        ac.request_bump(ts)
        return "bar"
    call = call or api
    tok_name = token_name or "cursor"
    data = load(NAMES)
    rec = data.get(f"{channel}:{ts}") or {}
    text = f"📌 本串：{name}"
    if rec.get("pin_ts"):
        b = next((b for b in captains.bots() if b["name"] == rec.get("pin_bot")), None)
        r = call(captains._token(b["token"] if b else "cursor"), "chat.update",
                 {"channel": channel, "ts": rec["pin_ts"], "text": text})
        if r.get("ok"):
            return "edited"
    b = next((b for b in captains.bots() if b["name"] == tok_name), None)
    r = call(captains._token(b["token"] if b else "cursor"), "chat.postMessage",
             {"channel": channel, "thread_ts": ts, "text": text})
    if not r.get("ok"):
        log(f"pin post {channel}:{ts} failed: {r.get('error')}")
        return "error"
    lock = NAMES.with_suffix(".json.lock")
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load(NAMES)
        data.setdefault(f"{channel}:{ts}", {}).update(pin_ts=r.get("ts"), pin_bot=tok_name)
        save(NAMES, data)
    return "posted"


def status(ts: str) -> str:
    side = load(ROOT / "state" / "debate" / f"{ts}.json")
    st = load(ROOT / "state" / "progress" / f"{ts}.json")
    key = str(st.get("key") or "")
    absent = [b for b, r in (side.get("absent") or {}).items() if r.get("active")]
    if absent:
        return "⚠️ 缺席（" + "、".join(ac.BOT_NAMES.get(b, b) for b in absent) + "）"
    if "缺席" in key:
        return "⚠️ 队长缺席"
    if signed(ts):
        return "✅ 已签字"
    pct = re.search(r"(\d+)%", key)
    pct_s = f" {pct.group(1)}%" if pct else ""
    if st.get("closed") or (pct and pct.group(1) == "100"):
        return "✅ 完成"
    if "执行中" in key:
        return f"🟢 执行中{pct_s}"
    if "队长未在执行" in key:
        return f"⚠️ 停滞{pct_s}"
    if key:
        return f"⏸{pct_s}"
    return "—"


def captain_cell(ts: str) -> str:
    rec = captains.captain(ts) or {}
    name = captains.ALIASES.get(str(rec.get("name") or "").lower(), str(rec.get("name") or "").lower())
    disp = captains.DISPLAY.get(name)
    if disp:
        return f"{captains.FLAG} {disp}"
    return "未指定" if not rec else captains.label(rec)


def fmt_time(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, TZ).strftime("%m-%d %H:%M")


def cell(text: str) -> str:
    return str(text).replace("|", "｜").replace("\n", " ").strip()


def accounts_section(table: list | None, title: str = "grokbot 账号", col2: str = "应用") -> list[str]:
    """Small key-free account table (grokbot: state/accounts-status.json; agy: agy/state/accounts-status.json)."""
    if not table:
        return []
    load = any("today" in r for r in table)
    out = ["", f"## {title}", "", f"| 账号 | {col2} | 状态 |" + (" 今日轮次 |" if load else "") + " 最近成功 |",
           "| --- | --- | --- |" + (" --- |" if load else "") + " --- |"]
    for r in table:
        who = (str(r.get("apps") or r.get("email") or "") + str(r.get("shared") or ""))[:14]
        out.append(f"| {cell(r.get('account'))} | {cell(who)} | "
                   f"{cell(r.get('state'))} |" + (f" {cell(r.get('today', 0))} |" if load else "") + f" {cell(r.get('last_ok'))} |")
    return out


def chatgpt_accounts_table() -> list | None:
    """ChatGPT 目录展示以 ECS table 为准（单写点），避免本地误标导致红绿灯闪烁。

    流程：拉 ECS → merge/reconcile 尽量纠偏本地 → **展示优先用 ECS table 行**；
    仅 ECS 没有的本地槽位（如 ms10+）再追加本地行。异常才整表回退本地。
    """
    local_path = ROOT / "chatgpt" / "state" / "accounts-status.json"
    fallback = list((load(local_path).get("table") or []))
    try:
        chatgpt_dir = str(ROOT / "chatgpt")
        if chatgpt_dir not in sys.path:
            sys.path.insert(0, chatgpt_dir)
        import pool as chatgpt_pool  # noqa: WPS433  intentionally late; lives beside homes/
        ecs = chatgpt_pool.fetch_ecs_accounts_status(force=False) or {}
        if ecs:
            try:
                chatgpt_pool.merge_local_status_from_ecs(ecs, caller="thread_index")
                chatgpt_pool.reconcile_status_with_ecs(caller="thread_index.canvas")
            except Exception as exc:  # noqa: BLE001
                log(f"chatgpt ECS merge/reconcile soft-fail: {exc!r}")
            n = len((ecs.get("accounts") or {})) if isinstance(ecs, dict) else 0
            log(f"chatgpt ECS reconcile: ok accounts={n}")
        else:
            try:
                chatgpt_pool.reconcile_status_with_ecs(caller="thread_index")
            except Exception as exc:  # noqa: BLE001
                log(f"chatgpt reconcile soft-fail: {exc!r}")
            log("chatgpt ECS reconcile: empty fetch -> reconcile_status_with_ecs")
        try:
            chatgpt_pool.refresh_table()  # keep local file warm; display still prefers ECS
        except Exception as exc:  # noqa: BLE001
            log(f"chatgpt refresh_table soft-fail: {exc!r}")
        ecs_table = list(ecs.get("table") or [])
        if not ecs_table:
            ecs_disk = load(ROOT / "chatgpt" / "state" / "ecs-status.json")
            ecs_table = list((ecs_disk.get("table") or []))
        if not ecs_table:
            log("chatgpt ECS table empty -> fallback local")
            return fallback or None
        ecs_names = {str(r.get("account") or "") for r in ecs_table}
        out = list(ecs_table)
        for r in (load(local_path).get("table") or []):
            name = str(r.get("account") or "")
            if name and name not in ecs_names:
                out.append(r)
        log(f"chatgpt ECS table rows={len(ecs_table)} +local_only={len(out) - len(ecs_table)}")
        return out
    except Exception as exc:  # noqa: BLE001  canvas must still render
        log(f"chatgpt ECS reconcile FALLBACK local: {exc!r}")
        return fallback or None


def load_dual_host_tables() -> list[tuple[str, list, str]]:
    """Load ThinkBook snapshot plus this host's live per-app account tables.

    The dual-host file is a snapshot without its own freshness metadata. Keep those rows visible,
    but mark them stale when old. For the current host, prefer each app's state table and include
    account-registry entries missing from its table as UNKNOWN rows so they cannot disappear.
    """
    dha_file = ROOT / "state" / "dual_host_accounts.json"
    dha = load(dha_file) if dha_file.exists() else {}
    snap_at = dha_file.stat().st_mtime if dha_file.exists() else 0
    snap_label = fmt_time(snap_at) if snap_at else "未知"
    snap_stale = not snap_at or (time.time() - snap_at > ACCOUNT_STALE_AFTER_SEC)
    remote_tables = fetch_thinkbook_account_tables()

    def stamp_rows(rows: list, source: str, at: float, stale: bool) -> list:
        at_label = fmt_time(at) if at else "未知"
        out = []
        for src in rows:
            row = dict(src)
            row["state"] = str(row.get("state") or "⚪ UNKNOWN")
            if stale:
                row["state"] = f"🟡 STALE · {row['state']}"
            row["_data_source"] = source
            row["_data_at"] = at_label
            out.append(row)
        return out

    def snapshot(key: str, title: str) -> tuple[str, list, str]:
        live = remote_tables.get(key)
        if live:
            rows = stamp_rows(live["table"], live["source"], live["source_at"], live["stale"])
            freshness = f" · {'STALE' if live['stale'] else '实时'} {fmt_time(live['source_at'])}"
            return (f"{title} · {len(rows)} 账号{freshness}", rows, "邮箱")
        rows = stamp_rows(list(dha.get(key) or []), "双机快照", snap_at, snap_stale)
        freshness = f" · {'STALE' if snap_stale else '快照'} {snap_label}"
        return (f"{title} · {len(rows)} 账号{freshness}", rows, "邮箱")

    def local(app: str, title: str, snapshot_key: str = "") -> tuple[str, list, str]:
        path = ROOT / app / "state" / "accounts-status.json"
        if not path.exists():
            return snapshot(snapshot_key, title) if snapshot_key else (f"{title} · 0 账号 · ⚪ UNKNOWN 数据源缺失", [], "邮箱")
        data = load(path)
        rows = list(data.get("table") or [])
        source = "LS"
        source_at = float(data.get("table_at") or path.stat().st_mtime)
        if app == "chatgpt":
            try:
                dynamic = chatgpt_accounts_table()
                if dynamic:
                    rows = dynamic
                    source = "ECS"
                    ecs_path = ROOT / "chatgpt" / "state" / "ecs-status.json"
                    if ecs_path.exists():
                        source_at = max(source_at, ecs_path.stat().st_mtime)
            except Exception as exc:  # noqa: BLE001
                log(f"chatgpt dynamic account table failed: {exc!r}")
        # Account registries often include inactive slots omitted from the presentation table.
        by_name = {str(r.get("account") or ""): dict(r) for r in rows if r.get("account")}
        registry = data.get("accounts") or {}
        if isinstance(registry, dict):
            for account, rec in registry.items():
                if str(account) in by_name:
                    continue
                rec = rec if isinstance(rec, dict) else {}
                by_name[str(account)] = {
                    "account": str(account), "state": rec.get("state") or "⚪ UNKNOWN",
                    "today": rec.get("today", rec.get("turns", 0)),
                    "last_ok": rec.get("last_ok", ""), "detail": rec.get("detail", "")
                }
        rows = list(by_name.values())
        stale = not source_at or time.time() - source_at > ACCOUNT_STALE_AFTER_SEC
        rows = stamp_rows(rows, source, source_at, stale)
        freshness = f" · {'STALE' if stale else '更新'} {fmt_time(source_at) if source_at else '未知'}"
        return (f"⚡ 雷神主机 · {title} · {len(rows)} 账号{freshness}", rows, "邮箱")

    tables = [
        snapshot("tb_agy", "💻 ThinkBook-16 · Antigravity"),
        snapshot("tb_gem", "💻 ThinkBook-16 · Gemini 网页"),
        snapshot("tb_gpt", "💻 ThinkBook-16 · ChatGPT 本地账号"),
        snapshot("tb_web", "💻 ThinkBook-16 · ChatGPT 网页账号"),
        local("agy", "Antigravity"),
        local("geminiweb", "Gemini 网页"),
        local("chatgpt", "ChatGPT 本地账号", "ls_gpt"),
        local("chatgptweb", "ChatGPT 网页账号"),
        local("deepseekweb", "DeepSeek 网页"),
        local("grokbot", "Grokbot"),
        local("claude", "Claude"),
    ]
    return tables


def fetch_thinkbook_account_tables() -> dict[str, dict]:
    """Fetch key-free ThinkBook account status rows over verified SSH.

    Strict host-key checking stays enabled. Any connection or parsing failure leaves the
    existing snapshot in place, where its age is visibly marked STALE.
    """
    host = os.environ.get("THREAD_INDEX_THINKBOOK_HOST", "100.64.0.11").strip()
    script = r'''import json, os, time
base = "/home/ubuntu/ai-group-chat"
apps = {"agy":"tb_agy", "geminiweb":"tb_gem", "chatgpt":"tb_gpt", "chatgptweb":"tb_web"}
fields = ("account", "apps", "app_list", "email", "state", "last_ok", "today", "reset", "plan", "used", "profile", "mode", "login", "current", "note", "score")
result = {}
for app, key in apps.items():
    path = os.path.join(base, app, "state", "accounts-status.json")
    try:
        with open(path, encoding="utf-8") as f: data = json.load(f)
        table = [dict((k, row[k]) for k in fields if k in row) for row in (data.get("table") or []) if isinstance(row, dict) and row.get("account")]
        by_name = {str(row["account"]): row for row in table}
        registry = data.get("accounts") or {}
        if isinstance(registry, dict):
            for account, rec in registry.items():
                if str(account) in by_name: continue
                rec = rec if isinstance(rec, dict) else {}
                by_name[str(account)] = {"account":str(account), "state":rec.get("state") or "⚪ UNKNOWN", "today":rec.get("today", rec.get("turns", 0)), "last_ok":rec.get("last_ok", "")}
        source_at = float(data.get("table_at") or os.stat(path).st_mtime)
        result[key] = {"table":list(by_name.values()), "source_at":source_at, "path":path}
    except (OSError, ValueError, TypeError):
        continue
print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
'''
    remote_cmd = "python3 -c " + shlex.quote(script)
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ConnectTimeout=5", f"ubuntu@{host}", remote_cmd],
            check=True, capture_output=True, text=True, timeout=12,
        )
        payload = json.loads(proc.stdout)
        now = time.time()
        out = {}
        for key, rec in payload.items():
            source_at = float(rec.get("source_at") or 0)
            rows = rec.get("table") or []
            if source_at and isinstance(rows, list):
                out[key] = {
                    "table": rows,
                    "source_at": source_at,
                    "source": "TB",
                    "stale": now - source_at > ACCOUNT_STALE_AFTER_SEC,
                }
        return out
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        log(f"ThinkBook live account fetch unavailable; retaining timestamped snapshot ({type(exc).__name__})")
        return {}


def render(channel: str, all_rows: list[dict],
           dual_host_tables: list[tuple[str, list, str]] | None = None, **_ignored) -> str:
    """Markdown render for canvas/CLI:
    1. Primary table: 当前频道已命名消息串
    2. Grouped tables: 全网其他频道已命名消息串（区分频道）
    3. Dual-host account tables
    """
    curr_name = CHANNEL_NAMES.get(channel, channel)
    curr_rows = [r for r in all_rows if r.get("ch") == channel]
    other_rows = [r for r in all_rows if r.get("ch") != channel]
    now_str = dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

    out = [
        f"# {TITLE}", "",
        f"⏱️ 最后刷新时间：{now_str} (UTC+8)",
        f"当前频道（{curr_name}）共 {len(curr_rows)} 个已命名群聊，全网共 {len(all_rows)} 个已命名群聊。",
        "排序：你最近访问的消息串在上（访问=你在该串发消息或对消息点任意表情；时间为 UTC+8）。",
        "🔴 新 N 仅在你上次访问之后确有新回复时出现；无新消息不标记；你再发消息或点表情即清除。",
        "严格只列出你在聊天界面中发送「命名：名字」或「回复：名字」重命名过的群聊。", ""
    ]

    def _md_table(title: str, rows: list[dict]) -> list[str]:
        if not rows:
            return [f"## {title}", "", "（暂无已命名消息串）", ""]
        sorted_rows = sorted(rows, key=lambda r: (-float(r.get("visit") or 0), -float(r.get("last") or 0)))[:MAX_ROWS]
        t = [f"## {title}", "", "| 名字 | 打开 | 队长 | 状态 | 最后更新 |", "| --- | --- | --- | --- | --- |"]
        for r in sorted_rows:
            n = int(r.get("new") or 0)
            flag = f"🔴 新 {n} " if n > 0 else ""
            t.append(f"| {flag}{cell(r['name'])} | [打开]({r['link']}) | {cell(r['captain'])} | {cell(r['status'])} | {fmt_time(float(r['last']))} |")
        t.append("")
        return t

    out += _md_table(f"📌 当前频道（{curr_name}）已命名消息串 · {len(curr_rows)} 串", curr_rows)

    other_ch_order = [c for c in CHANNEL_ORDER if c != channel]
    for oc in other_ch_order:
        oc_rows = [r for r in other_rows if r.get("ch") == oc]
        if oc_rows:
            oc_name = CHANNEL_NAMES.get(oc, oc)
            out += _md_table(f"📂 {oc_name}（已命名消息串 · {len(oc_rows)} 串）", oc_rows)

    if dual_host_tables:
        for title, tbl, col2 in dual_host_tables:
            out += accounts_section(tbl, title, col2)

    return "\n".join(out) + "\n"


# ---------- Block Kit pin（免费；列与旧 Canvas 目录一致） ----------

def _raw(text: str) -> dict:
    s = str(text if text is not None else "").replace("\n", " ").strip() or "—"
    return {"type": "raw_text", "text": s[:300]}


def _rich(text: str, url: str = "") -> dict:
    s = str(text if text is not None else "").replace("\n", " ").strip() or "—"
    el: dict = {"type": "link", "url": url, "text": s[:80]} if url else {"type": "text", "text": s[:300]}
    return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [el]}]}


def _table(headers: list[str], body: list[list[dict]]) -> dict:
    return {"type": "table", "rows": [[_raw(h) for h in headers]] + body}


def _accounts_blocks(table: list | None, title: str, col2: str = "应用") -> list[dict]:
    """Mirror accounts_section columns into a native Slack table (same layout as old Canvas)."""
    if not table:
        return [{"type": "section", "text": {"type": "mrkdwn",
                "text": f"*{title}*\n⚪ UNKNOWN · 账号状态数据源无可用行"}}]
    load = any("today" in r for r in table)
    headers = ["账号", col2, "状态", "数据源", "数据时间"] + (["今日轮次"] if load else []) + ["最近成功"]
    body = []
    for r in table:
        who = (str(r.get("apps") or r.get("email") or "") + str(r.get("shared") or ""))[:14]
        row = [_raw(r.get("account")), _raw(who), _raw(r.get("state")),
               _raw(r.get("_data_source") or "未知"), _raw(r.get("_data_at") or "未知")]
        if load:
            today = r.get("today", 0)
            if not isinstance(today, (int, float)) and not (isinstance(today, str) and today.strip().isdigit()):
                today = "—"
            row.append(_raw(today))
        row.append(_raw(r.get("last_ok")))
        body.append(row)
    return [{"type": "header", "text": {"type": "plain_text", "text": title[:150], "emoji": True}},
            _table(headers, body)]


def _channel_table_blocks(title: str, rows: list[dict], empty_msg: str = "") -> list[dict]:
    if not rows:
        if empty_msg:
            return [
                {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*\n_{empty_msg}_"}}
            ]
        return []
    sorted_rows = sorted(rows, key=lambda r: (-float(r.get("visit") or 0), -float(r.get("last") or 0)))[:MAX_ROWS]
    body = []
    for r in sorted_rows:
        n = int(r.get("new") or 0)
        flag = f"🔴 新 {n} " if n > 0 else ""
        body.append([
            _raw(f"{flag}{cell(r['name'])}"),
            _rich("打开", r["link"]),
            _raw(r["captain"]),
            _raw(r["status"]),
            _raw(fmt_time(float(r["last"])))
        ])
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
        _table(["名字", "打开", "队长", "状态", "最后更新"], body)
    ]


def render_blocks(channel: str, all_rows: list[dict],
                  dual_host_tables: list[tuple[str, list, str]] | None = None, **_ignored) -> tuple[str, list[dict]]:
    """Block Kit render:
    1. Header & Live Refresh Timestamp
    2. Primary Table: 当前频道已命名消息串 (总部主机雷神等)
    3. Grouped Tables: 全网其他频道已命名消息串 (区分频道分块展示)
    4. Dual-Host Account Tables
    """
    curr_name = CHANNEL_NAMES.get(channel, channel)
    curr_rows = [r for r in all_rows if r.get("ch") == channel]
    other_rows = [r for r in all_rows if r.get("ch") != channel]
    n_new = sum(1 for r in curr_rows if r.get("new"))
    now_str = dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

    blurb = (
        f"⏱️ *看板刷新时间*：`{now_str}` (UTC+8 · 后台自动巡检保持最新)\n"
        f"📌 *当前频道*：*{curr_name}* · 共 *{len(curr_rows)}* 个已命名消息串（{n_new} 个有新消息）\n"
        f"🌐 *全网汇总*：共 *{len(all_rows)}* 个已命名群聊（严格只显示已发送「命名：」重命名之消息串）\n"
        f"🔴 *未读说明*：新回复仅在你未点击/未访问时展示角标；进串发消息或点表情即消除。\n"
        f"🔄 *一键强刷*：单击下方卡片上的 🔄 表情，即可立即强制刷新看板与账号池数据！"
    )

    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": TITLE, "emoji": True}},
        {"type": "section", "text": {"type": "mrkdwn", "text": blurb}},
    ]

    # 1. 当前频道已命名消息串（首要核心大表）
    blocks += _channel_table_blocks(
        f"📌 当前频道（{curr_name}）已命名消息串 · {len(curr_rows)} 串",
        curr_rows,
        empty_msg="当前频道暂无已命名的消息串（在消息串中发送「命名：名字」即可显示）"
    )

    # 2. 全网其他频道已命名消息串（区分频道清晰展示）
    other_ch_order = [c for c in CHANNEL_ORDER if c != channel]
    for oc in other_ch_order:
        oc_rows = [r for r in other_rows if r.get("ch") == oc]
        if oc_rows:
            oc_name = CHANNEL_NAMES.get(oc, oc)
            blocks += _channel_table_blocks(
                f"📂 {oc_name}（已命名消息串 · {len(oc_rows)} 串）",
                oc_rows
            )

    # 3. 双机全量账号池
    if dual_host_tables:
        for title, tbl, col2 in dual_host_tables:
            blocks += _accounts_blocks(tbl, title, col2)

    text = f"{TITLE}（当前频道 {len(curr_rows)} 串 · 全网 {len(all_rows)} 串 · 实时置顶）"
    return text, blocks


# ---------- Slack ----------

def token() -> str:
    try:
        name = (ROOT / "rules" / "CAPTAIN").read_text(encoding="utf-8").strip() or "cursor"
    except OSError:
        name = "cursor"
    name = captains.ALIASES.get(name, name)
    b = next((b for b in captains.bots() if b["name"] == name), None)
    return captains._token(b["token"] if b else "cursor")


def api(tok: str, method: str, params: dict, get: bool = False) -> dict:
    r: dict = {}
    for attempt in range(3):
        try:
            r = ac.slack_api(tok, method, params, get=get)
        except Exception as exc:  # noqa: BLE001  e.g. http.client.IncompleteRead on a flaky proxy
            r = {"ok": False, "error": type(exc).__name__}
            time.sleep(3)
            continue
        if r.get("error") != "ratelimited":
            return r
        time.sleep(30 * (attempt + 1))
    return r


def channels(st: dict) -> list[str]:
    env = os.environ.get("THREAD_INDEX_CHANNELS", "")
    # 管理员主频道 + 总部主机雷神 + 雷神笔记本 + think16-pc（C0EXAMPLE005）。
    # 「命名：xxx」/「回复：xxx」是进目录的唯一门槛：人类在目标线程发一条即可（bot 只加 ✅，不启模型）。
    default_chans = [MAIN, "C0EXAMPLE002", "C0EXAMPLE006", "C0EXAMPLE005"]
    specified = [c.strip() for c in env.split(",") if c.strip()] or []
    chans = list(dict.fromkeys(default_chans + specified + (st.get("channels") or [])))
    st["channels"] = chans
    return chans


def list_threads(tok: str, channel: str, call=api) -> list[dict] | None:
    """None means the history read failed. Callers must keep the previous canvas."""
    out, cursor = [], ""
    for _ in range(MAX_PAGES):
        p = {"channel": channel, "limit": 200}
        if cursor:
            p["cursor"] = cursor
        r = call(tok, "conversations.history", p, True)
        if not r.get("ok"):
            log(f"history {channel}: {r.get('error')}")
            return None
        out += [m for m in r.get("messages") or [] if m.get("reply_count") and not m.get("subtype")]
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            break
        time.sleep(PAUSE)
    return out


HOUSEKEEPING = ("📌", ":pushpin:", "收到，", "·", "⏳", ":hourglass", "跟进", "♻️", ":recycle:")
UNREAD_V = 3  # v3: baseline historical backlog as already-read; only post-baseline tips mark 🔴
ACK_RE = re.compile(r"收到，(?:正在处理|已在处理|这条已同时)")


def bot_ack(text: str) -> bool:
    """A bot-style receipt (「收到，正在处理「…」；进度见下方进度条。」) even if a human account sent it."""
    t = str(text or "")
    return bool(ACK_RE.search(t[:300])) and "进度条" in t


def housekeeping(text: str) -> bool:
    """Bot posts that are not answers: progress bar, acks, 📌 labels, dup markers, progress/follow-up notes."""
    t = re.sub(r"^(?:\s|:cn:|🇨🇳|<@[A-Z0-9]+>|\*)+", "", str(text or "")).strip()
    return not t or t.startswith(HOUSEKEEPING) or "任务进度" in str(text or "")[:200]


def mark_visited(u: dict, when: float | str) -> None:
    """Record Mia's latest visit (message or reaction). Drives「最近访问」sort and clears unread."""
    try:
        ts = float(when or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts <= 0:
        return
    if ts >= float(u.get("visit") or 0):
        u["visit"] = ts


def track_unread(u: dict, m: dict, root_ts: str, bot_uids: set) -> None:
    """Per thread: last human message ts + countable messages after it."""
    ts = str(m.get("ts") or "")
    if not ts or ts in u.setdefault("after", []) or float(ts) <= float(u.get("human") or 0):
        return
    human = not m.get("bot_id") and m.get("user") not in bot_uids and m.get("subtype") in (None, "thread_broadcast", "file_share")
    if human and bot_ack(m.get("text")):
        return  # 人类账号发出的 bot 回执（粘贴/误发）：不算她的新消息，也不算新回复
    if human:
        u["human"], u["after"], u["cleared"] = ts, [], ""
        mark_visited(u, ts)  # 发消息=已访问；未读清空
    elif not housekeeping(m.get("text")):
        u["after"].append(ts)


def unread_count(u: dict) -> int:
    """Only count real tips after cleared watermark. 0 → no 🔴 mark."""
    return len([t for t in u.get("after") or [] if float(t) > float(u.get("cleared") or 0)])


def baseline_unread(u: dict) -> None:
    """First scan of a thread: historical replies are NOT unread tips. Only newer ones after this watermark."""
    if u.get("cleared") or u.get("init"):
        return
    after = u.get("after") or []
    if after:
        u["cleared"] = after[-1]
    if u.get("human"):
        mark_visited(u, u["human"])


def check_eyes(tok: str, channel: str, u: dict, bot_uids: set, call=api, root_ts: str = "") -> None:
    """Slack exposes no thread read state, so any sign of Mia (MIA) clears the alert until the next
    message: any reaction by her on any thread message from the first unread one on, or any message by her."""
    if not unread_count(u):
        return
    last = u["after"][-1]
    cleared_ts = float(u.get("cleared") or 0)
    unreads = [t for t in u["after"] if float(t) > cleared_ts]
    if not unreads:
        return
    first = unreads[0]
    if not root_ts:  # legacy single-message check
        r = call(tok, "reactions.get", {"channel": channel, "timestamp": last}, True)
        msgs = [r.get("message") or {}] if r.get("ok") else []
    else:
        r = call(tok, "conversations.replies", {"channel": channel, "ts": root_ts, "oldest": first,
                                                "inclusive": True, "limit": 200}, True)
        # 强制排除根消息 root_ts，且消息时间戳必须严格大于等于 first，且大于 cleared_ts
        msgs = [m for m in r.get("messages") or []
                if m.get("ts") != root_ts
                and float(m.get("ts") or 0) >= float(first)
                and float(m.get("ts") or 0) > cleared_ts] if r.get("ok") else []
    time.sleep(PAUSE)
    for m in msgs:
        # 管理员在未读消息之后亲自发了消息（排除 bot 回执）
        is_mia_msg = (m.get("user") == MIA and not m.get("bot_id") and not bot_ack(m.get("text")))
        # 管理员对该未读消息点了表情
        has_mia_reaction = any(MIA in (x.get("users") or []) for x in m.get("reactions") or [])
        if is_mia_msg or has_mia_reaction:
            u["cleared"] = last
            mark_visited(u, m.get("ts") or last)  # 点表情/回消息=已读且记访问
            return


def thread_replies(tok: str, channel: str, ts: str, oldest: str, call=api) -> list[dict] | None:
    """Every page. One page is 200 messages; a longer thread's「命名：」used to be skipped, then the
    watermark jumped to the latest reply and that name was never read again."""
    out, cursor = [], ""
    for _ in range(MAX_PAGES):
        p = {"channel": channel, "ts": ts, "oldest": oldest, "limit": 200}
        if cursor:
            p["cursor"] = cursor
        r = call(tok, "conversations.replies", p, True)
        time.sleep(PAUSE)
        if not r.get("ok"):
            log(f"replies {channel}:{ts}: {r.get('error')}")
            return None
        out += r.get("messages") or []
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return out
    return out


def scan_names(tok: str, channel: str, root: dict, seen: dict, bot_uids: set, call=api,
               unread: dict | None = None, full: dict | None = None) -> None:
    """Read replies of a thread whose latest_reply changed; apply human 命名：/回复： messages, react ✅,
    and track new-message counts after the human's latest message.
    A thread with no stored name is read from the start once, so a name posted before this
    process's watermark is still picked up."""
    ts, last = root["ts"], str(root.get("latest_reply") or root["ts"])
    if seen.get(ts) == last:
        return
    oldest = (seen.get(ts) or "0") if (full or {}).get(ts) else "0"
    messages = thread_replies(tok, channel, ts, oldest, call)
    if messages is None:
        return
    u = unread.setdefault(ts, {}) if unread is not None else {}
    first_unread_pass = unread is not None and not u.get("init")
    for m in messages:
        if unread is not None and (m.get("ts") != ts or not u.get("init")):
            track_unread(u, m, ts, bot_uids)
        if m.get("bot_id") or m.get("user") in bot_uids:
            continue
        name = parse_name(m.get("text") or "")
        if name and set_name(channel, ts, name, m["ts"]):
            log(f"named {channel}:{ts} -> {name}")
            if not any("white_check_mark" == x.get("name") for x in m.get("reactions") or []):
                call(tok, "reactions.add", {"channel": channel, "timestamp": m["ts"], "name": "white_check_mark"})
            show_name(channel, ts, name, call=call)
    if unread is not None:
        if first_unread_pass:
            baseline_unread(u)  # 历史积压不算「有新消息」提示
        u["init"] = True
    seen[ts] = last
    if full is not None:
        full[ts] = True


def permalink_base(tok: str, st: dict, call=api) -> str:
    if not st.get("base"):
        r = call(tok, "auth.test", {}, True)
        st["base"] = str(r.get("url") or "https://slack.com/").rstrip("/")
    return st["base"]


def link(base: str, channel: str, ts: str, reply_ts: str = "") -> str:
    """Thread-pane URL in Slack's own reply-permalink form (what chat.getPermalink returns for a reply):
    /archives/<C>/p<reply>?thread_ts=<root>&cid=<C>. A bare /p<root> link only jumps to the root."""
    msg = reply_ts or ts
    return f"{base}/archives/{channel}/p{msg.replace('.', '')}?thread_ts={ts}&cid={channel}"


def thread_link(tok: str, base: str, channel: str, root: dict, cache: dict, call=api) -> str:
    """Official permalink of the latest reply (opens the thread pane); cached per latest_reply."""
    ts, reply = root["ts"], str(root.get("latest_reply") or "")
    hit = cache.get(ts) or {}
    if reply and hit.get("reply") == reply and hit.get("url"):
        return hit["url"]
    url = ""
    if reply and reply != ts:
        r = call(tok, "chat.getPermalink", {"channel": channel, "message_ts": reply}, True)
        url = str(r.get("permalink") or "") if r.get("ok") else ""
        if "thread_ts=" not in url:
            url = ""
    url = url or link(base, channel, ts, reply if reply != ts else "")
    cache[ts] = {"reply": reply, "url": url}
    return url


def write_canvas(tok: str, channel: str, md: str, cst: dict, call=api) -> str:
    """Create the channel canvas once (it becomes the channel's canvas tab), then replace its content."""
    doc = {"type": "markdown", "markdown": md}
    cid = cst.get("canvas_id")
    if not cid:
        info = call(tok, "conversations.info", {"channel": channel}, True)
        props = (info.get("channel") or {}).get("properties") or {}
        cid = (props.get("canvas") or {}).get("file_id") or next(
            ((t.get("data") or {}).get("file_id") for t in props.get("tabs") or []
             if t.get("type") == "canvas" and ("群聊目录" in str(t.get("label") or "") or "线程目录" in str(t.get("label") or ""))), "") or ""
        if cid:
            log(f"{channel}: reusing existing channel canvas {cid}")
    if not cid:
        r = call(tok, "conversations.canvases.create", {"channel_id": channel, "title": TITLE, "document_content": doc})
        if not r.get("ok"):
            raise RuntimeError(f"canvas create {channel}: {r.get('error')}")
        cst["canvas_id"] = r["canvas_id"]
        return "created"
    r = call(tok, "canvases.edit", {"canvas_id": cid, "changes": [{"operation": "replace", "document_content": doc}]})
    if not r.get("ok"):
        if r.get("error") in ("canvas_not_found", "invalid_canvas"):
            cst.pop("canvas_id", None)
        raise RuntimeError(f"canvas edit {channel}: {r.get('error')}")
    cst["canvas_id"] = cid
    if cst.get("title") != TITLE:
        t = call(tok, "canvases.edit", {"canvas_id": cid, "changes": [
            {"operation": "rename", "title_content": {"type": "markdown", "markdown": TITLE}}]})
        log(f"{channel}: canvas rename -> {TITLE}: {t.get('ok') or t.get('error')}")
        if t.get("ok"):
            cst["title"] = TITLE
    return "updated"


def sync_bookmark(tok: str, channel: str, pin_ts: str, call=api) -> None:
    """Ensure channel bookmark tab points to the pinned dashboard message."""
    try:
        if not pin_ts:
            return
        r_link = call(tok, "chat.getPermalink", {"channel": channel, "message_ts": pin_ts}, True)
        permalink = str(r_link.get("permalink") or "")
        if not permalink:
            return
        b_list = call(tok, "bookmarks.list", {"channel_id": channel})
        bookmarks = b_list.get("bookmarks") or []
        existing = next((b for b in bookmarks if "群聊目录" in str(b.get("title") or "") or "看板" in str(b.get("title") or "")), None)
        title = "📂 全网消息串与Bot账号池看板"
        if existing:
            if existing.get("link") != permalink or existing.get("title") != title:
                call(tok, "bookmarks.edit", {"channel_id": channel, "bookmark_id": existing["id"], "link": permalink, "title": title})
        else:
            call(tok, "bookmarks.add", {"channel_id": channel, "title": title, "type": "link", "link": permalink, "emoji": ":open_file_folder:"})
    except Exception as exc:
        log(f"{channel}: sync_bookmark error: {exc}")


def check_manual_refresh(tok: str, channel: str, pin_ts: str, call=api) -> bool:
    """Check if Mia clicked 🔄 on the pinned message."""
    if not pin_ts:
        return False
    r = call(tok, "reactions.get", {"channel": channel, "timestamp": pin_ts}, True)
    if not r.get("ok"):
        return False
    reactions = (r.get("message") or {}).get("reactions") or []
    for rx in reactions:
        if rx.get("name") in ("arrows_counterclockwise", "repeat", "recycle", "arrows_clockwise", "white_check_mark", "eyes"):
            if MIA in (rx.get("users") or []):
                log(f"{channel}: manual refresh requested by MIA via {rx.get('name')}")
                try:
                    call(tok, "reactions.remove", {"channel": channel, "timestamp": pin_ts, "name": rx.get("name")})
                except Exception:
                    pass
                return True
    return False


def ensure_pin_reaction(tok: str, channel: str, timestamp: str, call=api) -> None:
    """Ensure pinned message has the 🔄 emoji reaction for one-click manual refresh."""
    try:
        r = call(tok, "reactions.get", {"channel": channel, "timestamp": timestamp}, True)
        reactions = (r.get("message") or {}).get("reactions") or []
        if not any(x.get("name") == "arrows_counterclockwise" for x in reactions):
            call(tok, "reactions.add", {"channel": channel, "timestamp": timestamp, "name": "arrows_counterclockwise"})
    except Exception as exc:
        log(f"ensure_pin_reaction error: {exc}")


def resolve_thread_name(ch: str, ts: str, root: dict | None, names: dict) -> str:
    """Four-tier fallback to ensure every thread has an accurate name:
    1. Human named via「命名：xxx」or「回复：xxx」
    2. Task title from workspace/PROGRESS_<ts>.json
    3. Root message text cleaned from mentions/URLs
    4. Historical name from thread_names.json
    5. Fallback timestamp label
    """
    rec = names.get(f"{ch}:{ts}") or {}
    if rec.get("name") and rec.get("msg_ts"):
        return rec["name"]
    prog_file = ROOT / "workspace" / f"PROGRESS_{ts}.json"
    if prog_file.exists():
        try:
            p = load(prog_file)
            title = str(p.get("title") or "").strip()
            if title and not p.get("auto") and title != "队长执行新任务中":
                return title
        except Exception:
            pass
    if root and root.get("text"):
        dname = default_name(root.get("text") or "")
        if dname and dname != "（无文字）":
            return dname
    if rec.get("name"):
        return rec["name"]
    return f"消息串_{ts[-6:]}"


def _account_table_fingerprint(blocks: list[dict]) -> list[dict]:
    """Return normalized account-table content for strict Slack read-back checks."""
    result = []
    for block in blocks or []:
        if block.get("type") != "table":
            continue
        rows = block.get("rows") or []
        if not rows:
            continue
        cells = [[str(cell.get("text") or "") for cell in row] for row in rows]
        headers = cells[0]
        if "账号" not in headers:
            continue
        required = ("状态", "数据源", "数据时间")
        missing_headers = [name for name in required if name not in headers]
        if missing_headers:
            raise RuntimeError(f"account table missing required headers: {missing_headers}")
        result.append({"headers": headers, "rows": cells[1:]})
    return result


def write_pin(tok: str, channel: str, text: str, blocks: list[dict], cst: dict, call=api) -> str:
    """Create/update a channel-pinned message (free). Same refresh loop as the progress bar."""
    # The state file is only a cache. Slack's pins.list is the source of truth: a previous
    # run can leave a newer, unpinned dashboard message in cst.pin_ts while the user opens
    # an older pinned card. Updating that cached timestamp would report success to the wrong
    # message and leave the visible Pin stale.
    pins = call(tok, "pins.list", {"channel": channel}, True)
    if not pins.get("ok"):
        raise RuntimeError(f"{channel}: cannot reconcile dashboard Pin: {pins.get('error')}")

    def is_dashboard(msg: dict) -> bool:
        # Slack API normalizes the folder emoji to :open_file_folder: in message text and
        # header blocks, so match the stable title text rather than its Unicode emoji.
        marker = "全网消息串与Bot账号池看板"
        if marker in str(msg.get("text") or ""):
            return True
        return any(marker in str(((b.get("text") or {}).get("text") or ""))
                   for b in (msg.get("blocks") or []) if b.get("type") == "header")

    pinned = [item.get("message") or {} for item in (pins.get("items") or [])
              if is_dashboard(item.get("message") or {})]
    # If duplicate dashboard Pins exist, update the newest one; the read-back below verifies
    # that this exact message is still pinned after the update.
    pin_ts = max((str(m.get("ts") or "") for m in pinned), key=lambda x: float(x or 0), default="")
    if pin_ts:
        cst["pin_ts"] = pin_ts
    else:
        # Never treat an unpinned cached message as the user's dashboard. Create and pin a
        # fresh anchor, then persist the actual returned Slack ts.
        pin_ts = ""
    payload = {"channel": channel, "text": text, "blocks": blocks}
    if pin_ts:
        r = call(tok, "chat.update", {**payload, "ts": pin_ts})
        if r.get("ok"):
            # Read back Slack's actual Pin and message; a successful update to another message
            # is not a successful dashboard refresh.
            verify_pins = call(tok, "pins.list", {"channel": channel}, True)
            verify_items = verify_pins.get("items") or [] if verify_pins.get("ok") else []
            is_pinned = any(str(((x.get("message") or {}).get("ts") or "")) == pin_ts
                            and is_dashboard(x.get("message") or {}) for x in verify_items)
            verify_msg = call(tok, "conversations.history", {
                "channel": channel, "latest": pin_ts, "oldest": pin_ts,
                "inclusive": True, "limit": 1
            }, True)
            verified = next((m for m in (verify_msg.get("messages") or [])
                             if str(m.get("ts") or "") == pin_ts), {}) if verify_msg.get("ok") else {}
            # Slack returns emoji shortcodes in message.text even when chat.update received
            # Unicode. Normalize this one title marker before comparing the read-back text.
            expected_text = text.replace("📂", ":open_file_folder:")
            expected_tables = _account_table_fingerprint(blocks)
            verified_tables = _account_table_fingerprint(verified.get("blocks") or [])
            expected_rows = sum(len(table["rows"]) for table in expected_tables)
            verified_rows = sum(len(table["rows"]) for table in verified_tables)
            rows_have_status = all(
                all(row[table["headers"].index(key)].strip() for key in ("状态", "数据源", "数据时间"))
                for table in verified_tables for row in table["rows"]
            )
            if (not is_pinned or verified.get("text") != expected_text
                    or len(verified.get("blocks") or []) != len(blocks)
                    or verified_tables != expected_tables
                    or verified_rows != expected_rows or not rows_have_status):
                raise RuntimeError(f"{channel}: Slack dashboard Pin read-back mismatch at {pin_ts}")
            # Keep a single visible dashboard Pin. Older duplicates are the source of
            # ambiguity that can make users open a stale card even after a successful update.
            for duplicate in pinned:
                duplicate_ts = str(duplicate.get("ts") or "")
                if duplicate_ts and duplicate_ts != pin_ts:
                    removed = call(tok, "pins.remove", {"channel": channel, "timestamp": duplicate_ts})
                    if not removed.get("ok") and removed.get("error") != "not_pinned":
                        raise RuntimeError(f"{channel}: duplicate dashboard Pin removal failed at {duplicate_ts}: {removed.get('error')}")
            cst["pin_ts"] = pin_ts
            side = load(PIN_STATE)
            side[channel] = {"ts": pin_ts, "at": time.time(), "mode": "pin-canvas-layout",
                             "rows": cst.get("rows"), "verified_blocks": len(verified.get("blocks") or []),
                             "verified_account_tables": len(verified_tables),
                             "verified_account_rows": verified_rows,
                             "verified_at": time.time()}
            save(PIN_STATE, side)
            sync_bookmark(tok, channel, pin_ts, call)
            ensure_pin_reaction(tok, channel, pin_ts, call)
            return "updated"
        log(f"{channel}: pin update failed ({r.get('error')}), reposting")
        pin_ts = ""
    r = call(tok, "chat.postMessage", payload)
    if not r.get("ok"):
        raise RuntimeError(f"pin post {channel}: {r.get('error')}")
    pin_ts = str(r.get("ts") or "")
    cst["pin_ts"] = pin_ts
    p = call(tok, "pins.add", {"channel": channel, "timestamp": pin_ts})
    if not p.get("ok") and p.get("error") not in ("already_pinned",):
        log(f"{channel}: pins.add -> {p.get('error')}")
    side = load(PIN_STATE)
    side[channel] = {"ts": pin_ts, "at": time.time(), "mode": "pin-canvas-layout",
                     "rows": cst.get("rows"), "verified_blocks": len(blocks),
                     "verified_at": time.time()}
    save(PIN_STATE, side)
    sync_bookmark(tok, channel, pin_ts, call)
    ensure_pin_reaction(tok, channel, pin_ts, call)
    return "created"


def once(dry: bool = False, force: bool = False, call=api) -> dict:
    st = load(STATE)
    tok = token()
    bot_uids = set(captains.bot_ids().values())
    base = permalink_base(tok, st, call)
    result = {}
    ch_list = channels(st)
    roots_by_chan_ts: dict[tuple[str, str], dict] = {}

    for ch in ch_list:
        cst = st.setdefault("by_channel", {}).setdefault(ch, {})
        if cst.get("unread_v") != UNREAD_V:
            # v3：就地基线历史积压为已读，保留 seen 水位，避免全量重扫 Slack 拖死目录刷新
            if cst.get("unread_v") is None:
                cst["seen"], cst["unread"] = {}, {}
            else:
                for u in (cst.get("unread") or {}).values():
                    if isinstance(u, dict):
                        baseline_unread(u)
                        u["init"] = True
            cst["unread_v"] = UNREAD_V
        seen = cst.setdefault("seen", {})
        unread = cst.setdefault("unread", {})
        full = cst.setdefault("full_scanned", {})
        roots = list_threads(tok, ch, call)
        if roots is None:
            log(f"{ch}: history failed, canvas unchanged")
            result[ch] = "history failed"
            continue
        for root in roots:
            roots_by_chan_ts[(ch, root["ts"])] = root
            scan_names(tok, ch, root, seen, bot_uids, call, unread, full)
            check_eyes(tok, ch, unread.get(root["ts"]) or {}, bot_uids, call, root["ts"])

    names = load(NAMES)
    global_rows = []
    # 严格只显示已在聊天界面发送「命名：」或「回复：」重命名的消息串，未命名的绝不显示！
    for k, rec in names.items():
        if ":" not in k:
            continue
        ch, ts = k.split(":", 1)
        name_val = str(rec.get("name") or "").strip()
        msg_ts = str(rec.get("msg_ts") or "").strip()
        if not name_val or not msg_ts:
            continue
        cst = st.get("by_channel", {}).get(ch, {})
        u = (cst.get("unread") or {}).get(ts) or {}
        n_new = unread_count(u)
        root = roots_by_chan_ts.get((ch, ts))
        last_val = float(root.get("latest_reply") or ts) if root else float(ts)
        link_val = thread_link(tok, base, ch, root, cst.setdefault("links", {}), call) if root else f"{base}/archives/{ch}/p{ts.replace('.', '')}?thread_ts={ts}&cid={ch}"
        global_rows.append({
            "ts": ts,
            "ch": ch,
            "name": name_val,
            "captain": captain_cell(ts),
            "status": status(ts),
            "new": n_new if n_new > 0 else 0,
            "visit": float(u.get("visit") or u.get("human") or 0),
            "last": last_val,
            "link": link_val
        })

    dual_host_tables = load_dual_host_tables()
    active_dashboard_channels = [MAIN, "C0EXAMPLE002"]

    for ch in ch_list:
        if ch not in active_dashboard_channels:
            continue
        cst = st.setdefault("by_channel", {}).setdefault(ch, {})
        acct_kw = dict(dual_host_tables=dual_host_tables)
        md = render(ch, global_rows, **acct_kw)
        pin_text, pin_blocks = render_blocks(ch, global_rows, **acct_kw)

        # data_digest 基于核心数据计算（排除秒级刷新时间戳，防止不必要的误判，但保留自动更新）
        data_digest = hashlib.sha256(
            (json.dumps([{k: r[k] for k in ("ts", "ch", "name", "status", "new", "last")} for r in global_rows], sort_keys=True)
             + json.dumps(dual_host_tables, sort_keys=True)).encode()
        ).hexdigest()

        if dry:
            print(md)
            result[ch] = f"dry {len(global_rows)} rows"
            continue

        mode = OUTPUT if OUTPUT in ("pin", "canvas", "both") else "pin"
        have_anchor = (mode in ("pin", "both") and cst.get("pin_ts")) or (
            mode in ("canvas", "both") and cst.get("canvas_id"))

        last_update_at = float(cst.get("updated_at") or 0)
        now_ts = time.time()
        time_to_refresh = (now_ts - last_update_at) >= POLL
        need_update = force or (data_digest != cst.get("data_digest")) or (not have_anchor) or time_to_refresh

        if not need_update and have_anchor:
            result[ch] = f"same {len(global_rows)} rows"
        else:
            try:
                parts = []
                if mode in ("pin", "both"):
                    how = write_pin(tok, ch, pin_text, pin_blocks, cst, call)
                    parts.append(f"pin:{how}")
                    curr_ch_rows = len([r for r in global_rows if r.get("ch") == ch])
                    log(f"{ch}: pin {how} (curr={curr_ch_rows}, total={len(global_rows)}) {cst.get('pin_ts')}")
                if mode in ("canvas", "both"):
                    how = write_canvas(tok, ch, md, cst, call)
                    parts.append(f"canvas:{how}")
                    log(f"{ch}: canvas {how} (total={len(global_rows)}) {cst.get('canvas_id')}")
                cst["data_digest"] = data_digest
                cst["updated_at"] = now_ts
                result[ch] = f"{'+'.join(parts)} {len(global_rows)} rows"
            except RuntimeError as exc:
                log(str(exc))
                result[ch] = "error"
        cst["rows"] = len(global_rows)
        save(STATE, st)
    return result


def main(argv: list[str]) -> int:
    force_cli = "--force" in argv
    if "--once" in argv or "--dry-run" in argv:
        print(json.dumps(once(dry="--dry-run" in argv, force=force_cli), ensure_ascii=False))
        return 0
    tok = token()
    while True:
        try:
            once()
        except Exception as exc:  # noqa: BLE001  keep the service alive
            log(f"error {exc!r}")
        for _ in range(max(1, POLL // 5)):
            time.sleep(5)
            st = load(STATE)
            manual_triggered = False
            for ch in [MAIN, "C0EXAMPLE002"]:
                cst = st.get("by_channel", {}).get(ch, {})
                pin_ts = cst.get("pin_ts")
                if pin_ts and check_manual_refresh(tok, ch, pin_ts):
                    log(f"Manual refresh triggered by MIA click in {ch}")
                    manual_triggered = True
                    break
            if manual_triggered:
                try:
                    once(force=True)
                except Exception as exc:
                    log(f"manual refresh error {exc!r}")
                break


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

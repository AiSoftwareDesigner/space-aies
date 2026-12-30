#!/usr/bin/env python3
"""One-shot health probe for a called bot, so the captain never waits blindly.

  bot_health.py <bot> [--thread <thread_ts>] [--since <call_ts>] [--json]
  bot_health.py all

Verdicts (what the captain does, see team-debate-collab references/waiting-and-health.md):
  working   在干活：回合在跑、进程在动或刚有动作 -> 继续等（单次最长 8 分钟）
  error     出错：呼叫之后日志里出现额度/认证/账号冷却等致命错误 -> 当场记「未完成」并写错误原文
  offline   离线：服务没在跑、Slack 断开、回合进程已死 -> 当场记「缺席」
  stuck     卡住：回合在跑但 3 分钟没有任何动作、进程也不动 -> 再探一次，满 8 分钟记「未完成」
  missed    没收到：本串没有回合在跑，也没有新错误 -> 先翻消息串确认没回，再呼叫一次
  idle      没指定消息串时：服务和连接正常
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
BUSY = ROOT / "state" / "busy"
PROGRESS = ROOT / "state" / "progress"

# bot -> (systemd user unit or "proc:<pattern>", Slack user id, adapter log)
BOTS = {
    "cursor": ("aigroupchat-cursor", "U0EXAMPLE003", "logs/cursor-adapter.log"),
    "antigravity": ("aigroupchat-agy", "U0EXAMPLE001", "logs/agy-adapter.log"),
    "claude": ("aigroupchat-claude", "U0EXAMPLE004", "logs/claude-adapter.log"),
    "chatgpt-codex-new": ("openab-chatgpt-codex-new", "U0EXAMPLE002", "logs/chatgpt-codex-new-adapter.log"),
    "geminiweb": ("aigroupchat-geminiweb@gemini-web1", "U0EXAMPLE005", "geminiweb/apps/gemini-web1/relay.log"),
    "chatgptweb": ("aigroupchat-web@chatgpt-web1", "U0EXAMPLE006", "chatgptweb/apps/chatgpt-web1/relay.log"),
    "workbuddy": ("proc:WorkBuddy AI/workbuddyai --no-sandbox", "U0EXAMPLE007", ""),
}
ALIASES = {"agy": "antigravity", "chatgpt": "chatgpt-codex-new", "codex": "chatgpt-codex-new",
           "chatgpt-leishen": "chatgpt-codex-new", "gemini": "geminiweb", "wb": "workbuddy"}
FATAL = re.compile(r"429|超过限制|额度|quota|Upgrade your plan|unpaid|insufficient|rate.?limit|所有账号都在冷却"
                   r"|401|403|unauthori[sz]ed|authentication|未登录|login required|account_inactive|invalid_auth", re.I)
STUCK_SEC = 180


def sh(*args: str) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=15).stdout.strip()
    except Exception:
        return ""


def service_ok(unit: str) -> tuple[bool, str]:
    if unit.startswith("proc:"):
        pat = unit[5:]
        out = sh("pgrep", "-f", pat)
        return (bool(out), "进程在跑" if out else "进程不在")
    state = sh("systemctl", "--user", "is-active", unit)
    return state == "active", f"{unit} {state or 'unknown'}"


def socket_ok(unit: str) -> tuple[bool, str]:
    if unit.startswith("proc:"):
        return True, "桌面应用自管连接"
    lines = sh("journalctl", "--user", "-u", unit, "--since", "-6h", "--no-pager", "-o", "cat").splitlines()
    last = ""
    for line in lines:
        low = line.lower()
        if "socket mode connected" in low or "slack connected" in low:
            last = "up"
        elif "socket mode" in low and ("disconnect" in low or "error" in low or "closed" in low):
            last = "down"
    if last == "down":
        return False, "Slack 连接最近一次记录是断开"
    return True, "Slack 已连接" if last == "up" else "近 6 小时无连接事件（视为正常）"


def proc_cpu(pids: list[int]) -> float:
    total = 0.0
    tick = os.sysconf("SC_CLK_TCK")
    for pid in pids:
        try:
            parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            total += (int(parts[11]) + int(parts[12])) / tick
        except (OSError, IndexError, ValueError):
            pass
    return total


def group_pids(pgid: int) -> list[int]:
    out = sh("pgrep", "-g", str(pgid))
    return [int(x) for x in out.split()] if out else []


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def recent_errors(log: str, since: float) -> list[str]:
    if not log:
        return []
    path = ROOT / log
    try:
        tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except OSError:
        return []
    out = []
    for line in tail:
        m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
        if not m:
            continue
        try:
            at = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if at >= since and FATAL.search(line):
            out.append(line[:240])
    return out


def probe(bot: str, thread: str = "", since: float = 0.0) -> dict:
    bot = ALIASES.get(bot, bot)
    unit, uid, log = BOTS[bot]
    since = since or time.time() - 900
    res = {"bot": bot, "thread": thread, "checks": []}
    ok, why = service_ok(unit)
    res["checks"].append(why)
    if not ok:
        return {**res, "verdict": "offline", "reason": why}
    ok, why = socket_ok(unit)
    res["checks"].append(why)
    if not ok:
        return {**res, "verdict": "offline", "reason": why}
    errs = recent_errors(log, since)
    if errs:
        res["errors"] = errs[-3:]
    marker = BUSY / f"{uid}_{thread}.json" if thread else None
    if not thread:
        if errs:
            return {**res, "verdict": "error", "reason": errs[-1]}
        return {**res, "verdict": "idle", "reason": "服务和连接正常"}
    if marker and marker.exists():
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        pid = int(info.get("pid") or 0)
        pgid = int(info.get("cli_pgid") or 0)
        age = time.time() - float(info.get("since") or time.time())
        res["checks"].append(f"本串回合已跑 {int(age)}s")
        if pid and not alive(pid):
            return {**res, "verdict": "offline", "reason": f"回合进程 {pid} 已退出但标记还在"}
        if errs:
            return {**res, "verdict": "error", "reason": errs[-1]}
        pids = group_pids(pgid) if pgid else ([pid] if pid else [])
        c0 = proc_cpu(pids)
        time.sleep(3)
        moving = proc_cpu(pids) - c0 > 0.05
        act = 0.0
        try:
            act = float(json.loads((PROGRESS / f"activity_{thread}.json").read_text()).get("at") or 0)
        except (OSError, ValueError):
            pass
        quiet = time.time() - max(act, float(info.get("since") or 0))
        res["checks"].append(f"进程{'在动' if moving else '没动'}，最近动作 {int(quiet)}s 前")
        if moving or quiet < STUCK_SEC:
            return {**res, "verdict": "working", "reason": "回合在跑且有动静"}
        return {**res, "verdict": "stuck", "reason": f"回合在跑但 {int(quiet)}s 没有任何动作，进程也不动"}
    if errs:
        return {**res, "verdict": "error", "reason": errs[-1]}
    return {**res, "verdict": "missed", "reason": "本串没有回合在跑，也没有新错误：可能没收到呼叫或已回复"}


LABEL = {"working": "在干活（继续等）", "error": "出错（记未完成）", "offline": "离线（记缺席）",
         "stuck": "卡住（再探一次，满 8 分钟记未完成）", "missed": "没收到（翻消息串后再呼叫）", "idle": "正常"}


def show(r: dict) -> str:
    lines = [f"{r['bot']}：{LABEL[r['verdict']]}｜{r['reason']}", "  检查：" + "；".join(r["checks"])]
    for e in r.get("errors", []):
        lines.append("  错误：" + e)
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("bot")
    p.add_argument("--thread", default="")
    p.add_argument("--since", type=float, default=0.0, help="呼叫消息的 ts（只看这之后的错误）")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    names = list(BOTS) if a.bot == "all" else [a.bot]
    results = [probe(n, a.thread, a.since) for n in names]
    print(json.dumps(results if a.bot == "all" else results[0], ensure_ascii=False, indent=2) if a.json
          else "\n".join(show(r) for r in results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

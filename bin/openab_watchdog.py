#!/usr/bin/env python3
"""OpenAB watchdog (runs every 2 min from openab-watchdog.timer). Never posts to Slack.

Per bot (cursor, antigravity, claude, chatgpt; unit openab-<agy|...>):
  1. unit active?                         (systemctl --user is-active)
  2. Socket Mode health from the journal  (last 'connected' vs later disconnect/error; reconnect loop)
  3. auth.test with the bot's own token   (token file; invalid_auth -> CRITICAL, no restart: restart cannot fix it)
  4. hung adapter                          (busy marker older than hard cap / dead pid; zombie children)
Remediation: restart the unit (ONE restart per run, per-bot exponential backoff, max 3/hour then CRITICAL),
remove orphan busy markers. Outage windows go to state/watchdog.json; when a bot is healthy again the
window is scanned read-only for missed human @-mentions (missed_mentions.py) and queued for
mention_followup.py, which re-dispatches each one once.
Details: logs/watchdog.log. State: state/watchdog.json.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(Path(__file__).resolve().parent))

UNITS = ["openab-cursor", "openab-agy", "openab-claude", "openab-chatgpt", "openab-workbuddy",
         "openab-canvas-bridge", "openab-broadcast-fanout"]
BOT_UNITS = UNITS[:4]
HELPERS = UNITS[len(BOT_UNITS):] + ["openab-progress", "openab-thread-index"]
# Gemini-web relays: watched like helpers, but only once their Slack tokens exist (add_app.sh)
GEMINIWEB_APPS = ["gemini-web1"]
HELPERS += [f"openab-geminiweb@{a}" for a in GEMINIWEB_APPS]
TIMERS = ["captain-succession.timer", "repairman.timer"]


def helper_ready(unit: str) -> bool:
    if unit.startswith("openab-geminiweb@"):
        d = ROOT / "geminiweb" / "apps" / unit.split("@", 1)[1]
        return (d / "bot.token").exists() and (d / "app.token").exists()
    return True
_NAME = {"agy": "antigravity", "codex": "chatgpt"}
BOTS = {_NAME.get(u[7:], u[7:]): u[7:] for u in BOT_UNITS}  # bot name -> unit/token prefix
STATE_PATH = ROOT / "state" / "watchdog.json"
LOG = ROOT / "logs" / "watchdog.log"
BUSY = ROOT / "state" / "busy"
STALE_SEC = int(os.environ.get("WD_SOCKET_STALE", "300"))      # socket down this long -> restart
LOOP_WINDOW, LOOP_MAX = 600, 6                                  # >=6 connect attempts in 10 min = reconnect loop
BUSY_CAP = int(os.environ.get("WD_BUSY_CAP", "7800"))           # > adapter CAP_SEC (7200) + margin
ZOMBIE_SEC = 600
MAX_PER_HOUR = 3
BACKOFF = [0, 240, 600]                                         # seconds since previous restart of this bot
BOOT_GRACE = 90                                                 # unit just (re)started: let it connect


def log(msg: str) -> None:
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + msg + "\n")


def sh(*args: str) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"bots": {}}


def save_state(st: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def unit_of(bot: str) -> str:
    return f"openab-{BOTS[bot]}"


def token_of(bot: str) -> str:
    try:
        return (ROOT / f"{BOTS[bot]}-bot.token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def bot_uid(bot: str) -> str:
    try:
        return json.loads((ROOT / "state" / "bot_ids.json").read_text()).get(bot, "")
    except (OSError, ValueError):
        return ""


# ---------- checks (pure parts are unit-tested) ----------

def socket_verdict(lines: list[tuple[float, str]], now: float) -> tuple[str, str]:
    """lines: (unix ts, text) of the unit journal. -> (ok|down|loop|unknown, why)."""
    rel = [(t, x) for t, x in lines if re.search(r"Socket Mode|websocket|disconnect|apps\.connections", x, re.I)]
    if not rel:
        return "unknown", "no socket lines"
    attempts = [t for t, x in rel if "connecting to Slack Socket Mode" in x and now - t <= LOOP_WINDOW]
    if len(attempts) >= LOOP_MAX:
        return "loop", f"{len(attempts)} connect attempts in {LOOP_WINDOW}s"
    last_ok = max([t for t, x in rel if "Socket Mode connected" in x] or [0.0])
    bad = [t for t, x in rel if t > last_ok and re.search(r"disconnect|error|fail|closed|retrying", x, re.I)]
    if bad:
        age = now - min(bad)
        return ("down" if age > STALE_SEC else "ok"), f"socket failing for {int(age)}s"
    return ("ok" if last_ok else "unknown"), ""


def journal(unit: str, since: str = "-2h") -> list[tuple[float, str]]:
    out = sh("journalctl", "--user", "-u", unit, "--since", since, "-o", "short-unix", "--no-pager")
    rows = []
    for line in out.splitlines():
        head, _, rest = line.partition(" ")
        try:
            rows.append((float(head), rest))
        except ValueError:
            pass
    return rows


def auth_check(bot: str) -> tuple[str, str]:
    """-> (ok|invalid|net, detail). Uses the same proxy/direct routing as the adapters."""
    tok = token_of(bot)
    if not tok:
        return "invalid", "no token file"
    try:
        import acp_common as ac
        r = ac.slack_api(tok, "auth.test", {}, get=True)
    except Exception as exc:  # noqa: BLE001
        return "net", type(exc).__name__
    if r.get("ok"):
        return "ok", str(r.get("user_id") or "")
    err = str(r.get("error") or "")
    if err in ("invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"):
        return "invalid", err
    return "net", err


def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, ValueError, IndexError):
        return False


def busy_markers(uid: str, now: float, busy_dir: Path | None = None) -> tuple[list[Path], list[Path]]:
    """-> (orphan markers: dead pid / unreadable, hung markers: live pid older than BUSY_CAP)."""
    orphan, hung = [], []
    busy_dir = busy_dir or BUSY
    if not uid:
        return orphan, hung
    for f in busy_dir.glob(f"{uid}_*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            since = float(data.get("since") or f.stat().st_mtime)
        except (OSError, ValueError):
            orphan.append(f)
            continue
        if not pid_alive(data.get("pid")):
            orphan.append(f)
        elif now - since > BUSY_CAP:
            hung.append(f)
    return orphan, hung


def oldest_turn(uid: str, busy_dir: Path | None = None) -> float:
    """Start time of the oldest running/orphan turn of uid (0 if none). Mentions that arrive during a
    turn sit in OpenAB's in-memory buffer; a restart drops them ("buffered_lost"), so an outage
    window must start at the turn start, not at the last healthy check."""
    best = 0.0
    for f in (busy_dir or BUSY).glob(f"{uid}_*.json") if uid else []:
        try:
            since = float(json.loads(f.read_text(encoding="utf-8")).get("since") or f.stat().st_mtime)
        except (OSError, ValueError):
            continue
        best = since if not best else min(best, since)
    return best


def outage_start(rec: dict, now: float) -> float:
    cands = [float(rec.get("last_ok") or rec.get("started") or now)]
    if rec.get("turn_since"):
        cands.append(float(rec["turn_since"]))
    return min(cands)


def unit_pids(unit: str) -> list[int]:
    cg = sh("systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit)
    path = Path("/sys/fs/cgroup") / cg.lstrip("/") / "cgroup.procs" if cg else None
    try:
        return [int(x) for x in path.read_text().split()] if path else []
    except (OSError, ValueError):
        return []


def zombies(unit: str) -> list[int]:
    out = []
    tick = os.sysconf("SC_CLK_TCK")
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except OSError:
        return out
    for pid in unit_pids(unit):
        try:
            f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if f[0] == "Z" and uptime - int(f[19]) / tick > ZOMBIE_SEC:
            out.append(pid)
    return out


def may_restart(rec: dict, now: float) -> tuple[bool, str]:
    hist = [t for t in rec.get("restarts", []) if now - t < 3600]
    rec["restarts"] = hist
    if len(hist) >= MAX_PER_HOUR:
        return False, "critical"
    if hist and now - hist[-1] < BACKOFF[min(len(hist), len(BACKOFF) - 1)]:
        return False, "backoff"
    return True, ""


def active_since(unit: str) -> float:
    v = sh("systemctl", "--user", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit)
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
        return time.time() - (up - int(v) / 1e6) if v and int(v) else 0.0
    except (OSError, ValueError):
        return 0.0


# ---------- main ----------

def check_bot(bot: str, rec: dict, now: float) -> list[str]:
    """Returns the list of problems that warrant a restart. Cleans orphan markers."""
    unit = unit_of(bot)
    problems = []
    t0 = oldest_turn(bot_uid(bot))
    if t0:
        rec["turn_since"] = t0 if not rec.get("turn_since") else min(float(rec["turn_since"]), t0)
    elif not rec.get("down_since"):
        rec.pop("turn_since", None)
    active = sh("systemctl", "--user", "is-active", unit)
    rec["active"] = active
    started = active_since(unit)
    if rec.get("started") and started and abs(started - rec["started"]) > 5 and not rec.get("down_since"):
        # restarted by someone else (crash/Restart=always/manual): treat the gap as an outage
        rec["down_since"] = outage_start(rec, now)
        log(f"{bot}: unit restarted at {time.strftime('%T', time.localtime(started))}; outage from last healthy check")
    rec["started"] = started
    if active not in ("active", "activating", "reloading"):
        problems.append(f"unit {active}")
    else:
        sock, why = socket_verdict(journal(unit), now)
        rec["socket"] = sock
        if sock in ("down", "loop") and now - started > BOOT_GRACE:
            problems.append(f"socket {sock}: {why}")
    auth, detail = auth_check(bot)
    rec["auth"] = auth
    if auth == "invalid":
        log(f"CRITICAL {bot}: auth.test {detail} (token problem; restart will not help)")
    orphan, hung = busy_markers(bot_uid(bot), now)
    for f in orphan:
        try:
            f.unlink()
            log(f"{bot}: removed orphan busy marker {f.name}")
        except OSError:
            pass
    if hung:
        problems.append(f"hung turn {', '.join(f.name for f in hung)}")
    z = zombies(unit) if active == "active" else []
    if z:
        problems.append(f"zombie children {z}")
    return problems


def main() -> int:
    now = time.time()
    st = load_state()
    st.setdefault("bots", {})
    restarted = False
    for bot in BOTS:
        unit = unit_of(bot)
        if sh("systemctl", "--user", "is-enabled", unit) not in ("enabled", "linked"):
            continue
        if not helper_ready(unit):
            continue
        rec = st["bots"].setdefault(bot, {})
        problems = check_bot(bot, rec, now)
        rec["checked"] = now
        rec["problems"] = problems
        if not problems and rec.get("auth") != "invalid":
            rec["healthy"] = True
            if rec.get("down_since"):
                win = {"bot": bot, "start": float(rec["down_since"]), "end": now}
                st.setdefault("outages", []).append(win)
                st["outages"] = st["outages"][-50:]
                log(f"{bot}: healthy again; outage {time.strftime('%T', time.localtime(win['start']))}"
                    f"-{time.strftime('%T', time.localtime(now))} queued for missed-mention scan")
                rec.pop("down_since", None)
                rec.pop("critical", None)
                rec.pop("turn_since", None)
            rec["last_ok"] = now
            continue
        rec["healthy"] = False
        rec.setdefault("down_since", outage_start(rec, now))
        log(f"{bot}: unhealthy: {'; '.join(problems) or 'auth'}")
        if not problems:
            continue
        ok, why = may_restart(rec, now)
        if not ok:
            if why == "critical" and not rec.get("critical"):
                rec["critical"] = now
                log(f"CRITICAL {bot}: {MAX_PER_HOUR} restarts in the last hour; not restarting again, needs a human")
            continue
        if restarted:
            log(f"{bot}: restart deferred (one restart per run)")
            continue
        sh("systemctl", "--user", "restart", unit)
        rec["restarts"].append(now)
        restarted = True
        log(f"{bot}: restarted {unit} ({len(rec['restarts'])}/h)")
    for unit in HELPERS:
        if sh("systemctl", "--user", "is-enabled", unit) not in ("enabled", "linked"):
            continue
        if not helper_ready(unit):
            continue
        active = sh("systemctl", "--user", "is-active", unit)
        if active not in ("active", "activating", "reloading") and not restarted:
            log(f"{unit} is {active}; restarting")
            sh("systemctl", "--user", "restart", unit)
            restarted = True
    for tunit in TIMERS:
        if sh("systemctl", "--user", "is-enabled", tunit) not in ("enabled", "linked"):
            continue
        active = sh("systemctl", "--user", "is-active", tunit)
        if active not in ("active", "activating", "reloading"):
            log(f"{tunit} is {active}; starting")
            sh("systemctl", "--user", "start", tunit)
    save_state(st)
    # missed mentions: scan finished outage windows of healthy bots (read-only Slack)
    if st.get("outages"):
        try:
            import missed_mentions
            missed_mentions.process(st)
            save_state(st)
        except Exception as exc:  # noqa: BLE001
            log(f"missed-mention scan error: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

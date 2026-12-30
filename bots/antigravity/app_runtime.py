"""Single Antigravity App runtime (ai-group-chat, Antigravity-leishen).

Design: docs/superpowers/specs/2026-11-12-antigravity-app-project-session-design.md

- One fixed data root (HOME) for projects/sessions.
- OAuth tickets stay per-account under homes/<acct>; only the active ticket is
  installed into the data root.
- Slack thread_ts -> project name; <=16 session slots per project; reuse keeps
  the same conversation id and prefixes a "new task" line.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

DIR = os.path.dirname(os.path.abspath(__file__))
# Fixed App data root — projects/conversations live here, not under homes/<acct>.
DATA_ROOT = os.environ.get(
    "AGY_APP_DATA_ROOT",
    os.path.join(DIR, "app-data"),
)
STATE_DIR = os.path.join(DIR, "state", "app")
ACTIVE_PATH = os.path.join(STATE_DIR, "active-account.json")
SLOTS_PATH = os.path.join(STATE_DIR, "project-sessions.json")
TICKET_LOCK_PATH = os.path.join(STATE_DIR, "active-ticket.lock")
# One real folder per Slack thread; the Antigravity project points at it like App-created projects do.
PROJECT_ROOTS = os.environ.get("AGY_APP_PROJECT_ROOTS", os.path.join(DIR, "project-roots"))
# The desktop App on this machine reads the real user's ~/.gemini; bot projects/conversations are linked there.
APP_GEMINI = os.path.join(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu"), ".gemini")
TZ = timezone(timedelta(hours=8))

MAX_SESSIONS_PER_PROJECT = 16
REUSE_PREFIX = (
    "这是新的任务，与该 session 先前对话无关；"
    "请以本消息为准，不要延续上一单的操作计划。\n\n"
)

# Slack thread_ts -> safe project name (agy may dislike bare dots-only ids).
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def project_name(thread_ts: str | None) -> str:
    raw = str(thread_ts or "").strip() or "no-thread"
    slug = _SLUG_RE.sub("-", raw).strip("-.") or "no-thread"
    if len(slug) > 80:
        slug = slug[:80]
    return slug


def ensure_layout() -> str:
    """Create data root + gemini layout. Returns DATA_ROOT."""
    os.makedirs(DATA_ROOT, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    for sub in (
        ".gemini/antigravity-cli",
        ".gemini/config/projects",
        ".gemini/antigravity-cli/conversations",
    ):
        os.makedirs(os.path.join(DATA_ROOT, sub), exist_ok=True)
    return DATA_ROOT


@contextmanager
def _locked(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        yield data
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)


def get_active_account() -> str | None:
    try:
        with open(ACTIVE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        name = str((data or {}).get("account") or "").strip()
        return name or None
    except (FileNotFoundError, ValueError, TypeError):
        return None


def set_active_account(name: str, reason: str = "") -> None:
    ensure_layout()
    os.makedirs(STATE_DIR, exist_ok=True)
    payload = {
        "account": name,
        "reason": reason,
        "at": datetime.now(TZ).isoformat(),
    }
    tmp = ACTIVE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, ACTIVE_PATH)


def oauth_src(acct: str) -> str:
    return os.path.join(
        DIR, "homes", acct, ".gemini", "antigravity-cli", "antigravity-oauth-token"
    )


def oauth_dst() -> str:
    ensure_layout()
    return os.path.join(
        DATA_ROOT, ".gemini", "antigravity-cli", "antigravity-oauth-token"
    )


def install_active_ticket(acct: str) -> None:
    """Copy account oauth into the shared App data root (single active ticket)."""
    src = oauth_src(acct)
    if not os.path.isfile(src):
        raise FileNotFoundError(f"no oauth for {acct}: {src}")
    dst = oauth_dst()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    shutil.copy2(src, tmp)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
    set_active_account(acct, reason="install_ticket")


def env_for_app(base: dict) -> dict:
    """HOME = shared data root; strip session bus so agy uses file token under DATA_ROOT."""
    ensure_layout()
    env = dict(base)
    env["HOME"] = DATA_ROOT
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    run = os.path.join(DATA_ROOT, ".run")
    os.makedirs(run, exist_ok=True)
    env["XDG_RUNTIME_DIR"] = run
    return env



def ensure_account_sees_projects(acct_home: str) -> None:
    """Per-HOME parallel: account HOME must see the same project descriptors as DATA_ROOT."""
    ensure_layout()
    src = os.path.join(DATA_ROOT, ".gemini", "config", "projects")
    dst_root = os.path.join(acct_home, ".gemini", "config")
    dst = os.path.join(dst_root, "projects")
    os.makedirs(dst_root, exist_ok=True)
    if os.path.islink(dst) or os.path.isdir(dst):
        # replace stale dir with symlink to shared projects
        if os.path.islink(dst):
            try:
                if os.readlink(dst) == src:
                    return
            except OSError:
                pass
            try:
                os.unlink(dst)
            except OSError:
                pass
        elif os.path.isdir(dst) and not os.path.islink(dst):
            # keep local files; also link missing from src
            try:
                for name in os.listdir(src):
                    s = os.path.join(src, name)
                    d = os.path.join(dst, name)
                    if not os.path.lexists(d):
                        os.symlink(s, d)
            except OSError:
                pass
            return
    try:
        os.symlink(src, dst)
    except OSError:
        os.makedirs(dst, exist_ok=True)

def cold_switch_account(acct: str, reason: str = "quota") -> None:
    """Cold ticket switch for the App data root (caller must stop child agy first)."""
    install_active_ticket(acct)
    set_active_account(acct, reason=reason)


def _flock_wait(fh, mode: int, timeout: float) -> None:
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            fcntl.flock(fh, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Antigravity active ticket is in use by another turn")
            time.sleep(0.2)


@contextmanager
def ticket_in_use(acct: str, timeout: float = 120.0):
    """Hold the App's single active ticket for one model call.

    Turns on the current ticket share the lock. Installing a different account's
    ticket needs the exclusive lock, so it waits until every turn on the old
    ticket has finished. Yields True when this call switched the ticket.
    """
    ensure_layout()
    fh = open(TICKET_LOCK_PATH, "a+", encoding="utf-8")
    try:
        if get_active_account() == acct and os.path.isfile(oauth_dst()):
            _flock_wait(fh, fcntl.LOCK_SH, timeout)
            if get_active_account() == acct:
                yield False
                return
            fcntl.flock(fh, fcntl.LOCK_UN)
        _flock_wait(fh, fcntl.LOCK_EX, timeout)
        switched = get_active_account() != acct or not os.path.isfile(oauth_dst())
        if switched:
            cold_switch_account(acct, reason="selected")
        fcntl.flock(fh, fcntl.LOCK_SH)
        yield switched
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def _slots_blank() -> dict:
    return {"projects": {}}


def allocate_session(thread_ts: str, lane: str = "main") -> dict[str, Any]:
    """Sticky <=16 slots per project. Returns slot record + reuse flag.

    lane: 'main' or a stable side key (e.g. message id). Same lane reuses its slot.
    """
    ensure_layout()
    pname = project_name(thread_ts)
    now = time.time()
    with _locked(SLOTS_PATH) as st:
        projects = st.setdefault("projects", {})
        proj = projects.setdefault(pname, {"thread_ts": thread_ts, "slots": {}})
        slots: dict = proj.setdefault("slots", {})
        # Sticky: same lane -> same slot
        for sid, rec in slots.items():
            if rec.get("lane") == lane:
                reused = bool(rec.get("used_once"))
                rec["last_used"] = now
                rec["used_once"] = True
                return {
                    "project": pname,
                    "session_key": sid,
                    "conversation_id": rec.get("conversation_id") or "",
                    "reused": reused and lane != "main",
                    "lane": lane,
                }
        if len(slots) < MAX_SESSIONS_PER_PROJECT:
            sid = f"s{len(slots)}"
            slots[sid] = {
                "lane": lane,
                "conversation_id": "",
                "created": now,
                "last_used": now,
                "used_once": False,
            }
            return {
                "project": pname,
                "session_key": sid,
                "conversation_id": "",
                "reused": False,
                "lane": lane,
            }
        # Reuse LRU slot (keep session_key / conversation_id)
        lru_sid = min(slots.items(), key=lambda kv: float(kv[1].get("last_used") or 0))[0]
        rec = slots[lru_sid]
        rec["lane"] = lane
        rec["last_used"] = now
        return {
            "project": pname,
            "session_key": lru_sid,
            "conversation_id": rec.get("conversation_id") or "",
            "reused": True,
            "lane": lane,
        }


def bind_conversation(thread_ts: str, session_key: str, conversation_id: str) -> None:
    pname = project_name(thread_ts)
    with _locked(SLOTS_PATH) as st:
        rec = (((st.get("projects") or {}).get(pname) or {}).get("slots") or {}).get(session_key)
        if isinstance(rec, dict):
            rec["conversation_id"] = conversation_id or ""
            rec["last_used"] = time.time()
    if conversation_id:
        publish_conversation(conversation_id)


def _link_into_app(src: str, dst: str) -> None:
    """Symlink a bot file into the desktop App's ~/.gemini; never replaces the user's own files."""
    if not os.path.exists(src) or os.path.lexists(dst):
        return
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(src, dst)
    except OSError:
        pass


def publish_project(name: str) -> None:
    _link_into_app(os.path.join(DATA_ROOT, ".gemini", "config", "projects", f"{name}.json"),
                   os.path.join(APP_GEMINI, "config", "projects", f"{name}.json"))


def publish_conversation(conversation_id: str) -> None:
    _link_into_app(os.path.join(DATA_ROOT, ".gemini", "antigravity-cli", "conversations", f"{conversation_id}.db"),
                   os.path.join(APP_GEMINI, "antigravity", "conversations", f"{conversation_id}.db"))


def sync_project_rules(thread_ts: str | None, rules: str) -> bool:
    """Keep the project's GEMINI.md (auto-loaded by agy) equal to the latest team rules + thread memory.

    Called before every turn, so old projects pick up new rules too. Returns True when the file changed."""
    body = (rules or "").strip()
    if not body:
        return False
    body += "\n"
    path = os.path.join(project_workspace_dir(thread_ts), "GEMINI.md")
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == body:
                return False
    except FileNotFoundError:
        pass
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    os.replace(tmp, path)
    return True


def with_reuse_prefix(prompt: str, reused: bool) -> str:
    if not reused:
        return prompt
    return REUSE_PREFIX + prompt


def project_argv(thread_ts: str | None) -> list[str]:
    """Flags to pass to agy for this Slack thread's project."""
    ensure_layout()
    name = project_name(thread_ts)
    # Prefer attaching by name; --new-project on first use is handled by ensure_project_file.
    ensure_project_file(name, thread_ts)
    return ["--project", name]


def project_workspace_dir(thread_ts: str | None) -> str:
    """Real folder named after the Slack thread; the project's git folder resource."""
    path = os.path.join(PROJECT_ROOTS, project_name(thread_ts))
    os.makedirs(path, exist_ok=True)
    if not os.path.isdir(os.path.join(path, ".git")):
        subprocess.run(["git", "init", "-q", "-b", "main", path], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path


def ensure_project_file(name: str, thread_ts: str | None = None) -> str:
    """Write the project descriptor in the same shape Antigravity App writes for its own projects."""
    ensure_layout()
    path = os.path.join(DATA_ROOT, ".gemini", "config", "projects", f"{name}.json")
    root = project_workspace_dir(thread_ts or name)
    meta = {
        "id": name,
        "name": name,
        "projectResources": {
            "resources": [
                {"gitFolder": {"folderUri": "file://" + root, "defaultBranch": "main", "allowWrite": True}}
            ]
        },
    }
    try:
        with open(path, encoding="utf-8") as f:
            current = json.load(f)
    except (FileNotFoundError, ValueError):
        current = None
    if isinstance(current, dict) and current.get("projectResources") == meta["projectResources"] \
            and "thread_ts" not in current:
        publish_project(name)
        return path
    if isinstance(current, dict):
        current.pop("thread_ts", None)
        current.update({"id": name, "name": name, "projectResources": meta["projectResources"]})
        meta = current
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    publish_project(name)
    return path

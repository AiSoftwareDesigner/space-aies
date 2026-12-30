"""Cursor App runtime: one Slack thread_ts -> one project root -> one ACP session cwd.

Same product model as Antigravity/Codex:
- bots/cursor/project-roots/<thread_ts>/ is the Cursor --workspace / session cwd
- AGENTS.md symlinks to rules/CORE.md
- shared-workspace/ symlinks to ai-group-chat/workspace (THREAD_*/DEBATE_* access)
- Chat continuity stays in the Cursor Agent session for that project (OpenAB thread_map)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

DIR = Path(__file__).resolve().parent
ROOT = DIR.parent.parent  # ai-group-chat
SHARED_WS = Path(os.environ.get("BOTS_SHARED_DIR") or (ROOT / "workspace"))
RULES_CORE = ROOT / "rules" / "CORE.md"
PROJECT_ROOTS = Path(
    os.environ.get("CURSOR_APP_PROJECT_ROOTS") or (DIR / "project-roots")
)
STATE_DIR = Path(os.environ.get("CURSOR_APP_STATE") or (DIR / "state" / "app"))
SLOTS_PATH = STATE_DIR / "project-sessions.json"
THREAD_MAP = ROOT / "state" / "cursor" / ".openab" / "thread_map.json"
# NOTE: OpenAB owns state/cursor/.openab/session_meta.json and expects string values.
# Writing objects there caused "corrupt mapping file" on every restart and broke restore.
SESSION_META = ROOT / "bots" / "cursor" / "state" / "session_meta.json"

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def project_name(thread_ts: str | None) -> str:
    raw = str(thread_ts or "").strip() or "no-thread"
    if raw.startswith("slack:"):
        raw = raw.split(":", 1)[1]
    slug = _SLUG_RE.sub("-", raw).strip("-.") or "no-thread"
    return slug[:80]


def ensure_layout() -> Path:
    PROJECT_ROOTS.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return PROJECT_ROOTS


def project_workspace_dir(thread_ts: str | None) -> str:
    """On-disk Cursor project named after Slack thread_ts."""
    ensure_layout()
    pname = project_name(thread_ts)
    path = PROJECT_ROOTS / pname
    path.mkdir(parents=True, exist_ok=True)
    agents = path / "AGENTS.md"
    if RULES_CORE.is_file():
        try:
            if agents.is_symlink() or agents.exists():
                if not (agents.is_symlink() and os.path.realpath(agents) == os.path.realpath(RULES_CORE)):
                    agents.unlink()
            if not agents.exists():
                agents.symlink_to(RULES_CORE)
        except OSError:
            if not agents.exists():
                agents.write_text(RULES_CORE.read_text(encoding="utf-8"), encoding="utf-8")
    shared = path / "shared-workspace"
    try:
        if shared.is_symlink() or shared.exists():
            if not (shared.is_symlink() and os.path.realpath(shared) == os.path.realpath(SHARED_WS)):
                if shared.is_symlink():
                    shared.unlink()
        if not shared.exists():
            shared.symlink_to(SHARED_WS)
    except OSError:
        pass
    ts = project_name(thread_ts)
    int_part = ts.split(".")[0]
    candidates = [
        SHARED_WS / ("THREAD_%s_MEMORY.md" % int_part),
        SHARED_WS / ("THREAD_%s_MEMORY.md" % ts),
    ]
    link = path / "THREAD_MEMORY.md"
    for src in candidates:
        if src.is_file():
            try:
                if link.is_symlink() or link.exists():
                    if not (link.is_symlink() and os.path.realpath(link) == os.path.realpath(src)):
                        link.unlink()
                if not link.exists():
                    link.symlink_to(src)
            except OSError:
                pass
            break
    readme = path / "README.md"
    if not readme.is_file():
        readme.write_text(
            "# Cursor project for Slack thread `%s`\n\n"
            "- One message thread <-> one project <-> one Cursor ACP session cwd\n"
            "- Team rules: `AGENTS.md` -> `rules/CORE.md`\n"
            "- Shared artifacts: `shared-workspace/` -> `%s`\n" % (pname, SHARED_WS),
            encoding="utf-8",
        )
    meta = path / ".cursor-project.json"
    payload = {
        "thread_ts": str(thread_ts or pname),
        "project": pname,
        "root": str(path),
        "engine": "cursor",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    tmp = str(meta) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, meta)
    if not (path / ".git").is_dir():
        subprocess.run(
            ["git", "init", "-q", "-b", "main", str(path)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return str(path)


def ensure_thread_project(thread_ts: str | None) -> dict[str, Any]:
    root = project_workspace_dir(thread_ts)
    return {
        "project": project_name(thread_ts),
        "root": root,
        "thread_ts": str(thread_ts or ""),
    }


def reverse_thread_map(session_id: str | None) -> str:
    sid = str(session_id or "").strip()
    if not sid or not THREAD_MAP.is_file():
        return ""
    try:
        data = json.loads(THREAD_MAP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    for key, val in data.items():
        if str(val) == sid:
            k = str(key)
            return k.split(":", 1)[1] if k.startswith("slack:") else k
    return ""


def env_thread_ts() -> str:
    for key in ("OPENAB_THREAD_TS", "OPENAB_THREAD_ID", "CURSOR_THREAD_TS"):
        raw = str(os.environ.get(key) or "").strip()
        if not raw:
            continue
        if raw.startswith("slack:"):
            raw = raw.split(":", 1)[1]
        return raw
    return ""


def resolve_thread_ts(session_id: str | None = None, ctx: dict | None = None) -> str:
    if ctx:
        try:
            import sys
            sys.path.insert(0, str(ROOT / "bin"))
            import acp_common as ac  # type: ignore
            ts = ac.thread_ts(ctx) or ""
            if ts:
                return ts
        except Exception:
            pass
    ts = env_thread_ts()
    if ts:
        return ts
    return reverse_thread_map(session_id)


def resolve_project_cwd(session_id: str | None = None, ctx: dict | None = None, thread_ts: str | None = None) -> str:
    ts = (thread_ts or "").strip() or resolve_thread_ts(session_id, ctx)
    if not ts:
        return project_workspace_dir("unbound")
    return ensure_thread_project(ts)["root"]


def bind_session_meta(session_id: str, thread_ts: str, project_root: str, pid: int | None = None) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    SESSION_META.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(SESSION_META.read_text(encoding="utf-8")) if SESSION_META.is_file() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[sid] = {
        "thread_ts": thread_ts,
        "project": project_name(thread_ts),
        "root": project_root,
        "pid": pid,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    tmp = str(SESSION_META) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, SESSION_META)


def allocate_session(thread_ts: str, lane: str = "main") -> dict[str, Any]:
    ensure_layout()
    info = ensure_thread_project(thread_ts)
    pname = info["project"]
    now = time.time()
    try:
        st = json.loads(SLOTS_PATH.read_text(encoding="utf-8")) if SLOTS_PATH.is_file() else {}
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    projects = st.setdefault("projects", {})
    proj = projects.setdefault(pname, {"thread_ts": thread_ts, "slots": {}})
    slots = proj.setdefault("slots", {})
    for sid, rec in list(slots.items()):
        if rec.get("lane") == lane:
            rec["last_used"] = now
            tmp = str(SLOTS_PATH) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, SLOTS_PATH)
            return {
                "project": pname,
                "session_key": sid,
                "root": info["root"],
                "reused": True,
                "lane": lane,
            }
    sid = "%s-1" % lane
    slots[sid] = {"lane": lane, "last_used": now, "used_once": False}
    tmp = str(SLOTS_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, SLOTS_PATH)
    return {
        "project": pname,
        "session_key": sid,
        "root": info["root"],
        "reused": False,
        "lane": lane,
    }


if __name__ == "__main__":
    import sys
    ts = sys.argv[1] if len(sys.argv) > 1 else env_thread_ts() or "unbound"
    print(resolve_project_cwd(thread_ts=ts))

"""ChatGPT-Codex App runtime (chatgpt-codex-new on ai-group-chat).

Same product model as Antigravity App/Project/Session, for Codex:

- One shared data root (app-data) holds projects and sessions for every account.
- Each account runs through entries/<acct>: everything links to app-data except its own
  auth.json, ipc and .codex-global-state.json, so several accounts run at once (MAX_RUNNING).
- Slack thread_ts -> project; <=16 sticky session slots; reuse keeps conversation id
  and prefixes a new-task line. Project AGENTS.md is the shared memory of its sessions.
- Team constitution and skills are installed into app-data (sync_codex_rules); prompts carry
  only per-turn lines (slim_rules).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DIR = os.path.dirname(os.path.abspath(__file__))
DATA_ROOT = os.environ.get("CODEX_APP_DATA_ROOT", os.path.join(DIR, "app-data"))
STATE_DIR = os.path.join(DIR, "state", "app")
SLOTS_PATH = os.path.join(STATE_DIR, "project-sessions.json")
HOMES_DIR = os.environ.get("CODEX_APP_HOMES", os.path.join(DIR, "homes"))
TZ = timezone(timedelta(hours=8))


def _unflock(fh) -> None:
    try:
        fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


MAX_SESSIONS_PER_PROJECT = 16
REUSE_PREFIX = (
    "这是新的任务，与该 session 先前对话无关；"
    "请以本消息为准，不要延续上一单的操作计划。\n\n"
)
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def project_name(thread_ts: str | None) -> str:
    raw = str(thread_ts or "").strip() or "no-thread"
    slug = _SLUG_RE.sub("-", raw).strip("-.") or "no-thread"
    return slug[:80]


def ensure_layout() -> str:
    os.makedirs(DATA_ROOT, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    for sub in ("sessions", "tmp", "projects"):
        os.makedirs(os.path.join(DATA_ROOT, sub), exist_ok=True)
    return DATA_ROOT


@contextmanager
def _locked(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a", encoding="utf-8") as lk:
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


def auth_src(acct: str) -> str:
    return os.path.join(HOMES_DIR, acct, "auth.json")


def project_workspace_dir(thread_ts: str | None) -> str:
    """On-disk workspace whose basename is the Slack thread_ts (Codex UI project name)."""
    ensure_layout()
    pname = project_name(thread_ts)
    root = os.environ.get(
        "CODEX_APP_PROJECT_ROOTS",
        os.path.join(DIR, "project-roots"),
    )
    path = os.path.join(root, pname)
    os.makedirs(path, exist_ok=True)
    # Codex UI treats git workspaces as first-class projects more reliably.
    git_dir = os.path.join(path, ".git")
    if not os.path.isdir(git_dir):
        subprocess.run(
            ["git", "init", "-q", path],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        readme = os.path.join(path, "README.md")
        if not os.path.isfile(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(f"# Slack thread project `{pname}`\n")
    return path


def _upsert_codex_state_project(state_db: str, name: str, root_path: str) -> str | None:
    """Insert/update projects + project_roots in a Codex state_5.sqlite. Returns project id."""
    import sqlite3
    import uuid

    if not os.path.isfile(state_db):
        return None
    root_path = os.path.realpath(root_path)
    con = sqlite3.connect(state_db, timeout=30)
    try:
        con.execute("PRAGMA busy_timeout=30000")
        cur = con.cursor()
        # Prefer existing root mapping
        row = cur.execute(
            "SELECT project_id FROM project_roots WHERE path = ? LIMIT 1",
            (root_path,),
        ).fetchone()
        if row:
            pid = row[0]
            cur.execute(
                "UPDATE projects SET name = ?, updated_at_ms = ? WHERE id = ?",
                (name, int(time.time() * 1000), pid),
            )
            con.commit()
            return str(pid)
        row = cur.execute(
            "SELECT id FROM projects WHERE name = ? LIMIT 1",
            (name,),
        ).fetchone()
        now = int(time.time() * 1000)
        if row:
            pid = row[0]
            cur.execute(
                "UPDATE projects SET updated_at_ms = ? WHERE id = ?",
                (now, pid),
            )
        else:
            # ulid-like uuid for Codex ids
            pid = str(uuid.uuid4())
            # Codex uses 01... style; keep uuid if needed — App accepts string ids.
            # Prefer Crockford-ish: use uuid4 hex prefixed with 01 for sort affinity.
            pid = "01" + uuid.uuid4().hex[:30]
            pos = cur.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM projects").fetchone()[0]
            cur.execute(
                "INSERT INTO projects(id, name, metadata, position, created_at_ms, updated_at_ms) VALUES (?,?,?,?,?,?)",
                (pid, name, "{}", int(pos), now, now),
            )
            key = str(uuid.uuid4())
            cur.execute(
                "INSERT OR REPLACE INTO project_idempotency_keys(key, project_id, created_at_ms) VALUES (?,?,?)",
                (key, pid, now),
            )
        # root row
        exists = cur.execute(
            "SELECT 1 FROM project_roots WHERE project_id = ? AND path = ?",
            (pid, root_path),
        ).fetchone()
        if not exists:
            pos = cur.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM project_roots WHERE project_id = ?",
                (pid,),
            ).fetchone()[0]
            cur.execute(
                "INSERT INTO project_roots(project_id, position, path) VALUES (?,?,?)",
                (pid, int(pos), root_path),
            )
        con.commit()
        return str(pid)
    finally:
        con.close()


def _upsert_electron_local_project(project_id: str, name: str, root_path: str) -> None:
    """Keep ChatGPT Electron sidebar in sync via .codex-global-state.json local-projects."""
    import json

    path = os.path.join(os.path.expanduser("~"), ".codex", ".codex-global-state.json")
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    local = data.setdefault("local-projects", {})
    if not isinstance(local, dict):
        local = {}
        data["local-projects"] = local
    root_path = os.path.realpath(root_path)
    # Reuse existing id if same root already present under another key
    for pid, rec in list(local.items()):
        if not isinstance(rec, dict):
            continue
        roots = rec.get("rootPaths") or []
        if root_path in roots or rec.get("name") == name:
            rec["name"] = name
            rec["rootPaths"] = [root_path]
            rec["updatedAt"] = int(time.time() * 1000)
            local[pid] = rec
            break
    else:
        local[project_id] = {
            "id": project_id,
            "name": name,
            "rootPaths": [root_path],
            "createdAt": int(time.time() * 1000),
            "updatedAt": int(time.time() * 1000),
        }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def ensure_codex_ui_project(thread_ts: str | None) -> dict[str, str]:
    """Create a real Codex/ChatGPT App project named exactly after Slack thread_ts.

    Returns {name, root, project_id_app, project_id_user}.
    Registers into both App CODEX_HOME state DB and ~/.codex (user UI).
    """
    pname = project_name(thread_ts)
    root = project_workspace_dir(thread_ts)
    ensure_project_file(pname, thread_ts)
    app_db = os.path.join(DATA_ROOT, "state_5.sqlite")
    user_db = os.path.join(os.path.expanduser("~"), ".codex", "state_5.sqlite")
    pid_app = _upsert_codex_state_project(app_db, pname, root) or ""
    pid_user = _upsert_codex_state_project(user_db, pname, root) or ""
    if pid_user:
        _upsert_electron_local_project(pid_user, pname, root)
    elif pid_app:
        _upsert_electron_local_project(pid_app, pname, root)
    return {
        "name": pname,
        "root": root,
        "project_id_app": pid_app,
        "project_id_user": pid_user,
    }


def _project_exists(state_db: str, name: str) -> bool:
    import sqlite3

    if not os.path.isfile(state_db):
        return False
    con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=30)
    try:
        return con.execute("SELECT 1 FROM projects WHERE name = ? LIMIT 1", (name,)).fetchone() is not None
    finally:
        con.close()


def conversation_cwd(conversation_id: str) -> str:
    import sqlite3

    db = os.path.join(DATA_ROOT, "state_5.sqlite")
    if not conversation_id or not os.path.isfile(db):
        return ""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        row = con.execute("SELECT cwd FROM threads WHERE id = ?", (conversation_id,)).fetchone()
        return str(row[0] or "") if row else ""
    finally:
        con.close()


def ensure_thread_project(thread_ts: str | None, slot: dict[str, Any]) -> dict[str, Any]:
    """Bind this Slack thread to the project named exactly thread_ts before any session runs.

    Threads that predate the project architecture have no project, or a session
    opened outside the project root. Create the project if it is missing, and drop
    a session that lives outside the project root so the next run opens a fresh
    session inside the project (thread memory is re-seeded by the caller).
    """
    pname = project_name(thread_ts)
    user_db = os.path.join(os.path.expanduser("~"), ".codex", "state_5.sqlite")
    app_db = os.path.join(DATA_ROOT, "state_5.sqlite")
    existed = _project_exists(user_db, pname) and _project_exists(app_db, pname)
    info: dict[str, Any] = dict(ensure_codex_ui_project(thread_ts))
    info["created"] = not existed
    info["legacy_session_dropped"] = ""
    conv = slot.get("conversation_id") or ""
    if conv:
        cwd = conversation_cwd(conv)
        if cwd and os.path.realpath(cwd) != os.path.realpath(info["root"]):
            bind_conversation(thread_ts or "", slot["session_key"], "")
            slot["conversation_id"] = ""
            info["legacy_session_dropped"] = f"{conv} (cwd={cwd})"
    return info


def ensure_project_file(name: str, thread_ts: str | None = None) -> str:
    ensure_layout()
    path = os.path.join(DATA_ROOT, "projects", f"{name}.json")
    if not os.path.isfile(path):
        meta = {"id": name, "name": name, "thread_ts": thread_ts or name, "engine": "codex"}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    return path


def allocate_session(thread_ts: str, lane: str = "main") -> dict[str, Any]:
    ensure_layout()
    pname = project_name(thread_ts)
    ensure_project_file(pname, thread_ts)
    now = time.time()
    with _locked(SLOTS_PATH) as st:
        projects = st.setdefault("projects", {})
        proj = projects.setdefault(pname, {"thread_ts": thread_ts, "slots": {}})
        slots: dict = proj.setdefault("slots", {})
        for sid, rec in slots.items():
            if rec.get("lane") == lane:
                # Same lane = sticky continue; never inject reuse/"新任务" prefix.
                rec["last_used"] = now
                rec["used_once"] = True
                return {
                    "project": pname,
                    "session_key": sid,
                    "conversation_id": rec.get("conversation_id") or "",
                    "reused": False,
                    "lane": lane,
                }
        if len(slots) < MAX_SESSIONS_PER_PROJECT:
            used = set(slots.keys())
            sid = next((f"s{i}" for i in range(MAX_SESSIONS_PER_PROJECT) if f"s{i}" not in used), None)
            if sid is None:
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


def with_reuse_prefix(prompt: str, reused: bool) -> str:
    if not reused:
        return prompt
    return REUSE_PREFIX + prompt


def release_slot(thread_ts: str, session_key: str) -> bool:
    pname = project_name(thread_ts)
    with _locked(SLOTS_PATH) as st:
        slots = (((st.get("projects") or {}).get(pname) or {}).get("slots") or {})
        if session_key in slots:
            del slots[session_key]
            return True
    return False


# ---------- per-account entries over one shared data root ----------
# Each account runs with CODEX_HOME = entries/<acct>. Everything in the entry links to
# DATA_ROOT (projects, sessions, state DBs) except the files that must stay per process:
# the account's own ticket, the IPC socket dir (owner-checked), and the UI state file
# (Codex replaces it atomically, which would turn a link into a private copy anyway).
import sys as _sys

ENTRIES_DIR = os.path.join(DIR, "entries")
_PRIVATE_ITEMS = {"auth.json", "ipc", ".codex-global-state.json"}


def _rt_log(msg: str) -> None:
    print(msg, file=_sys.stderr, flush=True)


def _same_file_content(a: str, b: str) -> bool:
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def _atomic_copy(src: str, dst: str) -> None:
    tmp = f"{dst}.tmp{os.getpid()}"
    shutil.copy2(src, tmp)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)


def account_entry(acct: str) -> str:
    """Create/refresh entries/<acct> and return it for use as CODEX_HOME."""
    ensure_layout()
    entry = os.path.join(ENTRIES_DIR, acct)
    os.makedirs(entry, exist_ok=True)
    for item in os.listdir(DATA_ROOT):
        if item in _PRIVATE_ITEMS or ".tmp" in item:
            continue
        link = os.path.join(entry, item)
        if os.path.islink(link):
            continue
        if os.path.exists(link):
            _rt_log(f"entry {acct}: private copy of shared item {item!r} left in place")
            continue
        os.symlink(os.path.join(DATA_ROOT, item), link)
    # Items Codex created inside an entry belong in the shared root.
    for item in os.listdir(entry):
        path = os.path.join(entry, item)
        if item in _PRIVATE_ITEMS or ".tmp" in item or os.path.islink(path):
            continue
        shared = os.path.join(DATA_ROOT, item)
        if not os.path.exists(shared):
            os.replace(path, shared)
            os.symlink(shared, path)
            _rt_log(f"entry {acct}: moved new item {item!r} into shared root")
    os.makedirs(os.path.join(entry, "ipc"), mode=0o700, exist_ok=True)
    src = auth_src(acct)
    dst = os.path.join(entry, "auth.json")
    if not os.path.isfile(src):
        raise FileNotFoundError(f"no auth for {acct}: {src}")
    # HARD 2026-11-22: entries/auth is a runtime copy only; always refresh from shared homes pool.
    # HARD 2026-11-25: never overwrite a real entry RT with local-no-refresh placeholder.
    def _rt_len(path: str) -> int:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return len(((data.get("tokens") or {}).get("refresh_token") or ""))
        except Exception:
            return 0
    # CHATGPT_KEEP_ENTRY_RT
    if not os.path.isfile(dst) or not _same_file_content(src, dst):
        src_rt, dst_rt = _rt_len(src), _rt_len(dst) if os.path.isfile(dst) else 0
        if dst_rt >= 80 and src_rt < 80:
            _rt_log(f"entry {acct}: keep real RT (homes placeholder)")
        else:
            try:
                _atomic_copy(src, dst)
            except PermissionError:
                try:
                    os.chmod(dst, 0o600)
                except OSError:
                    pass
                _atomic_copy(src, dst)
    return entry


def writeback_auth(acct: str, entry: str) -> bool:
    """Codex refreshed the ticket inside the entry: store it back in the account's own home."""
    src = os.path.join(entry, "auth.json")
    dst = auth_src(acct)
    if not os.path.isfile(src) or _same_file_content(src, dst):
        return False
    if os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
        return False
    _atomic_copy(src, dst)
    _rt_log(f"entry {acct}: refreshed ticket written back to {dst}")
    return True


def env_for_account(base: dict, acct: str) -> tuple[dict, str]:
    entry = account_entry(acct)
    env = dict(base)
    env["CODEX_HOME"] = entry
    env.setdefault("HOME", os.environ.get("BOTS_REAL_HOME", os.path.expanduser("~")))
    return env, entry


# ---------- machine-wide run slots + memory guard ----------
RUN_SLOTS_DIR = os.path.join(STATE_DIR, "run-slots")
MAX_RUNNING = max(1, int(os.environ.get("CODEX_NEW_MAX_RUNNING", "8")))
MIN_FREE_MB = int(os.environ.get("CODEX_NEW_MIN_FREE_MB", "3072"))


def mem_available_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 1 << 30


@contextmanager
def run_slot(timeout: float = 900.0, on_wait=None):
    """At most MAX_RUNNING codex turns on this machine; wait while free memory is below MIN_FREE_MB."""
    os.makedirs(RUN_SLOTS_DIR, exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout)
    waited = False
    while True:
        if mem_available_mb() >= MIN_FREE_MB:
            for i in range(MAX_RUNNING):
                fh = open(os.path.join(RUN_SLOTS_DIR, f"slot{i}.lock"), "a+", encoding="utf-8")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    fh.close()
                    continue
                try:
                    yield i
                finally:
                    _unflock(fh)
                return
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"chatgpt-codex-new busy: {MAX_RUNNING} turns running or free memory "
                f"{mem_available_mb()} MB < {MIN_FREE_MB} MB"
            )
        if not waited and on_wait:
            on_wait()
        waited = True
        time.sleep(2)


# ---------- project-level shared memory (AGENTS.md in the project root) ----------
MEMORY_FILE = "AGENTS.md"
MEMORY_MAX_BYTES = 24000
_MEM_MARK = "<!-- ai-group-chat entries -->"


def _clip(text: str, n: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def append_project_memory(root: str, thread_ts: str, lane: str, user: str, reply: str) -> None:
    """Every session of the project loads AGENTS.md, so this is how sessions share context."""
    path = os.path.join(root, MEMORY_FILE)
    head = (
        f"# Slack 消息串 {project_name(thread_ts)} 的共享记忆\n\n"
        "本文件由 AI Group Chat 自动维护。同一消息串的所有会话（主路、旁路）都会加载这里的内容；"
        "下面按时间记录这条消息串里每一轮的要点，新的在后。\n\n" + _MEM_MARK + "\n"
    )
    entry = (
        f"\n## {datetime.now(TZ).strftime('%Y-%m-%d %H:%M')} · {'主路' if lane == 'main' else '旁路'}\n"
        f"- 用户：{_clip(user, 600)}\n- 回复：{_clip(reply, 1200)}\n"
    )
    with open(path + ".lock", "a", encoding="utf-8") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
        except FileNotFoundError:
            old = ""
        body = old.split(_MEM_MARK, 1)[1] if _MEM_MARK in old else ""
        entries = [e for e in body.split("\n## ") if e.strip()]
        entries = [("\n## " + e.lstrip("\n")) if not e.startswith("\n## ") else e for e in entries]
        entries.append(entry)
        while entries and len((head + "".join(entries)).encode("utf-8")) > MEMORY_MAX_BYTES:
            entries.pop(0)
        tmp = path + f".tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(head + "".join(entries))
        os.replace(tmp, path)


def project_memory_has_entries(root: str) -> bool:
    try:
        with open(os.path.join(root, MEMORY_FILE), encoding="utf-8") as f:
            return "\n## " in f.read().split(_MEM_MARK, 1)[-1]
    except OSError:
        return False


# ---------- bot-local skip list for accounts OpenAI just rejected ----------
# The pool reconciles with the ticket server, which can flip a 401 account back to "ok"
# while its ticket is still rejected; the bot keeps its own short skip list.
REJECTED_PATH = os.path.join(STATE_DIR, "rejected-accounts.json")
REJECT_MINUTES = float(os.environ.get("CODEX_NEW_REJECT_MIN", "30"))


def mark_rejected(acct: str, reason: str = "") -> None:
    with _locked(REJECTED_PATH) as st:
        st[acct] = {"until": time.time() + REJECT_MINUTES * 60, "reason": reason[:200]}


def usable_accounts(names: list[str]) -> list[str]:
    try:
        with open(REJECTED_PATH, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    now = time.time()
    return [n for n in names if float((st.get(n) or {}).get("until") or 0) <= now]


# ---------- which rules version a session already received ----------
def slot_rules(thread_ts: str, session_key: str) -> tuple[str, str]:
    """(conversation_id, rules_stamp) recorded when the full rules were last sent to this slot."""
    try:
        with open(SLOTS_PATH, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return "", ""
    rec = (((st.get("projects") or {}).get(project_name(thread_ts)) or {}).get("slots") or {}).get(session_key) or {}
    return str(rec.get("rules_conv") or ""), str(rec.get("rules_stamp") or "")


def set_slot_rules(thread_ts: str, session_key: str, conversation_id: str, stamp: str) -> None:
    with _locked(SLOTS_PATH) as st:
        rec = (((st.get("projects") or {}).get(project_name(thread_ts)) or {}).get("slots") or {}).get(session_key)
        if isinstance(rec, dict):
            rec["rules_conv"] = conversation_id or ""
            rec["rules_stamp"] = stamp


# ---------- team rules: Codex loads them itself, prompts carry only per-turn lines ----------
AGC_ROOT = os.path.dirname(DIR)
CORE_RULES = os.path.join(AGC_ROOT, "rules", "CORE.md")
SKILLS_SRC = os.path.join(AGC_ROOT, ".agents", "skills")
_CORE_PREFIX = (
    "<!-- 由 chatgpt-codex-new 从 rules/CORE.md 自动生成，勿手改 -->\n"
    "你在各 Project 目录里运行；下文所有相对路径都相对 `{root}/`。"
    "文中列出的技能已装在 Codex 技能目录，命中触发词直接加载。\n\n"
)


def sync_codex_rules() -> bool:
    """Shared CODEX_HOME gets AGENTS.md (the constitution) and skill links; every account entry links to them."""
    ensure_layout()
    changed = False
    try:
        with open(CORE_RULES, encoding="utf-8") as f:
            core = f.read()
    except OSError:
        core = ""
    if core:
        text = _CORE_PREFIX.format(root=AGC_ROOT) + core
        dst = os.path.join(DATA_ROOT, "AGENTS.md")
        try:
            with open(dst, encoding="utf-8") as f:
                old = f.read()
        except OSError:
            old = None
        if old != text:
            tmp = f"{dst}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, dst)
            changed = True
    skills = os.path.join(DATA_ROOT, "skills")
    os.makedirs(skills, exist_ok=True)
    # Only skills listed in the constitution index; .agents/skills may still hold legacy dirs.
    wanted = set(re.findall(r"^\| ([a-z0-9-]+) \|", core, re.M))
    if os.path.isdir(SKILLS_SRC):
        for name in sorted(os.listdir(SKILLS_SRC)):
            src = os.path.join(SKILLS_SRC, name)
            link = os.path.join(skills, name)
            if name not in wanted or not os.path.isfile(os.path.join(src, "SKILL.md")):
                continue
            if os.path.islink(link) and os.readlink(link) == src:
                continue
            if os.path.lexists(link):
                os.remove(link)
            os.symlink(src, link)
            changed = True
    return changed


def slim_rules(rules: str, ts: str, *, new_session: bool) -> str:
    """Codex loads AGENTS.md itself, so no constitution here; see acp_common.slim_rules."""
    import sys
    bin_dir = os.path.join(AGC_ROOT, "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    import acp_common
    return acp_common.slim_rules(rules, ts, new_session=new_session)

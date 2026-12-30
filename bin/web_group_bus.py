#!/usr/bin/env python3
"""Web Group Chat ContextBus + Captain Debate/Collab Orchestrator + Verifier Retrospective.

Inherits Leishen's proven rules & modules:
- debate_mode (off by default, explicit triggers + QUESTION_CLAUSE_RE)
- backchannel 3-phase gate (awaiting_breakdown -> awaiting_supplements -> finalized)
- debate_session 9-step per-topic flow + dialectical-negation evidence gate + hearing + closing
- collab_session anti-monopoly & peer review
- bot_health + member_impairment + repairman child room + deputy captain succession + zero-zombie fallback
- report_honesty_check + signed verification + Verifier Retrospective -> eval-<bot>/SKILL.md
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import inspect
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

BIN_DIR = Path(__file__).resolve().parent
ROOT_DIR = BIN_DIR.parent
UI_DIR = ROOT_DIR / "ui"
for p in (str(BIN_DIR), str(UI_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bc_substantive as bcs  # noqa: E402
import bot_health  # noqa: E402
import captains as cap_mod  # noqa: E402
import debate as D  # noqa: E402
import debate_mode  # noqa: E402
import pools_helper as pools  # noqa: E402
import solo_helper  # noqa: E402

DEPTH_MAP: dict[str, int] = {"low": 8, "mid": 16, "high": 32, "extra_high": 64}
DEPTH_LABEL: dict[str, str] = {"low": "低 (8轮)", "mid": "中 (16轮)", "high": "高 (32轮)", "extra_high": "Extra High (64轮)"}
LISTEN_MODES: tuple[str, ...] = ("all_hear_all", "captain_only")
DEFAULT_LISTEN_MODE: str = "all_hear_all"
DEFAULT_HEAR_MAX_ROUNDS: int = 2
ROOM_MODES: tuple[str, ...] = ("debate", "collab", "casual", "fast_repair", "report")
SUBROOM_KINDS: tuple[str, ...] = ("sub", "repair", "retro", "report")
REPAIR_TOTAL_BUDGET_SEC: float = float(os.environ.get("AGUI_REPAIR_BUDGET_SEC", "300") or 300.0)
AUTO_RUN_REPAIR_BG: bool = ("unittest" not in sys.modules)
_REPAIR_TASKS: dict[str, asyncio.Task[Any]] = {}


def cancel_repair_tasks() -> None:
    """Cancel tracked background repair subroom tasks cleanly on shutdown."""
    for rid, t in list(_REPAIR_TASKS.items()):
        if t and not t.done():
            t.cancel()
        _REPAIR_TASKS.pop(rid, None)

REBUT_RE = re.compile(
    r"(?:反驳|审核)\s*@([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*[:：]\s*[「『]([^」』]{3,200})[」』]\s*[;；]?\s*(.*)"
)
REBUT_LOOSE_RE = re.compile(
    r"(?:反驳|否定|反对|质疑|不赞同|审核)\s*@([A-Za-z0-9_.\-\u4e00-\u9fff]+)\s*[:：]\s*(.+)"
)
SUGGEST_RE = re.compile(
    r"(?:建议|补充建议|补充意见|补充)\s*@([A-Za-z0-9_.\-\u4e00-\u9fff]+)\s*[:：]\s*(.+)"
)
AFFIRM_RE = re.compile(
    r"(?:肯定|赞同|同意|认同|支持)\s*@([A-Za-z0-9_.\-\u4e00-\u9fff]+)\s*[:：]?\s*(.*)"
)
CLOSE_RE = re.compile(r"(接受|不接受|采纳|不采纳|同意修正|拒绝)\s*@([A-Za-z0-9_.\-\u4e00-\u9fff]+)")
ITEM_LINE_RE = re.compile(r"^\s*(?:[-*•\d.)、]+\s*)?(?:议题|子任务|任务|补充)\s*[:：]\s*(.+)$")
EVID_LINE_RE = re.compile(r"(?:证据\s*[:：]\s*\S+|[\w./-]+\.(?:py|js|jsx|ts|tsx|md|json|c|h|sh|sql):\d+|\brc=\d+|\bexit\b)")
RUBBER_STAMP_RE = re.compile(r"^(?:@[A-Za-z0-9_.\-\u4e00-\u9fff]+\s*)*(?:(?:没问题|没有问题|无异议|无意见|没意见|我没意见|赞同|我赞同|完全赞同|同意|支持|我支持|很好|好极了|收到|ok|agree|lgtm)[，,、。.！!\s]*)+$", re.I)

COLOR_PALETTE = [
    "#38bdf8", "#34d399", "#fbbf24", "#fb7185",
    "#a78bfa", "#f472b6", "#2dd4bf", "#fb923c",
]


def _color_for(project_id: str, slot_name: str, sender_bot: str = "") -> str:
    seed = f"{project_id}:{slot_name}" if project_id else (sender_bot or "default")
    idx = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16) % len(COLOR_PALETTE)
    return COLOR_PALETTE[idx]


def _db_path(root: Path) -> Path:
    p = root / "state" / "web_group_bus.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def _db(root: Path):
    con = sqlite3.connect(str(_db_path(root)), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS rooms (
                room_id TEXT PRIMARY KEY,
                parent_id TEXT NOT NULL DEFAULT '',
                project_id TEXT NOT NULL,
                slot_name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'root',
                title TEXT NOT NULL,
                captain TEXT NOT NULL DEFAULT 'antigravity',
                vice_captain TEXT NOT NULL DEFAULT 'cursor',
                members_json TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'debate',
                depth_level TEXT NOT NULL DEFAULT 'high',
                phase TEXT NOT NULL DEFAULT 'idle',
                topic_anchor TEXT NOT NULL DEFAULT '',
                inherit_upto_seq INTEGER NOT NULL DEFAULT 0,
                settings_json TEXT NOT NULL DEFAULT '{}',
                progress_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'idle',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                slot_name TEXT NOT NULL,
                sender_bot TEXT NOT NULL,
                account TEXT NOT NULL DEFAULT '',
                session_id TEXT NOT NULL DEFAULT '',
                color_hex TEXT NOT NULL,
                at_targets_json TEXT NOT NULL DEFAULT '[]',
                msg_kind TEXT NOT NULL DEFAULT 'chat',
                topic_idx INTEGER NOT NULL DEFAULT 0,
                speaker_bot TEXT NOT NULL DEFAULT '',
                round_no INTEGER NOT NULL DEFAULT 0,
                text TEXT NOT NULL,
                dual_json TEXT NOT NULL DEFAULT '{}',
                evidence_valid INTEGER NOT NULL DEFAULT 1,
                rubber_stamp INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_wgb_msg_room ON messages(room_id, seq)")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS member_cursors (
                room_id TEXT NOT NULL,
                bot TEXT NOT NULL,
                last_seen_seq INTEGER NOT NULL DEFAULT 0,
                fail_strikes INTEGER NOT NULL DEFAULT 0,
                refusal_strikes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok',
                last_error TEXT NOT NULL DEFAULT '',
                conversation_id TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (room_id, bot)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS wait_stalls (
                stall_id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                initiator TEXT NOT NULL,
                at_targets_json TEXT NOT NULL,
                acks_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                deadline_at REAL NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS retrospectives (
                room_id TEXT PRIMARY KEY,
                scorecard_json TEXT NOT NULL DEFAULT '{}',
                distilled_skills_json TEXT NOT NULL DEFAULT '{}',
                ledger_path TEXT NOT NULL DEFAULT '',
                host_captain TEXT NOT NULL DEFAULT '',
                retro_room_id TEXT NOT NULL DEFAULT '',
                report_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS thought_anchors (
                room_id TEXT NOT NULL,
                topic_idx INTEGER NOT NULL DEFAULT 0,
                root_seq INTEGER NOT NULL DEFAULT 0,
                bot TEXT NOT NULL,
                anchor_text TEXT NOT NULL,
                anchor_seq INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                PRIMARY KEY (room_id, topic_idx, root_seq, bot)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS interaction_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                topic_idx INTEGER NOT NULL DEFAULT 0,
                round_no INTEGER NOT NULL DEFAULT 0,
                msg_seq INTEGER NOT NULL DEFAULT 0,
                from_bot TEXT NOT NULL,
                to_bot TEXT NOT NULL,
                reply_to_seq INTEGER NOT NULL DEFAULT 0,
                root_seq INTEGER NOT NULL DEFAULT 0,
                category TEXT NOT NULL,
                stance TEXT NOT NULL DEFAULT '',
                quote_text TEXT NOT NULL DEFAULT '',
                detail_text TEXT NOT NULL DEFAULT '',
                evidence_valid INTEGER NOT NULL DEFAULT 1,
                resolution TEXT NOT NULL DEFAULT 'pending',
                resolved_by TEXT NOT NULL DEFAULT '',
                resolved_msg_seq INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                resolved_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_wgb_ie_room ON interaction_events(room_id, id)")
        cur_cols = {r["name"] for r in con.execute("PRAGMA table_info(member_cursors)").fetchall()}
        for col_name, col_def in (
            ("active_account", "TEXT NOT NULL DEFAULT ''"),
            ("probe_status", "TEXT NOT NULL DEFAULT 'pending'"),
            ("probe_detail", "TEXT NOT NULL DEFAULT ''"),
            ("probe_at", "REAL NOT NULL DEFAULT 0"),
            ("probe_latency_s", "REAL NOT NULL DEFAULT 0"),
        ):
            if col_name not in cur_cols:
                con.execute(f"ALTER TABLE member_cursors ADD COLUMN {col_name} {col_def}")
        msg_cols = {r["name"] for r in con.execute("PRAGMA table_info(messages)").fetchall()}
        for col_name, col_def in (
            ("reply_to_seq", "INTEGER NOT NULL DEFAULT 0"),
            ("root_seq", "INTEGER NOT NULL DEFAULT 0"),
            ("stance", "TEXT NOT NULL DEFAULT ''"),
            ("resolution_status", "TEXT NOT NULL DEFAULT ''"),
            ("resolved_by", "TEXT NOT NULL DEFAULT ''"),
            ("resolved_at", "REAL NOT NULL DEFAULT 0"),
        ):
            if col_name not in msg_cols:
                con.execute(f"ALTER TABLE messages ADD COLUMN {col_name} {col_def}")
        retro_cols = {r["name"] for r in con.execute("PRAGMA table_info(retrospectives)").fetchall()}
        for col_name, col_def in (
            ("host_captain", "TEXT NOT NULL DEFAULT ''"),
            ("retro_room_id", "TEXT NOT NULL DEFAULT ''"),
            ("report_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if col_name not in retro_cols:
                con.execute(f"ALTER TABLE retrospectives ADD COLUMN {col_name} {col_def}")
        con.commit()
        yield con
        con.commit()
    finally:
        con.close()


def _available_member_bots(root: Path) -> list[str]:
    """Read configured bot ids directly from bots.json without slow gateway HTTP quota probes."""
    bots_file = root / "bots.json"
    names: list[str] = []
    if bots_file.is_file():
        try:
            doc = json.loads(bots_file.read_text(encoding="utf-8", errors="replace"))
            items = doc if isinstance(doc, list) else (doc.get("bots") if isinstance(doc, dict) else [])
            seen: set[str] = set()
            for bot in items or []:
                if not isinstance(bot, dict):
                    continue
                bid = str(bot.get("name") or bot.get("backend") or "").strip()
                backend = str(bot.get("backend") or bid).strip()
                pool = solo_helper.AGENT_BOT_POOL_MAP.get(backend) or solo_helper.AGENT_BOT_POOL_MAP.get(bid)
                if pool and bid and bid not in seen:
                    seen.add(bid)
                    names.append(bid)
        except Exception:
            names = []
    return names or ["antigravity", "claude", "cursor", "chatgpt", "geminiweb", "workbuddy", "chatgptweb"]


def _canon_bot(root: Path, token: str) -> str:
    low = (token or "").strip().lower().lstrip("@")
    if not low:
        return ""
    aliases = {
        "agy": "antigravity",
        "codex": "chatgpt",
        "chatgpt-codex-new": "chatgpt",
        "codex-new": "chatgpt",
        "gpt": "chatgpt",
        "gemini": "geminiweb",
        "gemini-web": "geminiweb",
        "chatgpt-web": "chatgptweb",
        "wb": "workbuddy",
        "codebuddy": "workbuddy",
    }
    if low in aliases:
        return aliases[low]
    for b in _available_member_bots(root):
        if low == b.lower() or low in b.lower():
            return b
    return D.canon_bot(low) or ""


_SLACK_UID_RE = re.compile(r"<@(U[A-Z0-9]+)(?:\|([^>]+))?>")
_TEAM_COLLAB_RE = re.compile(
    r"(?:开启辩论|团队辩论|团队一起|团队分工|请你们团队|联合你的团队|联合团队|协同团队|发起调研)"
)


def is_team_collab_request(text: str) -> bool:
    return bool(_TEAM_COLLAB_RE.search(text or ""))


_RESUME_CMD_RE = re.compile(r"(?:继续这个议题|继续本议题|继续该议题|继续议题|继续团队|继续工作|继续刚才|续跑|恢复运行|接着跑|接着刚才|请继续|请你继续|go\s+on|resume)", re.I)


def resolve_resume_root_room(root: Path, room_id: str) -> str:
    """Return room_id (or parent root room if inside a child subroom) when an unfinished checkpoint exists."""
    cand_id = str(room_id or "").strip()
    seen: set[str] = set()
    while cand_id and cand_id not in seen:
        seen.add(cand_id)
        try:
            room = get_room_detail(root, cand_id)["room"]
        except KeyError:
            return ""
        prog = room.get("progress") or {}
        ckpt = prog.get("checkpoint") if isinstance(prog.get("checkpoint"), dict) else {}
        if ckpt and ckpt.get("task_text") and str(ckpt.get("phase") or "") not in ("", "idle", "done"):
            return cand_id
        cand_id = str(room.get("parent_id") or "").strip()
    return ""


def has_active_checkpoint(root: Path, room_id: str) -> bool:
    return bool(resolve_resume_root_room(root, room_id))


def is_resume_request(text: str) -> bool:
    return bool(_RESUME_CMD_RE.search(text or ""))


def _canon_bot_prefix(root: Path, raw: str, room_members: list[str]) -> str:
    """Match exact bot alias or known bot name followed immediately by CJK/non-ASCII-ident text (e.g. @geminiweb肯定)."""
    cb = _canon_bot(root, raw)
    if cb:
        return cb
    low = (raw or "").strip().lower().lstrip("@")
    if not low:
        return ""
    cands: list[str] = []
    for m in list(room_members or []) + list(_available_member_bots(root)):
        if m and m not in cands:
            cands.append(m)
    aliases = {
        "chatgpt-codex-new": "chatgpt",
        "codex-new": "chatgpt",
        "gemini-web": "geminiweb",
        "chatgpt-web": "chatgptweb",
        "codebuddy": "workbuddy",
        "antigravity": "antigravity",
        "geminiweb": "geminiweb",
        "googleweb": "googleweb",
        "workbuddy": "workbuddy",
        "chatgptweb": "chatgptweb",
        "deepseekweb": "deepseekweb",
        "chatgpt": "chatgpt",
        "claude": "claude",
        "cursor": "cursor",
        "gemini": "geminiweb",
        "codex": "chatgpt",
        "agy": "antigravity",
        "gpt": "chatgpt",
        "wb": "workbuddy",
    }
    ordered_keys = sorted(set(aliases.keys()) | {c.lower() for c in cands}, key=len, reverse=True)
    for k in ordered_keys:
        if low.startswith(k):
            rest = low[len(k):]
            if not rest or not (rest[0].isascii() and (rest[0].isalnum() or rest[0] in "_-.")):
                return aliases.get(k) or _canon_bot(root, k) or ""
    return ""


def _parse_at_targets(root: Path, text: str, room_members: list[str]) -> list[str]:
    t = text or ""
    if re.search(r"(?:^|(?<![A-Za-z0-9_.]))@(?:all|所有人|全体|全员)(?![A-Za-z0-9_])", t, re.I):
        return ["all"]
    found: list[str] = []
    for raw in re.findall(r"(?:^|(?<![A-Za-z0-9_.]))@([A-Za-z0-9_.\-\u4e00-\u9fff]+)", t):
        cb = _canon_bot_prefix(root, raw, room_members)
        if cb and cb not in found:
            found.append(cb)
    uid_rev: dict[str, str] | None = None
    for uid, alias in _SLACK_UID_RE.findall(t):
        cb = _canon_bot(root, alias) if alias else ""
        if not cb:
            if uid_rev is None:
                uid_rev = {str(v): str(k) for k, v in _load_bot_id_map(root).items() if v}
            raw_b = uid_rev.get(uid, "")
            cb = _canon_bot(root, raw_b) or raw_b
        if cb and cb not in found:
            found.append(cb)
    return found


def _room_dir(root: Path, project_id: str) -> Path:
    d = root / "workspace" / "group_projects" / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ensure_project_memory_file(root: Path, project_id: str, room_title: str) -> Path:
    d = _room_dir(root, project_id)
    mem = d / "GROUP_MEMORY.md"
    if not mem.is_file():
        mem.write_text(
            f"# 群聊 Project `{project_id}` 共享记忆\n\n"
            f"- 创始主题：{room_title}\n"
            "- 所有同 Project 主群与 `/ngc` 子群共享此目录、台账与上下文。\n",
            encoding="utf-8",
        )
    return mem


_ARTIFACT_PATH_RE = re.compile(
    r"(?:(?:file://)?(?:/[A-Za-z0-9_.+-]+)+/[A-Za-z0-9_.+-]+\.(?:jsonl|json|jsx|tsx|yaml|yml|html|py|js|ts|md|txt|csv|sh|pdf|png|mp4)|(?:workspace|bots|tools|skills|team|ui|bin|doctor)/[^\s`'\"),;<>]+\.(?:jsonl|json|jsx|tsx|yaml|yml|html|py|js|ts|md|txt|csv|sh|pdf|png|mp4)|[A-Za-z0-9_./-]+\.(?:jsonl|json|jsx|tsx|yaml|yml|html|py|js|ts|md|txt|csv|sh|pdf|png|mp4))(?![A-Za-z0-9_-])"
)
_NOISY_ARTIFACT_RE = re.compile(
    r"(?:^|/)(?:CAPTAIN_STATE\.json|THREAD_[A-Za-z0-9_]+_TEAM\.json|obs_webui-[^/]+\.txt|web_group_bus\.sqlite(?:-wal|-shm)?|SKILL\.md|catalog\.md)$",
    re.I,
)


def _extract_artifact_paths(text: str, limit: int = 12, *, root: Path | None = None) -> list[str]:
    raw_hits: list[str] = []
    for m in _ARTIFACT_PATH_RE.findall(text or ""):
        clean = m.strip("`'\",.;:()[]")
        if clean.startswith("file://"):
            clean = clean[7:]
        while clean.startswith("//"):
            clean = "/" + clean.lstrip("/")
        if clean.startswith("/") and not Path(clean).is_file():
            continue
        if len(clean) < 4 or clean.isdigit() or _NOISY_ARTIFACT_RE.search(clean):
            continue
        if clean.endswith(".js") and (f"{clean}on" in (text or "") or f"{clean}x" in (text or "")):
            continue
        if clean not in raw_hits:
            raw_hits.append(clean)
    filtered: list[str] = []
    for cand in raw_hits:
        if "/" not in cand and any(other != cand and other.endswith("/" + cand) for other in raw_hits):
            continue
        if root is not None and "/" in cand and not cand.startswith(("/", "workspace/", "bots/", "tools/", "skills/", "team/", "ui/", "bin/", "doctor/")):
            if not (root / cand).exists():
                continue
        filtered.append(cand)
        if len(filtered) >= limit:
            break
    return filtered


def _project_context_path(root: Path, project_id: str) -> Path:
    return _room_dir(root, project_id) / "PROJECT_CONTEXT.json"


def _load_project_context(root: Path, project_id: str) -> dict[str, Any]:
    p = _project_context_path(root, project_id)
    base: dict[str, Any] = {
        "project_id": project_id,
        "shared_dir": str(_room_dir(root, project_id)),
        "root_room_id": "",
        "root_title": "",
        "goal": "",
        "mode": "debate",
        "finalized_items": [],
        "subrooms": {},
        "topic_outcomes": {},
        "artifacts": [],
        "report_room_id": "",
        "updated_at": 0.0,
    }
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base.update(loaded)
        except (OSError, ValueError):
            pass
    base.setdefault("shared_dir", str(_room_dir(root, project_id)))
    return base


def _sync_project_context(
    root: Path,
    project_id: str,
    *,
    root_room_id: str = "",
    root_title: str = "",
    goal: str = "",
    mode: str = "",
    finalized_items: list[str] | None = None,
    subroom_entry: tuple[str, dict[str, Any]] | None = None,
    topic_outcome: tuple[int, dict[str, Any]] | None = None,
    artifacts: list[str] | None = None,
    report_room_id: str = "",
    final_solution_path: str = "",
) -> dict[str, Any]:
    """Maintain a compact structured Project shared-memory brief across all sessions in the same project_id."""
    ctx = _load_project_context(root, project_id)
    if root_room_id and not ctx.get("root_room_id"):
        ctx["root_room_id"] = root_room_id
    if root_title and not ctx.get("root_title"):
        ctx["root_title"] = root_title
    if goal:
        ctx["goal"] = goal.strip()[:500]
    if mode:
        ctx["mode"] = mode
    if finalized_items is not None:
        ctx["finalized_items"] = [str(x).strip()[:220] for x in finalized_items if str(x).strip()]
    if subroom_entry:
        sub_id, sub_meta = subroom_entry
        subs = dict(ctx.get("subrooms") or {})
        subs[str(sub_id)] = dict(sub_meta)
        ctx["subrooms"] = subs
    if topic_outcome:
        tidx, tdata = topic_outcome
        outs = dict(ctx.get("topic_outcomes") or {})
        outs[str(tidx)] = dict(tdata)
        ctx["topic_outcomes"] = outs
    if artifacts:
        cur_arts = [
            a for a in (ctx.get("artifacts") or [])
            if str(a or "").strip() and not _NOISY_ARTIFACT_RE.search(str(a or ""))
            and not (str(a).endswith(".js") and f"{a}on" in "\n".join(str(x) for x in artifacts))
        ]
        for a in artifacts:
            sa = str(a or "").strip()
            if sa and sa not in cur_arts:
                cur_arts.append(sa)
        ctx["artifacts"] = cur_arts[:24]
    if report_room_id:
        ctx["report_room_id"] = report_room_id
    if final_solution_path:
        ctx["final_solution_path"] = final_solution_path
        cur_arts = list(ctx.get("artifacts") or [])
        if final_solution_path in cur_arts:
            cur_arts.remove(final_solution_path)
        ctx["artifacts"] = [final_solution_path] + cur_arts[:23]
    ctx["updated_at"] = time.time()
    p = _project_context_path(root, project_id)
    tmp = p.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(ctx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass
    return ctx


def _format_compact_project_context(root: Path, room: dict[str, Any]) -> str:
    """Format a compact (<~1400 chars) shared-project anchor block so child sessions start aligned without token bloat."""
    proj_id = str(room.get("project_id") or "")
    if not proj_id:
        return ""
    ctx = _load_project_context(root, proj_id)
    shared_dir = ctx.get("shared_dir") or str(_room_dir(root, proj_id))
    lines = [
        f"【📦 Project `{proj_id}` 跨 Session 共享记忆摘要（低 Token 零断层交接）】",
        f"- 共享项目目录（全员 7 模型共用）：`{shared_dir}`（详情可按需读 `PROJECT_CONTEXT.json` / `GROUP_MEMORY.md`，禁止全量重复拉取流水账）",
    ]
    if ctx.get("goal"):
        lines.append(f"- 主群核心目标：{str(ctx['goal'])[:260]}")
    fin = list(ctx.get("finalized_items") or [])
    if fin:
        anchor = str(room.get("topic_anchor") or "")
        fin_bits = [
            f"{i}.{' [当前子群]' if (anchor and (it[:18] in anchor or anchor[:18] in it)) else ''} {it[:120]}"
            for i, it in enumerate(fin[:8], 1)
        ]
        lines.append("- 定稿拆分清单：" + " | ".join(fin_bits))
    outcomes = ctx.get("topic_outcomes") or {}
    if outcomes:
        out_bits = []
        for k in sorted(outcomes, key=lambda x: int(x) if str(x).isdigit() else 999)[:6]:
            od = outcomes[k] if isinstance(outcomes[k], dict) else {}
            if room.get("topic_anchor") and od.get("subroom_id") == room.get("room_id"):
                continue
            v_txt = str(od.get("verdict") or "").strip()[:480]
            if v_txt:
                out_bits.append(f"  - 项{k}（子群 `{od.get('subroom_id', '-')}`）：{v_txt}")
        if out_bits:
            lines.append("- 已完成前置议题/子任务结论：\n" + "\n".join(out_bits))
    arts = list(ctx.get("artifacts") or [])
    if arts:
        lines.append("- 共享产出/引用路径：" + ", ".join(f"`{a}`" for a in arts[:10]))
    return "\n".join(lines)[:2600]


def _extract_dual_modal(raw: str, msg_kind: str = "chat", extra_visual: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    text = (raw or "").strip()
    summary = ""
    m_sum = re.search(r"<agent_summary>(.*?)</agent_summary>", text, flags=re.S | re.I)
    if m_sum:
        summary = " ".join(m_sum.group(1).split())[:320]
    visual: dict[str, Any] = dict(extra_visual or {})
    m_merm = re.search(r"```mermaid\s*(.*?)```", text, flags=re.S | re.I)
    if m_merm:
        visual = {"kind": "mermaid", "code": m_merm.group(1).strip()}
    if not summary:
        first_lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("```")]
        summary = " ".join(first_lines[:3])[:260]
    return text, {"human_visual": visual, "agent_summary": summary, "msg_kind": msg_kind}


def _normalize_room_settings(raw_settings: dict[str, Any] | None) -> dict[str, Any]:
    s = dict(raw_settings or {})
    lm = str(s.get("listen_mode") or DEFAULT_LISTEN_MODE).strip()
    if lm not in LISTEN_MODES:
        lm = DEFAULT_LISTEN_MODE
    try:
        hmr = int(s.get("hear_max_rounds") or DEFAULT_HEAR_MAX_ROUNDS)
    except (TypeError, ValueError):
        hmr = DEFAULT_HEAR_MAX_ROUNDS
    s["listen_mode"] = lm
    s["hear_max_rounds"] = max(1, min(8, hmr))
    s.setdefault("show_account", True)
    s.setdefault("show_session_id", True)
    s.setdefault("show_color", True)
    mm_raw = s.get("member_models")
    s["member_models"] = {
        str(k).strip(): str(v).strip()
        for k, v in (mm_raw.items() if isinstance(mm_raw, dict) else ())
        if str(k).strip() and str(v or "").strip()
    }
    mam_raw = s.get("member_account_models")
    s["member_account_models"] = {
        str(k).strip(): str(v).strip()
        for k, v in (mam_raw.items() if isinstance(mam_raw, dict) else ())
        if ":" in str(k) and str(v or "").strip()
    }
    return s


def _is_room_finished(room: dict[str, Any] | None, rooms_by_id: dict[str, dict[str, Any]] | None = None) -> bool:
    """Return True if room or any ancestor room has reached status/phase == 'done'."""
    cur = room
    seen: set[str] = set()
    while isinstance(cur, dict):
        rid = str(cur.get("room_id") or "").strip()
        if rid:
            if rid in seen:
                break
            seen.add(rid)
        st = str(cur.get("status") or "").strip().lower()
        ph = str(cur.get("phase") or "").strip().lower()
        if st == "done" or ph == "done":
            return True
        pid = str(cur.get("parent_id") or "").strip()
        if not pid or not rooms_by_id:
            break
        cur = rooms_by_id.get(pid)
    return False


def _is_room_or_ancestor_done_con(con: sqlite3.Connection, room_id: str) -> bool:
    cur_id = str(room_id or "").strip()
    seen: set[str] = set()
    while cur_id and cur_id not in seen:
        seen.add(cur_id)
        row = con.execute("SELECT room_id, parent_id, status, phase FROM rooms WHERE room_id = ?", (cur_id,)).fetchone()
        if not row:
            break
        st = str(row["status"] or "").strip().lower()
        ph = str(row["phase"] or "").strip().lower()
        if st == "done" or ph == "done":
            return True
        cur_id = str(row["parent_id"] or "").strip()
    return False


def _stop_room_health_timers_con(
    con: sqlite3.Connection,
    root_room_ids: list[str],
    *,
    include_descendants: bool = True,
    now_ts: float | None = None,
) -> list[str]:
    seeds = [str(r or "").strip() for r in root_room_ids if str(r or "").strip()]
    if not seeds:
        return []
    rows = con.execute("SELECT room_id, parent_id, settings_json FROM rooms").fetchall()
    by_id = {str(r["room_id"]): r for r in rows}
    children: dict[str, list[str]] = {}
    for r in rows:
        pid = str(r["parent_id"] or "").strip()
        if pid:
            children.setdefault(pid, []).append(str(r["room_id"]))
    targets: list[str] = []
    seen: set[str] = set()
    q = list(seeds)
    while q:
        cid = q.pop(0)
        if cid in seen or cid not in by_id:
            continue
        seen.add(cid)
        targets.append(cid)
        if include_descendants:
            q.extend(children.get(cid, ()))
    ts = now_ts if now_ts is not None else time.time()
    stopped: list[str] = []
    for tid in targets:
        r = by_id[tid]
        try:
            st = _normalize_room_settings(json.loads(r["settings_json"] or "{}"))
        except Exception:
            st = _normalize_room_settings({})
        try:
            iv = int(st.get("health_check_interval_sec") or 0)
        except (TypeError, ValueError):
            iv = 0
        if iv > 0:
            st["health_check_interval_sec"] = 0
            con.execute(
                "UPDATE rooms SET settings_json = ?, updated_at = ? WHERE room_id = ?",
                (json.dumps(st, ensure_ascii=False), ts, tid),
            )
            stopped.append(tid)
    return stopped


def stop_room_health_timers(
    root: Path,
    room_ids: list[str],
    *,
    include_descendants: bool = True,
) -> list[str]:
    """Clear health_check_interval_sec on finished rooms (and optionally descendants)."""
    with _db(root) as con:
        return _stop_room_health_timers_con(con, room_ids, include_descendants=include_descendants)


def _resolve_member_model(room: dict[str, Any] | None, bot: str, acct: str = "") -> str:
    st = (room or {}).get("settings") if isinstance(room, dict) else {}
    if not isinstance(st, dict):
        return ""
    mam = st.get("member_account_models") if isinstance(st.get("member_account_models"), dict) else {}
    mm = st.get("member_models") if isinstance(st.get("member_models"), dict) else {}
    if acct:
        m_acct = str(mam.get(f"{bot}:{acct}") or "").strip()
        if m_acct:
            return m_acct
    return str(mm.get(bot) or "").strip()


def _extract_former_captains(progress: dict[str, Any] | None, current_captain: str) -> list[str]:
    """Return ordered unique former captain bot names, excluding the active captain."""
    prog = progress if isinstance(progress, dict) else {}
    cap = str(current_captain or "").strip()
    former: list[str] = []
    for item in (prog.get("former_captains") or []):
        name = str(item or "").strip()
        if name and name != cap and name not in former:
            former.append(name)
    for h in (prog.get("captain_history") or []):
        if isinstance(h, dict):
            for key in ("from", "to"):
                name = str(h.get(key) or "").strip()
                if name and name != cap and name not in former:
                    former.append(name)
    return former


def _row_to_room(row: sqlite3.Row) -> dict[str, Any]:
    settings = _normalize_room_settings(json.loads(row["settings_json"] or "{}"))
    prog = json.loads(row["progress_json"] or "{}")
    cap = row["captain"]
    return {
        "room_id": row["room_id"],
        "parent_id": row["parent_id"],
        "project_id": row["project_id"],
        "slot_name": row["slot_name"],
        "kind": row["kind"],
        "title": row["title"],
        "captain": cap,
        "former_captains": _extract_former_captains(prog, cap),
        "vice_captain": row["vice_captain"],
        "members": json.loads(row["members_json"] or "[]"),
        "mode": row["mode"],
        "depth_level": row["depth_level"],
        "depth_limit": DEPTH_MAP.get(row["depth_level"], 32),
        "listen_mode": settings["listen_mode"],
        "hear_max_rounds": settings["hear_max_rounds"],
        "phase": row["phase"],
        "topic_anchor": row["topic_anchor"],
        "inherit_upto_seq": int(row["inherit_upto_seq"] or 0),
        "settings": settings,
        "progress": prog,
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_msg(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "seq": row["seq"],
        "room_id": row["room_id"],
        "project_id": row["project_id"],
        "slot_name": row["slot_name"],
        "sender_bot": row["sender_bot"],
        "account": row["account"],
        "session_id": row["session_id"],
        "color_hex": row["color_hex"],
        "at_targets": json.loads(row["at_targets_json"] or "[]"),
        "msg_kind": row["msg_kind"],
        "topic_idx": row["topic_idx"],
        "speaker_bot": row["speaker_bot"],
        "round_no": row["round_no"],
        "reply_to_seq": int(row["reply_to_seq"] or 0) if "reply_to_seq" in keys else 0,
        "root_seq": int(row["root_seq"] or 0) if "root_seq" in keys else 0,
        "stance": str(row["stance"] or "") if "stance" in keys else "",
        "resolution_status": str(row["resolution_status"] or "") if "resolution_status" in keys else "",
        "resolved_by": str(row["resolved_by"] or "") if "resolved_by" in keys else "",
        "resolved_at": float(row["resolved_at"] or 0) if "resolved_at" in keys else 0.0,
        "text": row["text"],
        "dual": json.loads(row["dual_json"] or "{}"),
        "evidence_valid": bool(row["evidence_valid"]),
        "rubber_stamp": bool(row["rubber_stamp"]),
        "created_at": row["created_at"],
    }


_NON_SPEECH_MSG_KINDS = (
    "system_inherit",
    "preflight_report",
    "health_alert",
    "repair_notice",
    "repair_step",
    "repair_brief",
    "repair_resolved",
    "captain_handover",
    "succession_notice",
)


def list_rooms(root: Path) -> list[dict[str, Any]]:
    placeholders = ",".join("?" for _ in _NON_SPEECH_MSG_KINDS)
    with _db(root) as con:
        rows = con.execute("SELECT * FROM rooms ORDER BY created_at ASC").fetchall()
        stat_rows = con.execute(
            f"""
            SELECT room_id,
                   COUNT(*) AS message_count,
                   SUM(CASE WHEN sender_bot != 'system' AND msg_kind NOT IN ({placeholders}) THEN 1 ELSE 0 END) AS speak_count,
                   MAX(seq) AS last_msg_seq,
                   MAX(CASE WHEN sender_bot != 'system' AND msg_kind NOT IN ({placeholders}) THEN seq ELSE NULL END) AS last_speak_seq
            FROM messages
            GROUP BY room_id
            """,
            (*_NON_SPEECH_MSG_KINDS, *_NON_SPEECH_MSG_KINDS),
        ).fetchall()
        seq_ids: set[int] = set()
        for sr in stat_rows:
            if sr["last_msg_seq"]:
                seq_ids.add(int(sr["last_msg_seq"]))
            if sr["last_speak_seq"]:
                seq_ids.add(int(sr["last_speak_seq"]))
        seq_meta: dict[int, tuple[float, str, str]] = {}
        if seq_ids:
            seq_list = sorted(seq_ids)
            for i in range(0, len(seq_list), 500):
                chunk = seq_list[i:i + 500]
                ph = ",".join("?" for _ in chunk)
                for mr in con.execute(
                    f"SELECT seq, created_at, sender_bot, msg_kind FROM messages WHERE seq IN ({ph})",
                    chunk,
                ).fetchall():
                    seq_meta[int(mr["seq"])] = (
                        float(mr["created_at"] or 0),
                        str(mr["sender_bot"] or ""),
                        str(mr["msg_kind"] or ""),
                    )
        msg_stats: dict[str, dict[str, Any]] = {}
        for sr in stat_rows:
            rid = str(sr["room_id"])
            lm_seq = int(sr["last_msg_seq"] or 0)
            ls_seq = int(sr["last_speak_seq"] or 0)
            lm_ts, lm_bot, lm_kind = seq_meta.get(lm_seq, (0.0, "", ""))
            ls_ts, ls_bot, ls_kind = seq_meta.get(ls_seq, (0.0, "", ""))
            msg_stats[rid] = {
                "message_count": int(sr["message_count"] or 0),
                "speak_count": int(sr["speak_count"] or 0),
                "last_msg_at": lm_ts,
                "last_msg_sender": lm_bot,
                "last_msg_kind": lm_kind,
                "last_speak_at": ls_ts,
                "last_speaker": ls_bot,
                "last_speak_kind": ls_kind,
            }
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _row_to_room(r)
        st = msg_stats.get(item["room_id"])
        if st:
            item.update(st)
        else:
            item.update({
                "message_count": 0,
                "speak_count": 0,
                "last_msg_at": 0.0,
                "last_msg_sender": "",
                "last_msg_kind": "",
                "last_speak_at": 0.0,
                "last_speaker": "",
                "last_speak_kind": "",
            })
        out.append(item)
    return out


def _collect_room_artifact_paths(
    root: Path,
    room: dict[str, Any],
    *,
    p_ctx: dict[str, Any] | None = None,
) -> list[str]:
    """Collect verifiable, non-internal artifact paths for a room/report."""
    pid = str(room.get("project_id") or "").strip()
    rid = str(room.get("room_id") or "").strip()
    kind = str(room.get("kind") or "").strip()
    target_parent = str(room.get("parent_id") or "") if kind == "report" and room.get("parent_id") else rid
    ctx = p_ctx if isinstance(p_ctx, dict) else _load_project_context(root, pid)

    proj_dir = _room_dir(root, pid)
    root_res = root.resolve()
    servable_roots = (
        (root / "workspace").resolve(),
        (root / "threads").resolve(),
        (root / "team").resolve(),
    )
    out: list[str] = []

    def _add(rel_or_abs: str) -> None:
        s = str(rel_or_abs or "").strip()
        if not s or "/obs_" in s or s.startswith("obs_") or s.endswith(".js"):
            return
        cand_p = Path(s)
        resolved: Path | None = None
        if cand_p.is_absolute():
            rp = cand_p.resolve()
            if rp.is_file():
                resolved = rp
        elif "/" not in s and "\\" not in s:
            rp_proj = (proj_dir / s).resolve()
            if rp_proj.is_file():
                resolved = rp_proj
            else:
                rp_root = (root / s).resolve()
                if rp_root.is_file():
                    resolved = rp_root
        else:
            rp_root = (root / cand_p).resolve()
            if rp_root.is_file():
                resolved = rp_root
        if resolved is None:
            return
        if not any(resolved.is_relative_to(sr) for sr in servable_roots):
            return
        if resolved.suffix.lower() in (".tmp", ".sqlite", ".sqlite3", ".db", ".token", ".key", ".pem", ".env"):
            return
        if resolved.name.startswith(".") or resolved.name.startswith("obs_"):
            return
        norm = str(resolved.relative_to(root_res)) if resolved.is_relative_to(root_res) else str(resolved)
        if norm not in out:
            out.append(norm)

    sol_cand = (root / "workspace" / "group_projects" / pid / f"FINAL_SOLUTION_{target_parent}.md")
    if sol_cand.is_file():
        _add(str(sol_cand.relative_to(root)) if sol_cand.is_relative_to(root) else str(sol_cand))
    if ctx.get("final_solution_path"):
        _add(str(ctx.get("final_solution_path") or ""))
    for ap in (ctx.get("artifacts") or []):
        _add(str(ap))
    if proj_dir.is_dir():
        for p_item in sorted(proj_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not p_item.is_file():
                continue
            if p_item.name.startswith(("obs_", "PROJECT_CONTEXT")) or p_item.suffix.lower() in (".tmp", ".sqlite", ".db"):
                continue
            _add(str(p_item.relative_to(root)) if p_item.is_relative_to(root) else str(p_item))
    mode_tag = str(room.get("mode") or "debate").upper()
    for ledger_cand in (
        root / "workspace" / f"WEB_{mode_tag}_{target_parent}.md",
        proj_dir / "GROUP_MEMORY.md",
    ):
        if ledger_cand.is_file():
            _add(str(ledger_cand.relative_to(root)) if ledger_cand.is_relative_to(root) else str(ledger_cand))
    return out[:24]


def _extract_sub_topic_idx(sub_row: Any, fallback_idx: int) -> int:
    for field in ("title", "topic_anchor"):
        try:
            raw = sub_row[field]
        except Exception:
            raw = ""
        val = str(raw or "")
        m = re.search(r"(?:议题|子任务)\s*(\d+)", val)
        if m:
            return int(m.group(1))
    return fallback_idx


def _build_room_evidence_chain(root: Path, room: dict[str, Any], p_ctx: dict[str, Any] | None = None) -> dict[str, Any] | None:
    kind = str(room.get("kind") or "")
    if kind not in ("root", "sub", "report", "retro"):
        return None
    rid = str(room.get("room_id") or "")
    target_parent = rid if kind == "root" else str(room.get("parent_id") or "")
    if not target_parent:
        return None
    ctx = p_ctx if isinstance(p_ctx, dict) else _load_project_context(root, str(room.get("project_id") or ""))
    ctx_outcomes = ctx.get("topic_outcomes") if isinstance(ctx.get("topic_outcomes"), dict) else {}
    with _db(root) as con:
        p_row = con.execute("SELECT room_id, project_id, title, kind FROM rooms WHERE room_id = ?", (target_parent,)).fetchone()
        if not p_row:
            return None
        sub_rows = con.execute(
            "SELECT room_id, slot_name, title, topic_anchor, status, phase, created_at FROM rooms WHERE parent_id = ? AND kind = 'sub' ORDER BY created_at ASC",
            (target_parent,),
        ).fetchall()
        rpt_row = con.execute(
            "SELECT room_id, status, phase FROM rooms WHERE parent_id = ? AND kind = 'report' ORDER BY created_at DESC LIMIT 1",
            (target_parent,),
        ).fetchone()
        report_rid = str(rpt_row["room_id"]) if rpt_row else str(ctx.get("report_room_id") or "")
        parent_digests = con.execute(
            "SELECT seq, topic_idx, text, dual_json FROM messages WHERE room_id = ? AND msg_kind = 'topic_digest' ORDER BY seq DESC",
            (target_parent,),
        ).fetchall()
        report_text = ""
        if report_rid:
            fr = con.execute(
                "SELECT text FROM messages WHERE room_id = ? AND msg_kind = 'final_report' ORDER BY seq DESC LIMIT 1",
                (report_rid,),
            ).fetchone()
            if fr:
                report_text = str(fr["text"] or "")
        sub_verdicts_map: dict[str, tuple[int, int, str]] = {}
        if sub_rows:
            sids = [str(sr["room_id"]) for sr in sub_rows]
            ph = ",".join("?" for _ in sids)
            for vr in con.execute(
                f"SELECT room_id, seq, text FROM messages WHERE room_id IN ({ph}) AND msg_kind = 'captain_verdict' ORDER BY seq ASC",
                tuple(sids),
            ).fetchall():
                sr_id = str(vr["room_id"])
                cnt_prev = sub_verdicts_map[sr_id][0] if sr_id in sub_verdicts_map else 0
                sub_verdicts_map[sr_id] = (cnt_prev + 1, int(vr["seq"]), str(vr["text"] or ""))

    sol_rel = str(ctx.get("final_solution_path") or f"workspace/group_projects/{p_row['project_id']}/FINAL_SOLUTION_{target_parent}.md")
    sol_abs = root / sol_rel
    sol_exists = sol_abs.is_file()
    sol_text = ""
    if sol_exists:
        try:
            sol_text = sol_abs.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            sol_text = ""

    items: list[dict[str, Any]] = []
    for idx_i, sr in enumerate(sub_rows, 1):
        sid = str(sr["room_id"])
        tidx = _extract_sub_topic_idx(sr, idx_i)
        v_cnt, v_seq, v_txt = sub_verdicts_map.get(sid, (0, 0, ""))
        v_clean = _summarize_topic_one_liner(v_txt, "", "") if v_txt else ""
        out_entry = ctx_outcomes.get(str(tidx)) if isinstance(ctx_outcomes.get(str(tidx)), dict) else None
        if not out_entry:
            for ok_v in ctx_outcomes.values():
                if isinstance(ok_v, dict) and str(ok_v.get("subroom_id") or "") == sid:
                    out_entry = ok_v
                    break
        out_verdict = str((out_entry or {}).get("verdict") or "")
        in_ctx = bool(out_entry and (str(out_entry.get("subroom_id") or "") == sid or out_verdict.strip()))
        ctx_placeholder = bool(out_verdict and _is_placeholder_verdict(out_verdict))
        digest_seq = 0
        for dg in parent_digests:
            if sid in str(dg["text"] or "") or sid in str(dg["dual_json"] or ""):
                digest_seq = int(dg["seq"])
                break
        if not digest_seq:
            for dg in parent_digests:
                if int(dg["topic_idx"] or 0) == tidx:
                    digest_seq = int(dg["seq"])
                    break
        clean_title = re.sub(r"^[🌿📋\s]*(?:议题|子任务)\s*\d+\s*[:：]\s*", "", str(sr["title"] or "")).strip()
        title_probe = re.sub(r"\*+", "", clean_title)[:12].strip()

        def _ref_match(blob: str) -> tuple[bool, bool]:
            if not blob:
                return False, False
            if sid in blob:
                return True, True
            sem = bool(
                re.search(rf"(?:议题|模块|课题)\s*{tidx}(?:\b|[:：\s])", blob)
                or (len(title_probe) >= 6 and title_probe in blob)
            )
            return False, sem

        exact_rpt, in_rpt = _ref_match(report_text)
        exact_sol, in_sol = _ref_match(sol_text)
        items.append({
            "subroom_id": sid,
            "slot_name": str(sr["slot_name"] or ""),
            "title": str(sr["title"] or ""),
            "topic_idx": tidx,
            "status": str(sr["status"] or ""),
            "phase": str(sr["phase"] or ""),
            "verdict_count": v_cnt,
            "last_verdict_seq": v_seq,
            "verdict_preview": (out_verdict if out_verdict and not ctx_placeholder else v_clean)[:140],
            "has_placeholder_verdict": ctx_placeholder,
            "in_context": in_ctx,
            "parent_digest_seq": digest_seq,
            "exact_report_ref": exact_rpt,
            "in_report_final": in_rpt,
            "exact_solution_ref": exact_sol,
            "in_final_solution": in_sol,
        })

    summary = {
        "total_subs": len(items),
        "verdict_done": sum(1 for x in items if x["verdict_count"] > 0),
        "in_context": sum(1 for x in items if x["in_context"]),
        "digest_to_parent": sum(1 for x in items if x["parent_digest_seq"] > 0),
        "in_report": sum(1 for x in items if x["in_report_final"]),
        "in_solution": sum(1 for x in items if x["in_final_solution"]),
        "exact_report_refs": sum(1 for x in items if x["exact_report_ref"]),
        "exact_solution_refs": sum(1 for x in items if x["exact_solution_ref"]),
    }
    cur_sub = next((x for x in items if x["subroom_id"] == rid), None) if kind == "sub" else None
    return {
        "target_parent_id": target_parent,
        "parent_title": str(p_row["title"] or ""),
        "report_room_id": report_rid,
        "final_solution_path": sol_rel if sol_exists else "",
        "final_solution_exists": sol_exists,
        "summary": summary,
        "items": items,
        "current_sub": cur_sub,
    }


def _build_topic_trace_markdown(
    target_parent: str,
    sub_room_rows: list[Any],
    all_scope_msgs: list[Any],
    topic_dossiers: list[dict[str, str]],
    *,
    topic_outcomes: dict[str, Any] | None = None,
) -> str:
    if not sub_room_rows:
        return ""
    parent_digests = [
        m for m in all_scope_msgs
        if str(m["room_id"] or "") == target_parent and str(m["msg_kind"] or "") == "topic_digest"
    ]
    dossier_map = {str(td.get("tidx") or ""): td for td in topic_dossiers}
    outcomes_map = topic_outcomes if isinstance(topic_outcomes, dict) else {}
    rows_md = [
        "## 议题结论溯源与证据链闭环表",
        "",
        "| 议题 | 子群 ID | 主群回传 | 结论归属 / 落地状态 | 核心定案摘要 |",
        "|---|---|---|---|---|",
    ]
    for idx_s, sr in enumerate(sub_room_rows, 1):
        sid = str(sr["room_id"])
        tidx = _extract_sub_topic_idx(sr, idx_s)
        dg_seq = 0
        for dg in reversed(parent_digests):
            if sid in str(dg["text"] or ""):
                dg_seq = int(dg["seq"])
                break
        if not dg_seq:
            for dg in reversed(parent_digests):
                if int(dg["topic_idx"] or 0) == tidx:
                    dg_seq = int(dg["seq"])
                    break
        td = dossier_map.get(str(tidx)) or {}
        out_rec = outcomes_map.get(str(tidx)) if isinstance(outcomes_map.get(str(tidx)), dict) else {}
        owner = str(td.get("owner") or out_rec.get("owner") or (sr["captain"] if "captain" in sr.keys() else "") or "captain").strip()
        impl_st = str(td.get("impl_status") or out_rec.get("impl_status") or "已定案（已交付汇报群）").strip()
        owner_col = f"`{owner}` · {impl_st}".replace("|", "/")
        one = _summarize_topic_one_liner(str(td.get("verdict") or ""), str(td.get("deliverable") or ""), str(sr["title"] or f"议题 {tidx}"))
        one_safe = one.replace("|", "/").replace("\n", " ")[:140]
        dg_lbl = f"`#{dg_seq}`" if dg_seq else "待回传"
        rows_md.append(f"| 议题 {tidx} | `{sid}` | {dg_lbl} | {owner_col} | {one_safe} |")
    return "\n".join(rows_md)


def get_room_detail(root: Path, room_id: str) -> dict[str, Any]:
    with _db(root) as con:
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown room: {room_id}")
        room = _row_to_room(row)
        msgs = [_row_to_msg(m) for m in con.execute("SELECT * FROM messages WHERE room_id = ? ORDER BY seq ASC", (room_id,)).fetchall()]
        cursors = [dict(c) for c in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()]
        stalls = []
        for s in con.execute("SELECT * FROM wait_stalls WHERE room_id = ? ORDER BY created_at DESC LIMIT 6", (room_id,)).fetchall():
            stalls.append({
                "stall_id": s["stall_id"],
                "initiator": s["initiator"],
                "at_targets": json.loads(s["at_targets_json"] or "[]"),
                "acks": json.loads(s["acks_json"] or "{}"),
                "created_at": s["created_at"],
                "deadline_at": s["deadline_at"],
                "completed": bool(s["completed"]),
            })
        retro_row = con.execute("SELECT * FROM retrospectives WHERE room_id = ?", (room_id,)).fetchone()
        retro = None
        if retro_row:
            d_skills = json.loads(retro_row["distilled_skills_json"] or "{}")
            skill_contents: dict[str, str] = {}
            for _bot_k, _rel_p in d_skills.items():
                try:
                    _sp = root / str(_rel_p)
                    if _sp.is_file():
                        skill_contents[_bot_k] = _sp.read_text(encoding="utf-8")[:2400]
                except OSError:
                    pass
            sc_obj = json.loads(retro_row["scorecard_json"] or "{}")
            retro_keys = retro_row.keys()
            rep_obj = json.loads(retro_row["report_json"] or "{}") if "report_json" in retro_keys else {}
            matrix_obj: list[dict[str, Any]] = []
            for _fb, _fdata in sc_obj.items():
                for _tb, _det in (_fdata.get("peer_interactions_detail") or {}).items():
                    matrix_obj.append({"from": _fb, "to": _tb, **_det})
            host_cap = (str(retro_row["host_captain"] or "") if "host_captain" in retro_keys else "") or str(rep_obj.get("host_captain") or room["captain"])
            ret_rid = (str(retro_row["retro_room_id"] or "") if "retro_room_id" in retro_keys else "") or str(rep_obj.get("retro_room_id") or "")
            if not ret_rid and room.get("kind") != "retro":
                child_ret = con.execute(
                    "SELECT room_id FROM rooms WHERE parent_id = ? AND kind = 'retro' ORDER BY created_at DESC LIMIT 1",
                    (room_id,),
                ).fetchone()
                if child_ret:
                    ret_rid = str(child_ret["room_id"])
            retro = {
                "scorecard": sc_obj,
                "distilled_skills": d_skills,
                "skill_contents": skill_contents,
                "interaction_matrix": matrix_obj,
                "topic_response_matrix": rep_obj.get("topic_response_matrix") or [],
                "reflection_summary": rep_obj.get("reflection_summary") or {},
                "host_captain": host_cap,
                "vice_captain": str(rep_obj.get("vice_captain") or room.get("vice_captain") or ""),
                "retro_room_id": ret_rid,
                "report_markdown": str(rep_obj.get("report_markdown") or ""),
                "ledger_path": retro_row["ledger_path"],
                "created_at": retro_row["created_at"],
            }
        iev_rows = [
            dict(ev)
            for ev in con.execute(
                "SELECT id, topic_idx, round_no, msg_seq, from_bot, to_bot, reply_to_seq, root_seq, category, stance, quote_text, detail_text, evidence_valid, resolution, resolved_by, resolved_at "
                "FROM interaction_events WHERE room_id = ? ORDER BY id ASC",
                (room_id,),
            ).fetchall()
        ]
        report_room_id = room_id if room.get("kind") == "report" else ""
        if not report_room_id:
            child_rpt = con.execute(
                "SELECT room_id FROM rooms WHERE parent_id = ? AND kind = 'report' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            ).fetchone()
            if child_rpt:
                report_room_id = str(child_rpt["room_id"])
    if any(str(c.get("status") or "") == "dead" for c in cursors):
        if _auto_revive_dead_cursors(root, room_id):
            with _db(root) as con:
                cursors = [dict(c) for c in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()]
    p_ctx = _load_project_context(root, room["project_id"])
    ev_chain = _build_room_evidence_chain(root, room, p_ctx=p_ctx)
    if not report_room_id:
        report_room_id = str((ev_chain or {}).get("report_room_id") or p_ctx.get("report_room_id") or "")
    artifact_paths = _collect_room_artifact_paths(root, room, p_ctx=p_ctx)
    return {
        "ok": True,
        "room": room,
        "messages": msgs,
        "cursors": cursors,
        "wait_stalls": stalls,
        "retrospective": retro,
        "interaction_events": iev_rows,
        "evidence_chain": ev_chain,
        "report_room_id": report_room_id,
        "project_context": p_ctx,
        "artifact_paths": artifact_paths,
    }


def delete_room(root: Path, room_id: str) -> dict[str, Any]:
    with _db(root) as con:
        subs: list[str] = []
        queue = [room_id]
        seen = {room_id}
        while queue:
            cur_id = queue.pop(0)
            children = [r["room_id"] for r in con.execute("SELECT room_id FROM rooms WHERE parent_id = ?", (cur_id,)).fetchall()]
            for ch in children:
                if ch not in seen:
                    seen.add(ch)
                    subs.append(ch)
                    queue.append(ch)
        for target in subs + [room_id]:
            con.execute("DELETE FROM messages WHERE room_id = ?", (target,))
            con.execute("DELETE FROM member_cursors WHERE room_id = ?", (target,))
            con.execute("DELETE FROM wait_stalls WHERE room_id = ?", (target,))
            con.execute("DELETE FROM retrospectives WHERE room_id = ?", (target,))
            con.execute("DELETE FROM thought_anchors WHERE room_id = ?", (target,))
            con.execute("DELETE FROM interaction_events WHERE room_id = ?", (target,))
            con.execute("DELETE FROM rooms WHERE room_id = ?", (target,))
    return {"ok": True, "deleted_room": room_id, "deleted_children": subs}


def _load_bot_id_map(root: Path) -> dict[str, str]:
    try:
        raw = json.loads((root / "state" / "bot_ids.json").read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
    except (OSError, ValueError):
        pass
    return {}


def _sync_room_to_core_ai_group_chat(
    root: Path,
    room: dict[str, Any],
    *,
    old_captain: str = "",
    source: str = "webui",
    reason: str = "",
    wake_linked_thread: bool = False,
) -> dict[str, Any]:
    """Synchronize Web Group Chat captain/roster/handover state to the underlying ai-group-chat engine."""
    room_id = room["room_id"]
    proj_id = room["project_id"]
    cap = room["captain"]
    vice = room.get("vice_captain") or ""
    members = list(room.get("members") or [])
    settings = room.get("settings") or {}
    linked_ts = str(settings.get("linked_thread_ts") or "").strip()
    now = time.time()
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    ids = _load_bot_id_map(root)
    cap_uid = ids.get(cap, "")
    synced: list[str] = []

    # 1. Per-project authoritative CAPTAIN_STATE.json
    try:
        proj_dir = _room_dir(root, proj_id)
        cstate_path = proj_dir / "CAPTAIN_STATE.json"
        existing = {}
        if cstate_path.is_file():
            try:
                existing = json.loads(cstate_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = {}
        hist = list(existing.get("history") or [])
        if old_captain and old_captain != cap:
            hist.append({"from": old_captain, "to": cap, "vice": vice, "source": source, "reason": reason, "at": now_str, "room_id": room_id})
        cstate = {
            "room_id": room_id,
            "project_id": proj_id,
            "slot_name": room.get("slot_name", ""),
            "title": room.get("title", ""),
            "captain": cap,
            "captain_uid": cap_uid,
            "vice_captain": vice,
            "members": members,
            "mode": room.get("mode", "debate"),
            "depth_level": room.get("depth_level", "high"),
            "phase": room.get("phase", "idle"),
            "linked_thread_ts": linked_ts,
            "updated_at": now_str,
            "history": hist[-20:],
        }
        tmp = cstate_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cstate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cstate_path)
        synced.append("project_captain_state")
    except OSError:
        pass

    # 2. Locked team & thread_roster files (keyed by room_id) so CLI/ACP tools obey locked roster
    try:
        ws = root / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        member_objs = [{"name": m, "user_id": ids.get(m, "")} for m in members if m != cap]
        team_doc = {
            "thread_ts": room_id,
            "project_id": proj_id,
            "do_not_use_default_roster": True,
            "source": f"web_group_bus:{source}",
            "captain": {"name": cap, "user_id": cap_uid},
            "vice_captain": vice,
            "members": member_objs,
            "team": member_objs,
            "updated_at": now_str,
        }
        tpath = ws / f"THREAD_{room_id}_TEAM.json"
        tpath.write_text(json.dumps(team_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        rdir = root / "state" / "thread_rosters"
        rdir.mkdir(parents=True, exist_ok=True)
        group_name = "leishen"
        gsuf = root / "bot-suffix.txt"
        if gsuf.is_file():
            group_name = gsuf.read_text(encoding="utf-8").strip().strip("-") or "leishen"
        roster_doc = {
            "thread_ts": room_id,
            "captain": cap,
            "vice_captain": vice,
            f"{group_name}_local_bots": members,
            "updated_at": now_str,
            "source": source,
        }
        (rdir / f"{room_id}.json").write_text(json.dumps(roster_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        synced.extend(["thread_team", "thread_rosters"])
    except OSError:
        pass

    # 3. Root-scoped state/captains.json + captain_heartbeat + progress handover marker
    try:
        cap_store = root / "state" / "captains.json"
        cap_store.parent.mkdir(parents=True, exist_ok=True)
        with open(str(cap_store) + ".lock", "a", encoding="utf-8") as lfh:
            fcntl.flock(lfh, fcntl.LOCK_EX)
            try:
                try:
                    cdata = json.loads(cap_store.read_text(encoding="utf-8")) if cap_store.is_file() else {}
                except (OSError, ValueError):
                    cdata = {}
                if not isinstance(cdata, dict):
                    cdata = {}
                cdata[room_id] = {
                    "user_id": cap_uid,
                    "name": cap,
                    "source": f"webui:{source}",
                    "msg_ts": now,
                    "at": now_str,
                    "project_id": proj_id,
                    "kind": "web_group",
                }
                tmp = cap_store.with_suffix(".tmp")
                tmp.write_text(json.dumps(cdata, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                os.replace(tmp, cap_store)
            finally:
                fcntl.flock(lfh, fcntl.LOCK_UN)
        synced.append("captains_json")

        hb_dir = root / "state" / "captain_heartbeat"
        hb_dir.mkdir(parents=True, exist_ok=True)
        hb_path = hb_dir / f"{room_id}.json"
        hb_tmp = hb_path.with_suffix(".tmp")
        hb_tmp.write_text(json.dumps({
            "thread_ts": room_id,
            "bot": cap,
            "user_id": cap_uid,
            "phase": room.get("phase", "idle"),
            "detail": f"{source}:{old_captain or '-'}->{cap}",
            "at": now_str,
            "epoch": now,
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(hb_tmp, hb_path)
        synced.append("heartbeat")

        if old_captain and old_captain != cap:
            pdir = root / "state" / "progress"
            pdir.mkdir(parents=True, exist_ok=True)
            esc = pdir / f"escalate_{room_id}.json"
            if esc.exists():
                esc.unlink()
            ho = pdir / f"handover_{room_id}.json"
            ho.write_text(json.dumps({"from": old_captain, "to": cap, "at": now, "reason": reason}, ensure_ascii=False), encoding="utf-8")
            synced.append("progress_handover")
    except OSError:
        pass

    # 4. Append handover audit to existing WEB_<MODE>_<room_id>.md ledger if present
    if old_captain and old_captain != cap:
        try:
            for mname in ("DEBATE", "COLLAB", "CASUAL"):
                lpath = root / "workspace" / f"WEB_{mname}_{room_id}.md"
                if lpath.is_file():
                    with lpath.open("a", encoding="utf-8") as fh:
                        fh.write(
                            f"\n## 👑 队长交接 {now_str}\n"
                            f"- from: {old_captain}\n- to: {cap}\n- vice_captain: {vice or '-'}\n"
                            f"- source: {source}\n- reason: {reason or '-'}\n"
                            f"- phase: {room.get('phase', 'idle')}\n"
                        )
                    synced.append(f"ledger:{lpath.name}")
        except OSError:
            pass

    # 5. If bound to a real Slack thread_ts, propagate full handover to Slack/captains.py
    if linked_ts and re.fullmatch(r"\d{9,14}(?:\.\d+)?", linked_ts):
        try:
            import subprocess
            script = root / "bin" / "captains.py"
            if not script.is_file():
                script = BIN_DIR / "captains.py"
            if script.is_file():
                env = os.environ.copy()
                env["OPENAB_HOME"] = str(root)
                cmd = [sys.executable, str(script), "handover", cap, linked_ts]
                if wake_linked_thread:
                    cmd.append("--wake")
                if reason:
                    cmd.extend(["--reason", reason[:160]])
                subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=15)
                synced.append(f"linked_thread:{linked_ts}")
        except Exception:
            pass

    return {"ok": True, "synced": synced, "captain": cap, "vice_captain": vice}


def parse_captain_command(root: Path, text: str) -> tuple[str, str, bool]:
    """Detect explicit `/captain <bot>` or natural-language captain appointment.

    Returns (new_captain, remaining_task_text, is_pure_switch).
    """
    raw = (text or "").strip()
    if not raw:
        return "", "", False

    # 1. Explicit slash command: /captain <bot> [optional follow-up] or /队长 <bot>
    m_cmd = re.match(r"^/(?:captain|set-captain|队长|换队长)\s+@?([A-Za-z0-9_.-]+)(?:\s+(.*))?$", raw, flags=re.S | re.I)
    if m_cmd:
        cand = _canon_bot(root, m_cmd.group(1))
        if cand and cand in _available_member_bots(root):
            rest = (m_cmd.group(2) or "").strip()
            return cand, rest, not bool(rest)

    # 2. Natural language via captains.detect() (with receiver_id hint from first leading @bot if present)
    word = ""
    try:
        lead_m = re.match(r"^\s*@([A-Za-z0-9_.-]+)", raw)
        lead_cand = _canon_bot(root, lead_m.group(1)) if lead_m else ""
        ids = _load_bot_id_map(root)
        rid = ids.get(lead_cand, "") if lead_cand else None
        word = cap_mod.detect(raw, receiver_id=rid)
    except Exception:
        word = ""
    if not word:
        for pat in (
            re.compile(r"(?:队长|组长)\s*(?:现在|改|换)?\s*(?:是|为|换成|改成|改为|由|[:：])\s*@?([A-Za-z][A-Za-z0-9_.-]*)"),
            re.compile(r"让\s*@?([A-Za-z][A-Za-z0-9_.-]*)\s*(?:来)?\s*(?:当|做|担任|任)\s*(?:本群的?|本线程的?|这个群的?|这次的?)?\s*(?:队长|组长)"),
            re.compile(r"@?([A-Za-z][A-Za-z0-9_.-]*)\s*(?:[,，:：]?\s*)?(?:你|现在|你现在)?\s*(?:是|来当|来做|当|做|担任|作为)\s*(?:本群的?|本线程的?)?\s*(?:队长|组长)"),
        ):
            mm = pat.search(raw)
            if mm:
                word = mm.group(1)
                break
    if not word:
        return "", "", False
    cand = _canon_bot(root, word)
    if not cand or cand not in _available_member_bots(root):
        return "", "", False

    # Check if the message is purely a captain switch instruction or includes a task
    stripped = re.sub(r"@[A-Za-z0-9_.-]+", " ", raw)
    stripped = re.sub(
        r"(?:现在|你现在|请|麻烦|把|将|让|本群|本线程|这个群|这次|的|队长|组长|换成|改成|改为|设为|换为|是|为|由|来当|来做|担任|作为|当|做|吧|了|[，,。！!：:;；\s])+",
        " ",
        stripped,
    ).strip()
    is_pure = len(stripped) < 4
    return cand, ("" if is_pure else raw), is_pure


def switch_captain(
    root: Path,
    room_id: str,
    new_captain: str,
    *,
    reason: str = "manual_webui",
    source: str = "webui",
    vice_captain: str = "",
    auto_add_member: bool = True,
    linked_thread_ts: str = "",
    sync_subrooms: bool = False,
    wake_linked_thread: bool = False,
) -> dict[str, Any]:
    """Seamlessly switch room captain, reconcile vice/roster/cursors, sync core ai-group-chat state, and post handover."""
    avail = _available_member_bots(root)
    new_cap = _canon_bot(root, new_captain) or (new_captain.strip() if new_captain.strip() in avail else "")
    if not new_cap or new_cap not in avail:
        raise ValueError(f"Unknown or unsupported captain bot: {new_captain}")

    now = time.time()
    with _db(root) as con:
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown room: {room_id}")
        room = _row_to_room(row)
        old_cap = room["captain"]
        old_vice = room.get("vice_captain") or ""
        members = list(room["members"])
        if new_cap not in members:
            if not auto_add_member:
                raise ValueError(f"{new_cap} is not in room members")
            members.append(new_cap)
            con.execute(
                "INSERT OR IGNORE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                (room_id, new_cap),
            )
        if old_cap and old_cap not in members:
            members.append(old_cap)

        status_by_bot = {
            cr["bot"]: str(cr["status"] or "ok")
            for cr in con.execute("SELECT bot, status FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()
        }

        def _alive_peer(cand: str) -> bool:
            return bool(cand) and cand in members and cand != new_cap and status_by_bot.get(cand, "ok") != "dead"

        new_vice = ""
        if vice_captain:
            vc_canon = _canon_bot(root, vice_captain) or vice_captain
            if vc_canon in avail and vc_canon != new_cap and status_by_bot.get(vc_canon, "ok") != "dead":
                new_vice = vc_canon
                if new_vice not in members:
                    members.append(new_vice)
                    con.execute(
                        "INSERT OR IGNORE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                        (room_id, new_vice),
                    )
        if not new_vice:
            if _alive_peer(old_vice):
                new_vice = old_vice
            elif _alive_peer(old_cap):
                new_vice = old_cap
            elif _alive_peer("cursor"):
                new_vice = "cursor"
            else:
                new_vice = next((m for m in members if _alive_peer(m)), "")

        # Reset stale failure/refusal strikes for the newly designated captain
        con.execute(
            "UPDATE member_cursors SET fail_strikes = 0, refusal_strikes = 0, status = 'ok', last_error = '' WHERE room_id = ? AND bot = ?",
            (room_id, new_cap),
        )

        settings = dict(room.get("settings") or {})
        if linked_thread_ts is not None and str(linked_thread_ts).strip():
            settings["linked_thread_ts"] = str(linked_thread_ts).strip()

        prog = dict(room.get("progress") or {})
        hist = list(prog.get("captain_history") or [])
        if old_cap != new_cap:
            hist.append({
                "from": old_cap,
                "to": new_cap,
                "vice_captain": new_vice,
                "source": source,
                "reason": reason,
                "at": now,
            })
        prog["captain_history"] = hist[-15:]
        former = _extract_former_captains(prog, new_cap)
        if old_cap and old_cap != new_cap and old_cap not in former:
            former.append(old_cap)
        prog["former_captains"] = former
        prog["last_handover"] = {"from": old_cap, "to": new_cap, "vice_captain": new_vice, "source": source, "reason": reason, "at": now}
        if old_cap != new_cap:
            prog["note"] = f"👑 队长已切换：{old_cap} → {new_cap}"

        con.execute(
            """
            UPDATE rooms
            SET captain = ?, vice_captain = ?, members_json = ?, settings_json = ?, progress_json = ?, updated_at = ?
            WHERE room_id = ?
            """,
            (new_cap, new_vice, json.dumps(members, ensure_ascii=False), json.dumps(settings, ensure_ascii=False), json.dumps(prog, ensure_ascii=False), now, room_id),
        )
        cursors_rows = [dict(c) for c in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()]
        msg_rows = con.execute(
            "SELECT seq, sender_bot, msg_kind, text FROM messages WHERE room_id = ? ORDER BY seq DESC LIMIT 30",
            (room_id,),
        ).fetchall()
        updated_room = _row_to_room(con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone())

    sync_res = _sync_room_to_core_ai_group_chat(
        root, updated_room, old_captain=old_cap, source=source, reason=reason, wake_linked_thread=wake_linked_thread,
    )

    msg = None
    if old_cap != new_cap:
        latest_human = next((m for m in msg_rows if m["msg_kind"] == "human"), None)
        latest_fin = next((m for m in msg_rows if m["msg_kind"] in ("finalized", "breakdown")), None)
        status_map_now = {c["bot"]: str(c["status"] or "ok") for c in cursors_rows}
        dead_members = [m for m in members if status_map_now.get(m, "ok") == "dead"]
        alive_targets = [m for m in members if m not in dead_members] or [new_cap]
        health_bits = [f"`{c['bot']}`:{c['status']}" for c in cursors_rows]
        agenda_line = ""
        if latest_fin:
            agenda_line = f"\n- **已锁定议程**：{latest_fin['text'][:220].replace(chr(10), ' ')}"
        elif latest_human:
            agenda_line = f"\n- **当前人类请求 (#{latest_human['seq']})**：{latest_human['text'][:200].replace(chr(10), ' ')}"

        is_succ = str(source).startswith("succession")
        kind_tag = "succession_notice" if is_succ else "captain_handover"
        head_txt = (
            f"👑 **队长顺位接棒 (`captain_succession`)**：原队长 `{old_cap}` 不可用 ({reason[:120]})，法定副队长 `{new_cap}` 已正式接任本群队长"
            if is_succ else
            f"👑 **队长手动切换交接 (`captain_handover`)**：`{old_cap}` → `{new_cap}`（来源：`{source}`，原因：`{reason}`）"
        )
        dead_notice_line = (
            f"\n- **🔴 已失联熔断 (`dead` 禁呼叫)**：`{', '.join(dead_members)}`（严禁 `@`、派活或等待）"
            if dead_members else ""
        )
        old_cap_rule = (
            f"⚠️ 原队长 `{old_cap}` 已标记 `dead` 不可用（全体严禁 `@` 呼叫、禁止分配任务、禁止等待其回复）。"
            if old_cap in dead_members else
            f"@{old_cap} 停止队长主持并保留普通成员身份。"
        )
        handover_body = (
            f"{head_txt}\n"
            f"- **新任队长**：`{new_cap}` · **法定副队长**：`{new_vice or '暂无(其余 peers 失联)'}`\n"
            f"- **锁定群成员（完整保留）**：`{', '.join(members)}`\n"
            f"- **成员健康状态**：{', '.join(health_bits) if health_bits else 'ok'}{dead_notice_line}\n"
            f"- **当前模式/阶段**：`{updated_room['mode']}` / `{updated_room['phase']}` (深度 {updated_room['depth_limit']})"
            f"{agenda_line}\n"
            f"- **交接铁律**：@{new_cap} 从本条消息起为本群唯一队长，立即承接全部上下文与未完成任务；{old_cap_rule}"
        )
        msg = append_message(
            root, room_id, "system", handover_body,
            at_targets=alive_targets, msg_kind=kind_tag,
            extra_visual={
                "kind": "handover",
                "from": old_cap,
                "to": new_cap,
                "vice_captain": new_vice,
                "reason": reason,
                "source": source,
                "members": members,
                "phase": updated_room["phase"],
            },
        )

    sub_switched: list[str] = []
    if sync_subrooms:
        with _db(root) as con:
            subs = [r["room_id"] for r in con.execute("SELECT room_id FROM rooms WHERE parent_id = ? AND kind != 'repair'", (room_id,)).fetchall()]
        for sr in subs:
            try:
                switch_captain(root, sr, new_cap, reason=f"inherit_parent:{reason}", source=source, auto_add_member=auto_add_member, sync_subrooms=True)
                sub_switched.append(sr)
            except Exception:
                pass

    return {
        "ok": True,
        "changed": old_cap != new_cap,
        "old_captain": old_cap,
        "new_captain": new_cap,
        "vice_captain": new_vice,
        "room": updated_room,
        "handover_message": msg,
        "core_sync": sync_res,
        "subrooms_switched": sub_switched,
    }


async def _promote_vice_captain_if_needed(root: Path, room: dict[str, Any], reason: str) -> str:
    """Promote highest-priority alive peer when active captain hard-fails, never keeping dead cap as vice."""
    cap = room["captain"]
    vice = room.get("vice_captain") or ""
    with _db(root) as con:
        status_map = {
            r["bot"]: str(r["status"] or "ok")
            for r in con.execute("SELECT bot, status FROM member_cursors WHERE room_id = ?", (room["room_id"],)).fetchall()
        }
    if vice and vice != cap and vice in room["members"] and status_map.get(vice, "ok") != "dead":
        target = vice
    else:
        target = next((m for m in room["members"] if m != cap and status_map.get(m, "ok") != "dead"), "")
    if not target:
        return cap
    res = switch_captain(root, room["room_id"], target, reason=reason, source="succession", vice_captain="")
    updated = res.get("room") or {}
    if updated:
        room.update(updated)
    return target


def append_message(
    root: Path,
    room_id: str,
    sender_bot: str,
    text: str,
    *,
    account: str = "",
    session_id: str = "",
    at_targets: list[str] | None = None,
    msg_kind: str = "chat",
    topic_idx: int = 0,
    speaker_bot: str = "",
    round_no: int = 0,
    reply_to_seq: int = 0,
    root_seq: int = 0,
    stance: str = "",
    resolution_status: str = "",
    evidence_valid: bool = True,
    rubber_stamp: bool = False,
    extra_visual: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with _db(root) as con:
        r = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not r:
            raise KeyError(f"Unknown room: {room_id}")
        proj = r["project_id"]
        slot = r["slot_name"]
        color = _color_for(proj, slot, sender_bot)
        clean_text, dual = _extract_dual_modal(text, msg_kind=msg_kind, extra_visual=extra_visual)
        members_list = json.loads(r["members_json"] or "[]")
        parsed_targets = [
            t for t in _parse_at_targets(root, clean_text, members_list)
            if not (sender_bot not in ("human", "system") and t == sender_bot)
        ]
        if at_targets is not None:
            targets = list(dict.fromkeys([t for t in at_targets if t] + [t for t in parsed_targets if t != "all" and t not in (at_targets or [])]))
        else:
            targets = parsed_targets
        now = time.time()
        cur = con.execute(
            """
            INSERT INTO messages
            (room_id, project_id, slot_name, sender_bot, account, session_id, color_hex, at_targets_json,
             msg_kind, topic_idx, speaker_bot, round_no, reply_to_seq, root_seq, stance, resolution_status,
             text, dual_json, evidence_valid, rubber_stamp, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id, proj, slot, sender_bot, account, session_id or f"{proj}:{slot}", color,
                json.dumps(targets, ensure_ascii=False), msg_kind, topic_idx, speaker_bot, round_no,
                int(reply_to_seq or 0), int(root_seq or 0), str(stance or ""), str(resolution_status or ""),
                clean_text, json.dumps(dual, ensure_ascii=False), 1 if evidence_valid else 0, 1 if rubber_stamp else 0, now,
            ),
        )
        seq = int(cur.lastrowid)
        con.execute("UPDATE rooms SET updated_at = ? WHERE room_id = ?", (now, room_id))
        row = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
    # Mirror concise turn summary into shared project GROUP_MEMORY.md
    if msg_kind not in ("private_understanding",):
        try:
            mem = _ensure_project_memory_file(root, proj, r["title"])
            with open(mem, "a", encoding="utf-8") as fh:
                fh.write(f"\n- [seq={seq} | {slot} | {sender_bot} -> {','.join(targets) or 'room'}] {dual.get('agent_summary', '')[:200]}\n")
        except OSError:
            pass
    return _row_to_msg(row)


def update_room_settings(
    root: Path,
    room_id: str,
    *,
    settings: dict[str, Any] | None = None,
    title: str | None = None,
    topic_anchor: str | None = None,
    members: list[str] | None = None,
    depth_level: str = "",
    mode: str = "",
    listen_mode: str = "",
    hear_max_rounds: int = 0,
    captain: str = "",
    vice_captain: str | None = None,
    linked_thread_ts: str | None = None,
) -> dict[str, Any]:
    avail = _available_member_bots(root)
    with _db(root) as con:
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown room: {room_id}")
        old_cap = str(row["captain"] or "")

    eff_cap_target = ""
    if captain:
        cand_cap = _canon_bot(root, captain) or (captain.strip() if captain.strip() in avail else "")
        if not cand_cap or cand_cap not in avail:
            raise ValueError(f"Unknown or unsupported captain bot: {captain}")
        eff_cap_target = cand_cap

    clean_members: list[str] | None = None
    if members is not None:
        clean_members = []
        for m in members:
            raw_m = str(m or "").strip()
            cb = _canon_bot(root, raw_m) or (raw_m if raw_m in avail else "")
            if cb and cb not in clean_members:
                clean_members.append(cb)
        if not clean_members:
            raise ValueError("at least 1 valid member is required")
        if eff_cap_target and eff_cap_target not in clean_members:
            clean_members.insert(0, eff_cap_target)
        elif not eff_cap_target and old_cap not in clean_members:
            eff_cap_target = clean_members[0]

    if eff_cap_target and eff_cap_target != old_cap:
        switch_captain(
            root,
            room_id,
            eff_cap_target,
            vice_captain=str(vice_captain or ""),
            reason="room_edit",
            source="webui",
            auto_add_member=True,
            wake_linked_thread=False,
        )

    with _db(root) as con:
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown room: {room_id}")
        cur_settings = _normalize_room_settings(json.loads(row["settings_json"] or "{}"))
        if isinstance(settings, dict):
            cur_settings.update({
                "show_account": bool(settings.get("show_account", cur_settings.get("show_account", True))),
                "show_session_id": bool(settings.get("show_session_id", cur_settings.get("show_session_id", True))),
                "show_color": bool(settings.get("show_color", cur_settings.get("show_color", True))),
            })
            if "linked_thread_ts" in settings:
                cur_settings["linked_thread_ts"] = str(settings.get("linked_thread_ts") or "").strip()
            if "listen_mode" in settings and str(settings["listen_mode"]) in LISTEN_MODES:
                cur_settings["listen_mode"] = str(settings["listen_mode"])
            if "hear_max_rounds" in settings:
                try:
                    hmr = int(settings["hear_max_rounds"] or DEFAULT_HEAR_MAX_ROUNDS)
                    cur_settings["hear_max_rounds"] = max(1, min(8, hmr))
                except (TypeError, ValueError):
                    pass
            if "health_check_interval_sec" in settings:
                try:
                    iv = int(settings.get("health_check_interval_sec") or 0)
                except (TypeError, ValueError):
                    iv = 0
                cur_settings["health_check_interval_sec"] = 0 if iv <= 0 else max(60, min(iv, 86400))
                if cur_settings["health_check_interval_sec"] > 0:
                    cur_settings["health_timer_updated_at"] = time.time()
            if "last_auto_probe_at" in settings:
                try:
                    cur_settings["last_auto_probe_at"] = float(settings.get("last_auto_probe_at") or 0)
                except (TypeError, ValueError):
                    pass
            if isinstance(settings.get("member_models"), dict):
                mm = dict(cur_settings.get("member_models") or {})
                for mk, mv in settings["member_models"].items():
                    k_s = str(mk or "").strip()
                    v_s = str(mv or "").strip()
                    if not k_s:
                        continue
                    if v_s:
                        mm[k_s] = v_s
                    else:
                        mm.pop(k_s, None)
                cur_settings["member_models"] = mm
            if isinstance(settings.get("member_account_models"), dict):
                mam = dict(cur_settings.get("member_account_models") or {})
                for ak, av in settings["member_account_models"].items():
                    k_s = str(ak or "").strip()
                    v_s = str(av or "").strip()
                    if ":" not in k_s:
                        continue
                    if v_s:
                        mam[k_s] = v_s
                    else:
                        mam.pop(k_s, None)
                cur_settings["member_account_models"] = mam
        if int(cur_settings.get("health_check_interval_sec") or 0) > 0 and _is_room_or_ancestor_done_con(con, room_id):
            cur_settings["health_check_interval_sec"] = 0
        if listen_mode and listen_mode in LISTEN_MODES:
            cur_settings["listen_mode"] = listen_mode
        if hear_max_rounds and int(hear_max_rounds) > 0:
            cur_settings["hear_max_rounds"] = max(1, min(8, int(hear_max_rounds)))
        if linked_thread_ts is not None:
            cur_settings["linked_thread_ts"] = str(linked_thread_ts).strip()

        new_title = str(row["title"] or "")
        if title is not None:
            t_clean = str(title).strip()[:80]
            if not t_clean:
                raise ValueError("title cannot be empty")
            new_title = t_clean

        new_anchor = str(row["topic_anchor"] or "")
        if topic_anchor is not None:
            new_anchor = str(topic_anchor).strip()[:300]

        cur_cap = str(row["captain"] or "")
        final_members = list(clean_members) if clean_members is not None else json.loads(row["members_json"] or "[]")
        if cur_cap and cur_cap not in final_members:
            final_members.insert(0, cur_cap)

        new_vice = str(row["vice_captain"] or "")
        if vice_captain is not None:
            vc_raw = str(vice_captain).strip()
            if not vc_raw:
                new_vice = _statutory_vice_for_room(root, final_members, cur_cap) if len(final_members) > 1 else ""
            else:
                vc_canon = _canon_bot(root, vc_raw) or vc_raw
                if vc_canon in final_members and vc_canon != cur_cap:
                    new_vice = vc_canon
                elif vc_canon == cur_cap or vc_canon not in final_members:
                    new_vice = _statutory_vice_for_room(root, final_members, cur_cap) if len(final_members) > 1 else ""
        elif clean_members is not None and (not new_vice or new_vice not in final_members or new_vice == cur_cap):
            new_vice = _statutory_vice_for_room(root, final_members, cur_cap) if len(final_members) > 1 else ""

        new_depth = depth_level if depth_level in DEPTH_MAP else row["depth_level"]
        new_mode = mode if mode in ROOM_MODES else row["mode"]
        prog = json.loads(row["progress_json"] or "{}")
        prog["depth_limit"] = DEPTH_MAP.get(new_depth, 32)
        now = time.time()

        con.execute(
            """
            UPDATE rooms
            SET title = ?, topic_anchor = ?, members_json = ?, vice_captain = ?,
                settings_json = ?, progress_json = ?, depth_level = ?, mode = ?, updated_at = ?
            WHERE room_id = ?
            """,
            (
                new_title,
                new_anchor,
                json.dumps(final_members, ensure_ascii=False),
                new_vice,
                json.dumps(cur_settings, ensure_ascii=False),
                json.dumps(prog, ensure_ascii=False),
                new_depth,
                new_mode,
                now,
                room_id,
            ),
        )
        if clean_members is not None:
            for b in final_members:
                con.execute(
                    "INSERT OR IGNORE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                    (room_id, b),
                )
            existing_bots = [str(r["bot"]) for r in con.execute("SELECT bot FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()]
            for eb in existing_bots:
                if eb not in final_members:
                    con.execute("DELETE FROM member_cursors WHERE room_id = ? AND bot = ?", (room_id, eb))
        updated = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
    room = _row_to_room(updated)

    if title is not None or topic_anchor is not None or clean_members is not None or mode:
        pid = str(room.get("project_id") or "")
        if pid:
            p_ctx = _load_project_context(root, pid)
            changed_ctx = False
            if room.get("kind") == "root" and title is not None:
                p_ctx["root_title"] = room["title"]
                changed_ctx = True
            elif room.get("kind") != "root":
                subs = dict(p_ctx.get("subrooms") or {})
                cur_sub = dict(subs.get(room_id) or {})
                cur_sub.update({
                    "title": room["title"],
                    "kind": room["kind"],
                    "slot_name": room["slot_name"],
                    "captain": room["captain"],
                    "status": room["status"],
                    "topic_anchor": room["topic_anchor"],
                })
                subs[room_id] = cur_sub
                p_ctx["subrooms"] = subs
                changed_ctx = True
            if changed_ctx:
                p_ctx["updated_at"] = time.time()
                cp = _project_context_path(root, pid)
                try:
                    tmp_cp = cp.with_suffix(".tmp")
                    tmp_cp.write_text(json.dumps(p_ctx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    tmp_cp.replace(cp)
                except OSError:
                    pass

    if (
        clean_members is not None
        or title is not None
        or vice_captain is not None
        or linked_thread_ts is not None
        or (isinstance(settings, dict) and "linked_thread_ts" in settings)
    ):
        _sync_room_to_core_ai_group_chat(root, room, source="edit_room")
    return room


def update_message(root: Path, room_id: str, seq: int, *, text: str) -> dict[str, Any]:
    clean_in = (text or "").strip()
    if not clean_in:
        raise ValueError("message text cannot be empty")
    with _db(root) as con:
        r = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not r:
            raise KeyError(f"Unknown room: {room_id}")
        m = con.execute("SELECT * FROM messages WHERE room_id = ? AND seq = ?", (room_id, int(seq))).fetchone()
        if not m:
            raise KeyError(f"Unknown message seq {seq} in room {room_id}")
        old_dual = json.loads(m["dual_json"] or "{}")
        old_hv = old_dual.get("human_visual") if isinstance(old_dual.get("human_visual"), dict) else None
        if old_hv and old_hv.get("kind") == "mermaid":
            old_hv = None
        clean_text, dual = _extract_dual_modal(clean_in, msg_kind=m["msg_kind"], extra_visual=old_hv)
        members_list = json.loads(r["members_json"] or "[]")
        if m["msg_kind"] in ("final_report", "system_inherit", "preflight_report"):
            targets = json.loads(m["at_targets_json"] or "[]")
        else:
            targets = _parse_at_targets(root, clean_text, members_list)
        con.execute(
            "UPDATE messages SET text = ?, dual_json = ?, at_targets_json = ? WHERE room_id = ? AND seq = ?",
            (clean_text, json.dumps(dual, ensure_ascii=False), json.dumps(targets, ensure_ascii=False), room_id, int(seq)),
        )
        con.execute("UPDATE rooms SET updated_at = ? WHERE room_id = ?", (time.time(), room_id))
        updated = con.execute("SELECT * FROM messages WHERE room_id = ? AND seq = ?", (room_id, int(seq))).fetchone()
    msg_out = _row_to_msg(updated)
    if m["msg_kind"] == "final_report":
        parent_rid = str(r["parent_id"] or "") if r["kind"] == "report" else room_id
        pid = str(r["project_id"] or "")
        if pid and parent_rid:
            sol_path = root / "workspace" / "group_projects" / pid / f"FINAL_SOLUTION_{parent_rid}.md"
            try:
                if sol_path.parent.is_dir():
                    sol_body = _extract_solution_document_body(clean_text)
                    tmp_sol = sol_path.with_suffix(".tmp")
                    tmp_sol.write_text(sol_body, encoding="utf-8")
                    tmp_sol.replace(sol_path)
            except OSError:
                pass
    return msg_out


def delete_message(root: Path, room_id: str, seq: int) -> dict[str, Any]:
    with _db(root) as con:
        r = con.execute("SELECT room_id FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not r:
            raise KeyError(f"Unknown room: {room_id}")
        m = con.execute("SELECT seq FROM messages WHERE room_id = ? AND seq = ?", (room_id, int(seq))).fetchone()
        if not m:
            raise KeyError(f"Unknown message seq {seq} in room {room_id}")
        con.execute("DELETE FROM interaction_events WHERE room_id = ? AND msg_seq = ?", (room_id, int(seq)))
        con.execute("DELETE FROM messages WHERE room_id = ? AND seq = ?", (room_id, int(seq)))
        con.execute("UPDATE rooms SET updated_at = ? WHERE room_id = ?", (time.time(), room_id))
    return {"ok": True, "room_id": room_id, "deleted_seq": int(seq)}


def _statutory_vice_for_room(root: Path, members: list[str], cap: str) -> str:
    for p in (root / "team" / "constitution" / "VICE_CAPTAIN", root / "rules" / "VICE_CAPTAIN"):
        try:
            for ln in p.read_text(encoding="utf-8").splitlines():
                s = ln.split("#", 1)[0].strip()
                if s:
                    vc = _canon_bot(root, s)
                    if vc and vc in members and vc != cap:
                        return vc
        except OSError:
            pass
    if "cursor" in members and cap != "cursor":
        return "cursor"
    return next((m for m in members if m != cap), cap)


def create_room(
    root: Path,
    *,
    title: str,
    members: list[str] | None = None,
    captain: str = "antigravity",
    vice_captain: str = "",
    mode: str = "debate",
    depth_level: str = "high",
    listen_mode: str = "",
    hear_max_rounds: int = 0,
    parent_room_id: str = "",
    kind: str = "",
    topic_anchor: str = "",
    linked_thread_ts: str = "",
    member_models: dict[str, str] | None = None,
    member_account_models: dict[str, str] | None = None,
) -> dict[str, Any]:
    avail = _available_member_bots(root)
    clean_members: list[str] = []
    for m in (members or ["antigravity", "claude", "cursor", "chatgpt", "geminiweb"]):
        cb = _canon_bot(root, m) or (m if m in avail else "")
        if cb and cb not in clean_members:
            clean_members.append(cb)
    cap = _canon_bot(root, captain) or (clean_members[0] if clean_members else "antigravity")
    if cap not in clean_members:
        clean_members.insert(0, cap)
    vc_cand = _canon_bot(root, vice_captain) if vice_captain else ""
    vice = vc_cand if (vc_cand and vc_cand in clean_members and vc_cand != cap) else _statutory_vice_for_room(root, clean_members, cap)

    now = time.time()
    is_sub = bool(parent_room_id) and kind != "root"
    parent_settings: dict[str, Any] = {}
    with _db(root) as con:
        inherit_seq = 0
        if is_sub:
            prow = con.execute("SELECT * FROM rooms WHERE room_id = ?", (parent_room_id,)).fetchone()
            if not prow:
                raise KeyError(f"Unknown parent_room_id: {parent_room_id}")
            proj_id = prow["project_id"]
            sub_cnt = con.execute("SELECT COUNT(*) FROM rooms WHERE project_id = ?", (proj_id,)).fetchone()[0]
            slot_name = (
                f"repair_{sub_cnt}" if kind == "repair" else
                (f"retro_{sub_cnt}" if kind == "retro" else (f"report_{sub_cnt}" if kind == "report" else f"s{sub_cnt}"))
            )
            room_id = f"{'rep' if kind == 'repair' else ('ret' if kind == 'retro' else ('rpt' if kind == 'report' else 'sub'))}_{uuid.uuid4().hex[:8]}"
            row_max = con.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room_id = ?", (parent_room_id,)).fetchone()
            inherit_seq = int(row_max[0] or 0)
            rm_kind = kind if kind in SUBROOM_KINDS else "sub"
            parent_settings = json.loads(prow["settings_json"] or "{}")
            if not linked_thread_ts and parent_settings.get("linked_thread_ts"):
                linked_thread_ts = str(parent_settings.get("linked_thread_ts") or "")
        else:
            proj_id = f"grp_{uuid.uuid4().hex[:6]}"
            slot_name = "s0"
            room_id = f"grp_{uuid.uuid4().hex[:8]}"
            rm_kind = "root"

        eff_listen = listen_mode if listen_mode in LISTEN_MODES else str(parent_settings.get("listen_mode") or DEFAULT_LISTEN_MODE)
        if eff_listen not in LISTEN_MODES:
            eff_listen = DEFAULT_LISTEN_MODE
        try:
            eff_hear = int(hear_max_rounds or parent_settings.get("hear_max_rounds") or DEFAULT_HEAR_MAX_ROUNDS)
        except (TypeError, ValueError):
            eff_hear = DEFAULT_HEAR_MAX_ROUNDS
        init_mm = dict(parent_settings.get("member_models") or {})
        if isinstance(member_models, dict):
            for mk, mv in member_models.items():
                if str(mk or "").strip() and str(mv or "").strip():
                    init_mm[str(mk).strip()] = str(mv).strip()
        init_mam = dict(parent_settings.get("member_account_models") or {})
        if isinstance(member_account_models, dict):
            for ak, av in member_account_models.items():
                if ":" in str(ak or "") and str(av or "").strip():
                    init_mam[str(ak).strip()] = str(av).strip()
        settings = _normalize_room_settings({
            "show_account": True,
            "show_session_id": True,
            "show_color": True,
            "listen_mode": eff_listen,
            "hear_max_rounds": eff_hear,
            "member_models": init_mm,
            "member_account_models": init_mam,
        })
        if linked_thread_ts:
            settings["linked_thread_ts"] = str(linked_thread_ts).strip()
        progress = {"phase": "idle", "topic": 0, "total_topics": 0, "round": 0, "depth_limit": DEPTH_MAP.get(depth_level, 32), "percent": 0, "started_at": now}
        con.execute(
            """
            INSERT INTO rooms
            (room_id, parent_id, project_id, slot_name, kind, title, captain, vice_captain,
             members_json, mode, depth_level, phase, topic_anchor, inherit_upto_seq, settings_json, progress_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'idle', ?, ?, ?, ?, 'idle', ?, ?)
            """,
            (
                room_id, parent_room_id if is_sub else "", proj_id, slot_name, rm_kind,
                (title or "AI 联合评审群").strip()[:80], cap, vice,
                json.dumps(clean_members, ensure_ascii=False),
                mode if mode in ROOM_MODES else "debate",
                depth_level if depth_level in DEPTH_MAP else "high",
                (topic_anchor or title or "").strip()[:300],
                inherit_seq,
                json.dumps(settings, ensure_ascii=False), json.dumps(progress, ensure_ascii=False), now, now,
            ),
        )
        for b in clean_members:
            con.execute(
                "INSERT OR REPLACE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                (room_id, b),
            )
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()

    room = _row_to_room(row)
    _ensure_project_memory_file(root, proj_id, title)
    _sync_project_context(
        root, proj_id,
        root_room_id=room_id if not is_sub else "",
        root_title=(title or "").strip()[:80] if not is_sub else "",
        mode=mode if mode in ROOM_MODES else "debate",
        subroom_entry=(room_id, {
            "title": (title or "").strip()[:80],
            "kind": rm_kind,
            "slot_name": slot_name,
            "captain": cap,
            "status": "idle",
        }) if is_sub else None,
        report_room_id=room_id if rm_kind == "report" else "",
    )
    _sync_room_to_core_ai_group_chat(root, room, source="create_room")
    if is_sub:
        if rm_kind == "retro":
            sub_banner = f"🎓 已建立复盘会议专用子群（槽位 `{slot_name}`），**会议负责人/主持人：👑 队长 `{cap}`**（副队长：`{vice or '无'}`），完整继承父群前 {inherit_seq} 条历史总线记录；参会成员：`{'、'.join(clean_members)}`。"
        elif rm_kind == "report":
            sub_banner = f"📋 已建立最终任务汇报专用子群（槽位 `{slot_name}` · 负责人：👑 队长 `{cap}`），自动汇聚主群及各子群核心结论、签字证据与产出文件，方便人类直接查阅。"
        elif rm_kind == "repair":
            sub_banner = f"🔧 已建立极速旁路修理子群（槽位 `{slot_name}` · 修理队长 `{cap}` · ≤5分钟单兵排查修复）。"
        else:
            sub_banner = f"↳ 同 Project `{proj_id}` 独立子群（槽位 `{slot_name}`），已挂载紧凑版 Project 共享记忆锚点（零废 Token 衔接父群前 {inherit_seq} 条上下文）；锁定成员：`{'、'.join(clean_members)}`。"
        append_message(
            root, room_id, cap if rm_kind in ("retro", "report") else "system",
            sub_banner,
            at_targets=clean_members, msg_kind="system_inherit",
            extra_visual={"kind": "inherit", "parent_id": parent_room_id, "inherit_seq": inherit_seq, "members": clean_members, "host_captain": cap if rm_kind in ("retro", "report") else ""},
        )
    return room


def parse_ngc_command(root: Path, current_room_id: str, raw_text: str) -> dict[str, Any] | None:
    """Detect `/ngc` command inside a room or lobby and distinguish sub-group vs --root."""
    s = (raw_text or "").strip()
    if not s.lower().startswith("/ngc"):
        return None
    rest = s[4:].strip()
    is_root = "--root" in rest or not current_room_id
    rest_clean = rest.replace("--root", "").strip()
    mentions: list[str] = []
    for tok in re.findall(r"@([A-Za-z0-9_.\-\u4e00-\u9fff]+)", rest_clean):
        cb = _canon_bot(root, tok)
        if cb and cb not in mentions:
            mentions.append(cb)
    title = re.sub(r"@[A-Za-z0-9_.\-\u4e00-\u9fff]+", "", rest_clean).strip() or ("新独立主群" if is_root else "专项子群")
    if current_room_id and not is_root:
        parent = get_room_detail(root, current_room_id)["room"]
        if not mentions:
            mentions = list(parent["members"])
        elif parent["captain"] not in mentions:
            mentions.insert(0, parent["captain"])
        return create_room(
            root, title=title, members=mentions, captain=parent["captain"],
            mode=parent["mode"], depth_level=parent["depth_level"], parent_room_id=current_room_id, kind="sub",
        )
    return create_room(root, title=title, members=mentions or None, kind="root")


def _update_progress(
    root: Path,
    room_id: str,
    *,
    phase: str,
    topic: int = 0,
    total_topics: int = 0,
    round_no: int = 0,
    note: str = "",
    percent: int = 0,
    checkpoint: dict[str, Any] | None = None,
) -> None:
    with _db(root) as con:
        r = con.execute("SELECT depth_level, progress_json FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not r:
            return
        prog = json.loads(r["progress_json"] or "{}")
        prog.update({
            "phase": phase,
            "topic": topic,
            "total_topics": total_topics,
            "round": round_no,
            "depth_limit": DEPTH_MAP.get(r["depth_level"], 32),
            "note": note,
            "percent": max(0, min(100, int(percent))),
            "updated_at": time.time(),
        })
        if checkpoint is not None:
            prog["checkpoint"] = checkpoint
        now_upd = time.time()
        con.execute("UPDATE rooms SET phase = ?, progress_json = ?, updated_at = ? WHERE room_id = ?", (phase, json.dumps(prog, ensure_ascii=False), now_upd, room_id))
        if str(phase or "").strip().lower() == "done":
            _stop_room_health_timers_con(con, [room_id], include_descendants=True, now_ts=now_upd)


def _sync_live_room(root: Path, room_id: str, room_ref: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    """Re-read live captain, vice_captain, and members from SQLite so mid-run captain switches take effect immediately."""
    with _db(root) as con:
        row = con.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
    if row:
        live = _row_to_room(row)
        room_ref.update(live)
    cap = room_ref["captain"]
    members = list(room_ref.get("members") or [])
    peers = [b for b in members if b != cap]
    return cap, members, peers


def _load_eval_skill(root: Path, bot: str) -> str:
    p = root / "team" / "skills" / f"eval-{bot}" / "SKILL.md"
    if p.is_file():
        return p.read_text(encoding="utf-8", errors="replace")[:1500]
    return ""


def _save_thought_anchor(
    root: Path,
    room_id: str,
    *,
    topic_idx: int = 0,
    root_seq: int = 0,
    bot: str,
    anchor_text: str,
    anchor_seq: int = 0,
) -> None:
    if not bot or not (anchor_text or "").strip():
        return
    with _db(root) as con:
        con.execute(
            """
            INSERT OR IGNORE INTO thought_anchors (room_id, topic_idx, root_seq, bot, anchor_text, anchor_seq, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (room_id, int(topic_idx or 0), int(root_seq or 0), bot, anchor_text.strip()[:2500], int(anchor_seq or 0), time.time()),
        )


def _load_thought_anchor(root: Path, room_id: str, *, topic_idx: int = 0, root_seq: int = 0, bot: str) -> str:
    with _db(root) as con:
        if topic_idx > 0:
            row = con.execute(
                "SELECT anchor_text FROM thought_anchors WHERE room_id = ? AND topic_idx = ? AND bot = ? ORDER BY root_seq ASC LIMIT 1",
                (room_id, int(topic_idx), bot),
            ).fetchone()
            if row and row["anchor_text"]:
                return str(row["anchor_text"])
        if root_seq > 0:
            row = con.execute(
                "SELECT anchor_text FROM thought_anchors WHERE room_id = ? AND root_seq = ? AND bot = ? LIMIT 1",
                (room_id, int(root_seq), bot),
            ).fetchone()
            if row and row["anchor_text"]:
                return str(row["anchor_text"])
    return ""


def _build_delta_prompt(
    root: Path,
    room: dict[str, Any],
    bot: str,
    task_prompt: str,
    *,
    pin_topic_idx: int = 0,
    pin_root_seq: int = 0,
    pin_focus_seqs: list[int] | None = None,
) -> str:
    """Feed unseen GroupContextBus messages + pinned initiator & self thought anchors so peer replies never overwrite original thinking."""
    chunks: list[str] = []
    health_lines: list[str] = []
    dead_bots: list[str] = []
    root_anchor_txt = ""
    focus_lines: list[str] = []
    settings = _normalize_room_settings(room.get("settings") or {})
    listen_mode = settings["listen_mode"]
    all_hear = (listen_mode == "all_hear_all")

    is_report_room = str(room.get("kind") or "") == "report"
    with _db(root) as con:
        cur = con.execute("SELECT last_seen_seq FROM member_cursors WHERE room_id = ? AND bot = ?", (room["room_id"], bot)).fetchone()
        last_seen = int(cur["last_seen_seq"] or 0) if cur else 0
        if last_seen == 0 and room.get("parent_id"):
            compact_ctx = _format_compact_project_context(root, room)
            if compact_ctx:
                chunks.append(compact_ctx)
            if room.get("inherit_upto_seq", 0) > 0 and not is_report_room:
                p_rows = con.execute(
                    "SELECT seq, sender_bot, at_targets_json, msg_kind, text, dual_json FROM messages "
                    "WHERE room_id = ? AND seq <= ? AND msg_kind IN ('human', 'finalized', 'breakdown', 'topic_digest', 'captain_verdict', 'final_report', 'captain_handover') "
                    "ORDER BY seq DESC LIMIT 8",
                    (room["parent_id"], room["inherit_upto_seq"]),
                ).fetchall()
                if p_rows:
                    chunks.append("【继承父群核心锚点（完整衔接上下文）】")
                    for pr in reversed(p_rows):
                        dual = json.loads(pr["dual_json"] or "{}")
                        cap_s = 450 if pr["msg_kind"] in ("human", "finalized", "topic_digest", "captain_verdict") else 260
                        s = (pr["text"] if pr["msg_kind"] in ("topic_digest", "captain_verdict", "finalized") else (dual.get("agent_summary") or pr["text"]))[:cap_s]
                        chunks.append(f"- (父seq={pr['seq']} · {pr['msg_kind']}) {pr['sender_bot']} -> {pr['at_targets_json']}: {s}")
                sib_rows = con.execute(
                    "SELECT m.room_id, r.slot_name, m.seq, m.sender_bot, m.text FROM messages m "
                    "JOIN rooms r ON r.room_id = m.room_id "
                    "WHERE r.parent_id = ? AND r.kind = 'sub' AND r.room_id != ? AND m.msg_kind = 'captain_verdict' "
                    "ORDER BY m.seq DESC LIMIT 4",
                    (room["parent_id"], room["room_id"]),
                ).fetchall()
                if sib_rows:
                    chunks.append("【前序已完成子群队长终局裁决（直接继承，免重跑）】")
                    for sr in reversed(sib_rows):
                        chunks.append(f"- ({sr['slot_name']} · {sr['room_id']} · #{sr['seq']} {sr['sender_bot']}): {str(sr['text'] or '')[:480]}")

        if pin_root_seq > 0:
            rr = con.execute(
                "SELECT seq, sender_bot, msg_kind, text FROM messages WHERE room_id = ? AND seq = ?",
                (room["room_id"], int(pin_root_seq)),
            ).fetchone()
            if rr:
                root_anchor_txt = f"[seq=#{rr['seq']} | {rr['sender_bot']} ({rr['msg_kind']})]:\n{str(rr['text'] or '')[:2200]}"
        elif room.get("topic_anchor"):
            root_anchor_txt = str(room["topic_anchor"])[:1200]

        focus_set = {int(x) for x in (pin_focus_seqs or []) if int(x or 0) > 0}
        if focus_set and not is_report_room:
            ph = ",".join("?" for _ in focus_set)
            f_rows = con.execute(
                f"SELECT seq, sender_bot, at_targets_json, msg_kind, reply_to_seq, text FROM messages WHERE room_id = ? AND seq IN ({ph}) ORDER BY seq ASC",
                (room["room_id"], *sorted(focus_set)),
            ).fetchall()
            for fr in f_rows:
                rep_tag = f" (回复#{fr['reply_to_seq']})" if fr["reply_to_seq"] else ""
                focus_lines.append(
                    f"- [seq=#{fr['seq']} | {fr['sender_bot']} -> {fr['at_targets_json']} ({fr['msg_kind']}){rep_tag}]:\n  {str(fr['text'] or '')[:2200]}"
                )

        all_unread = con.execute(
            "SELECT seq, sender_bot, at_targets_json, msg_kind, reply_to_seq, text, dual_json FROM messages WHERE room_id = ? AND seq > ? AND msg_kind != 'private_understanding' ORDER BY seq ASC",
            (room["room_id"], last_seen),
        ).fetchall()
        max_seq = last_seen
        if all_unread:
            max_seq = max(max_seq, int(all_unread[-1]["seq"]))
            cap_unread = 80 if all_hear else 50
            if len(all_unread) > cap_unread:
                head_rows = all_unread[:6]
                tail_rows = all_unread[-(cap_unread - 14):]
                tail_seqs = {int(r["seq"]) for r in tail_rows} | {int(r["seq"]) for r in head_rows}
                mid_important = [
                    r for r in all_unread[6:-(cap_unread - 14)]
                    if r["msg_kind"] in ("human", "speaker_post", "finalized", "captain_handover", "succession_notice", "captain_verdict")
                ][-8:]
                rows = list(head_rows) + [r for r in mid_important if int(r["seq"]) not in tail_seqs] + list(tail_rows)
            else:
                rows = all_unread
            chunks.append("【本群增量消息总线（按 seq 严格时序）】")
            full_kinds = (
                "human", "breakdown", "supplement", "inclusion", "finalized",
                "speaker_post", "peer_rebuttal", "peer_hearing", "speaker_closing",
                "collab_assign", "collab_result", "collab_audit", "collab_closing",
                "captain_verdict", "captain_handover", "succession_notice", "chat",
            ) if all_hear else ("human", "speaker_post", "finalized", "captain_handover", "succession_notice")
            char_cap = 1600 if all_hear else 1000
            for r in rows:
                dual = json.loads(r["dual_json"] or "{}")
                body_bit = r["text"][:char_cap] if (r["msg_kind"] in full_kinds or int(r["seq"]) in focus_set) else (dual.get("agent_summary") or r["text"][:280])
                rep_tag = f" (回复#{r['reply_to_seq']})" if r["reply_to_seq"] else ""
                chunks.append(f"- [seq={r['seq']} | {r['sender_bot']} -> {r['at_targets_json']} ({r['msg_kind']}){rep_tag}]: {body_bit}")
        if max_seq > last_seen:
            con.execute("UPDATE member_cursors SET last_seen_seq = ? WHERE room_id = ? AND bot = ?", (max_seq, room["room_id"], bot))

        c_rows = con.execute(
            "SELECT bot, status, fail_strikes, last_error FROM member_cursors WHERE room_id = ?",
            (room["room_id"],),
        ).fetchall()
        for cr in c_rows:
            st_c = str(cr["status"] or "ok")
            if cr["bot"] != bot and st_c not in ("ok", "active"):
                health_lines.append(f"- `{cr['bot']}`: {st_c} (失败{cr['fail_strikes']}次: {str(cr['last_error'] or '')[:100]})")
            if cr["bot"] != bot and st_c == "dead":
                dead_bots.append(str(cr["bot"]))

    self_anchor = _load_thought_anchor(root, room["room_id"], topic_idx=pin_topic_idx, root_seq=pin_root_seq, bot=bot)
    alive_members = [m for m in room["members"] if m not in dead_bots]
    skill_txt = _load_eval_skill(root, bot)
    cap = room["captain"]
    vice = room.get("vice_captain") or "-"
    is_cap = (bot == cap)
    is_report_room = str(room.get("kind") or "") == "report"
    is_implement_task = "【⚙️ 正式落地执行指令" in task_prompt
    is_report_synthesis = is_report_room and not is_implement_task and (
        "专用任务汇报群" in task_prompt
        or "最终方案与结论性报告" in task_prompt
        or "修订并输出更新后的完整任务汇报" in task_prompt
    )
    if is_implement_task:
        role_rule = (
            f"【工程落地实施指令：你当前代表团队首席执行席 (`{bot}` / 队长 `{cap}`) 直接落盘改代码与跑验证】"
            "你具备完整的工作区本地文件读写、补丁编辑与命令/测试执行权限（DSH 或本地工具桥已启用）。"
            "严禁推诿“没有权限/只能只读分析/无法运行命令”，严禁只交口头方案或复述结论！"
            "必须实际读取目标代码 -> 应用最小清晰修改 -> 运行测试/编译/接口验证，并按实测返回："
            "1) `修改文件与关键行号清单`；2) `实测验证命令与完整输出/退出码`；3) `剩余未验证边界`。"
        )
        listen_rule = (
            "【实施模式：代码落地 + 实测闭环】以真实工作区改动和实测输出为唯一交付标准。"
        )
        tail_rule = (
            "规则：第一行 `@human` 汇报落地结果；正文必须包含实际改动的文件路径、`git diff --stat` / 关键符号、以及真实运行的测试或服务验证输出。"
        )
    elif is_report_synthesis:
        role_rule = (
            f"【汇报执笔授权：你当前代表团队/队长 (`{cap}`) 向人类（@human）交付最终正式解决方案与结论报告】"
            "你是面向决策者的首席方案执笔人，必须**先给最终结论、对比决策矩阵、完整落地方案与可核验实证，再附诚实审计签字附注**；"
            "严禁把成员履约流水账、串台/超时详情或大段复盘考核打分表堆在报告开头！"
            "严禁写成成员互评、《dialectical-negation》否定表或写「不代行队长定案/请@队长收口」，严禁输出 `[V]`/`Title:` 协议头；"
            "涉及代码/命令/文件状态允许只读核查真实 `file:line` 或实测结果，严禁编造未验证通过结论，失联/失败成员必须如实披露。"
        )
        listen_rule = (
            "【汇报模式：面向人类直接交付结论与方案 (`final_report`)】成员复盘与打分归独立复盘子群 (`ret_*`) 负责，本汇报群只交付让人类无需翻聊天记录即可直接拍板落地的完整方案报告，首行必须以「已完成：…」或「未完成：…」点明核心结论。"
        )
        tail_rule = (
            "规则：首行必须是「已完成：<结论要点>…」或「未完成：<阻塞点>…」；正文中必须直接写出 Markdown 对比表格、具体方案参数/模块架构/实施步骤与可核验 `file:line` 实证；"
            "禁止以 `@其它bot` 开头写互评或「收到 #xxx/肯定 @/反驳 @」，禁止在汇报正文放「议题×每人发言打分表」。"
        )
    elif is_report_room:
        role_rule = (
            f"【汇报子群交互对话与核查：你当前代表 `{bot}`（本群队长 `{cap}`，法定副队长 `{vice}`）直接响应人类（@human）追问或核验】"
            "请严格遵守队长汇报规范："
            "1) 结论先行、证据落地——代码细节必须给出精确 `file:line`，验证结论必须给命令/退出码/关键输出，交付文件给出仓库相对路径；"
            "2) 诚实门禁——未验证或成员失联/超时/未签字项如实直说，严禁虚假 PASS；"
            "3) 直接精准回应当前追问，不要重复整篇大报告，也不要强行以「已完成：…」模板开头，严禁输出 `[V]`/`Title:` 协议头。"
        )
        listen_rule = (
            "【汇报子群交互 (`report_qa`)】围绕已归档终稿、工作区产物与真实代码状态，向 `@human` 提供可追查、可复核的解答或修订。"
        )
        tail_rule = (
            "规则：第一行请直接 `@human`（如有协同点名成员可一并 `@`）回答核心问题，附上可核验的路径、行号或实操依据。"
        )
    else:
        role_rule = (
            f"【身份授权：你是本群当前唯一队长 (`{cap}`)，法定副队长 `{vice}`】请以队长视角统筹拆解、研判、裁决或汇总，直接推进当前议程，严禁等待或推诿给上一任队长；禁止 `@{bot}` 自艾特，发布指令/裁决时第一行必须明确 `@all` 或 `@具体成员名`。"
            if is_cap else
            f"【身份边界：你是普通群成员 (`{bot}`)，当前唯一队长是 `@{cap}`，法定副队长 `{vice}`】严禁越权以队长身份主持或发布最终定案；禁止 `@{bot}` 自艾特，回答第一行必须明确 @ 呼叫你的人或被你评议的发言人。"
        )
        listen_rule = (
            "【订阅模式：全员订阅全群发言 (`all_hear_all`)】群内每位成员的每条发言都会完整播报给你。收到他人发言后，请先独立对照「原始发起人锚点」与「你自己的初始思考锚点」，"
            "再给出明确表态：`肯定 @发言人：<理由>`、`反驳 @发言人：「原话」；不赞同，因为…；证据：…` 或 `建议 @发言人：<具体建议>`，必须主动 `@发言人` 本人沟通。"
            if all_hear else
            "【订阅模式：只订阅群主/队长 (`captain_only`)】仅围绕队长/发起人指令回应，主要 `@队长` 或指定对象汇报。"
        )
        tail_rule = (
            "规则：回答第一行必须 @ 呼叫你的人（或被评议的 `@发言人`）；若对他人观点发表否定或认可，必须加载《dialectical-negation》拆点给可核验代码/命令/文件证据或写明「否定穷尽说明」；禁止只回「收到/没意见」敷衍。"
        )
    alive_at_hint = ", ".join(f"@{m}" for m in alive_members) if alive_members else f"@{cap}"
    parts: list[str] = [
        f"你在群聊 `{room['title']}` (Project `{room['project_id']}`, 槽位 `{room['slot_name']}`，代码仓库根目录 `{root}`) 中扮演 `{bot}`；本群队长 `{cap}`，法定副队长 `{vice}`，存活成员 `{','.join(alive_members)}`（总名册 `{','.join(room['members'])}`）。请精炼输出以便多人高效辩论。",
        role_rule,
        listen_rule,
        (
            "【纯 Web 协同总线通信铁律（已完全脱离 Slack）】\n"
            "- 当前会话直接运行在本地 `Web Group Chat` 群聊总线上，**不存在也不允许访问 Slack**。\n"
            "- **严禁**调用 `slack_*` MCP 工具，**严禁**提及 `#bot-backchannel` / `force_new` 协作串，**严禁**使用 `<@U...>` Slack 用户 ID。\n"
            f"- 如需点名或回应同群成员，**必须直接写出纯文本 `@成员名`**（当前可唤醒存活成员：{alive_at_hint}）。"
        ),
        *(
            [
                f"【🟢 DSH 代码块工具协议已在线（仓库根 `{root}`）】\n"
                "- 工作机制：主机工具并非挂载在模型内置 Function-Calling 栏中，而是由外层常驻 DSH 守护进程实时解析你回复中的 ```tool 纯文本代码块，在目标主机执行后把真实回显发回给你（不依赖模型自身内置工具插件）。\n"
                "- 凡需独立核验源码、落盘产物、`git diff`、`md5sum`、`.overflow_stage/*.txt` 分页或运行命令，请直接输出 ```tool 代码块（`READ <文件> <起>-<止>` / `GREP <正则> <目录>` / `LIST <目录>` / `RUN <命令>`），系统会自动执行并回传真实结果，无需请用户代运行或贴输出。"
            ]
            if bot in ("chatgptweb", "geminiweb", "googleweb", "deepseekweb")
            else []
        ),
        tail_rule,
    ]
    if dead_bots:
        dead_fmt = "、".join(f"`{d}`" for d in dead_bots)
        ban_at = " / ".join(f"@{d}" for d in dead_bots)
        parts.append(
            f"【🔴 已失联/死亡成员黑名单（绝对禁止呼叫·禁止派活·禁止等待）】\n"
            f"以下成员经真实调用/保活检测已判定为 `dead` 不可用：{dead_fmt}。\n"
            + "\n".join(health_lines)
            + f"\n硬性禁令：正文中**严禁出现 `{ban_at}`**，只能在存活成员（{alive_at_hint}）之间协同。"
        )
    elif health_lines:
        parts.append("【当前异常/降级成员状态（请勿死等失联成员）】\n" + "\n".join(health_lines))
    if root_anchor_txt:
        parts.append(
            f"【📌 原始议题 / 发起人原文锚点（严禁偏题或被下游回复覆盖）】\n{root_anchor_txt}"
        )
    if self_anchor:
        parts.append(
            f"【🧠 你自己的初始独立思考锚点（防覆盖底稿）】\n{self_anchor}\n"
            "（提示：这是你在听到群友后续互评之前自己得出的初始独立判断；严禁无实证地被他人的局部回复覆盖立场，若要修正请说明具体新证据。）"
        )
    if focus_lines:
        parts.append("【👂 本轮你刚听到的待评议完整发言】\n" + "\n".join(focus_lines))
    if skill_txt:
        parts.append(f"【个人成长记忆 ({bot})】\n{skill_txt}")
    if chunks:
        parts.append("\n".join(chunks))
    parts.append(f"【本轮需你回应的任务】\n{task_prompt}")
    return "\n\n".join(parts)


_VALID_ACCT_STATUSES = {"", "ok", "ok_200", "active", "ready", "valid", "bound"}
_HARD_BAD_ACCT_STATUSES = {"invalid", "logged_out", "restricted_403", "auth_403_illegal", "banned", "disabled", "paused_desktop_exclusive", "missing_token"}
_ACCT_FATAL_ERR_RE = re.compile(
    r"(?:unauthorized|401|403|turn\.failed|token[_\s-]?(?:revoked|expired)|logged[_\s-]?out|"
    r"cf_wall|restricted_403|code=11140|invalid|quota|429|not logged in|authentication|"
    r"pinned_account_unavailable|reserved_for_slack|external_lock|bridge_cooldown|gpool_cooldown|"
    r"No conversation found with session|"
    r"no such file|command not found|not supported|not configured|地区资格|不可用|无可用账号)",
    re.I,
)
_HARD_PERM_FATAL_ERR_RE = re.compile(
    r"(?:unauthorized|401|403|turn\.failed|token[_\s-]?(?:revoked|expired)|logged[_\s-]?out|"
    r"restricted_403|code=11140|not logged in|authentication|account_deactivated|ActionRequiredError|"
    r"usage[\s_]?limit[\s_]?reached|no such file|command not found|not configured|地区资格)",
    re.I,
)
_TRANSIENT_RECOVERABLE_ERR_RE = re.compile(
    r"(?:timeout|timed\s*out|超时|cf_wall|just a moment|请稍候|network_error|external_lock|"
    r"reserved_for_slack|channel_busy|running_async|cooldown|quota|429|rate[\s_]?limit|bridge_cooldown:cf_wall)",
    re.I,
)


def _is_account_or_fatal_err(err_s: str) -> bool:
    return bool(_ACCT_FATAL_ERR_RE.search(err_s or ""))


def _is_hard_perm_fatal_err(err_s: str) -> bool:
    txt = str(err_s or "")
    if "logged_out" in txt.lower() and "bridge_cooldown:cf_wall" not in txt.lower():
        return True
    return bool(_HARD_PERM_FATAL_ERR_RE.search(txt))


def _is_transient_recoverable_err(err_s: str) -> bool:
    txt = str(err_s or "")
    return bool(_TRANSIENT_RECOVERABLE_ERR_RE.search(txt)) and not _is_hard_perm_fatal_err(txt)


def _is_infra_timeout_or_lock_err(err_s: str) -> bool:
    txt = str(err_s or "")
    return bool(re.search(r"(?:timeout|timed\s*out|超时|network_error|external_lock|channel_busy|running_async)", txt, re.I)) and not _is_hard_perm_fatal_err(txt)


def _bot_has_real_config_accounts(root: Path, bot: str) -> bool:
    try:
        model = solo_helper._model_entry(root, bot)
        pool_name = str(model.get("pool") or "")
        if not pool_name:
            return False
        cfg_p = root / "bots" / pool_name / "config.json"
        if cfg_p.is_file():
            doc = pools.load_json(cfg_p, {})
            if any(isinstance(a, dict) and a.get("name") for a in (doc.get("accounts") or [])):
                return True
        if pool_name == "chatgpt":
            import tempfile as _tmp
            if not str(root).startswith(_tmp.gettempdir()):
                gw = pools._codex_gateway_status(light=True)
                if gw.get("online") and (gw.get("accounts") or []):
                    return True
    except Exception:
        pass
    return False


def _has_pool_recoverable_accounts(
    root: Path,
    bot: str,
    *,
    exclude: set[str] | None = None,
) -> bool:
    if not _bot_has_real_config_accounts(root, bot):
        return False
    skip = set(exclude or set())
    try:
        accts = solo_helper.list_solo_accounts(root, bot)
        for a in accts:
            nm = str(a.get("name") or "").strip()
            if not nm or nm == "default" or nm in skip:
                continue
            grp = str(a.get("group") or "").lower()
            st = str(a.get("status") or "").lower()
            if grp in ("valid", "limited"):
                return True
            if grp not in ("disabled", "invalid") and st not in _HARD_BAD_ACCT_STATUSES:
                return True
    except Exception:
        pass
    return False


def _pool_has_newer_ok_than(root: Path, bot: str, since_ts: float) -> bool:
    if since_ts <= 0:
        return False
    try:
        model = solo_helper._model_entry(root, bot)
        pool_name = str(model.get("pool") or "")
        if not pool_name:
            return False
        st_p = root / "bots" / pool_name / "state/accounts-status.json"
        if pool_name == "antigravity" and not st_p.is_file():
            st_p = pools._AGY_POOL_DIR / "state/accounts-status.json"
        doc = pools.load_json(st_p, {"accounts": {}})
        for rec in (doc.get("accounts") or {}).values():
            if isinstance(rec, dict) and str(rec.get("state") or "").lower() in _VALID_ACCT_STATUSES:
                if float(rec.get("last_ok") or 0) > since_ts:
                    return True
    except Exception:
        pass
    return False


def _auto_revive_dead_cursors(root: Path, room_id: str, bots: list[str] | None = None) -> list[str]:
    with _db(root) as con:
        rows = con.execute(
            "SELECT bot, status, probe_detail, last_error, probe_at FROM member_cursors WHERE room_id = ? AND status = 'dead'",
            (room_id,),
        ).fetchall()
    if not rows:
        return []
    wanted = set(bots) if bots else None
    revived: list[str] = []
    for r in rows:
        b = str(r["bot"] or "")
        if wanted is not None and b not in wanted:
            continue
        pdet = str(r["probe_detail"] or "")
        lerr = str(r["last_error"] or "")
        pat = float(r["probe_at"] or 0.0)
        recoverable_reason = (
            "无可用健康账号" in pdet
            or "无可用健康账号" in lerr
            or _pool_has_newer_ok_than(root, b, pat)
            or ("cf_wall" in (pdet + " " + lerr).lower() and pat > 0 and (time.time() - pat) >= 300.0)
        )
        if not recoverable_reason:
            continue
        if not _bot_has_real_config_accounts(root, b):
            continue
        cands = [c for c in _sync_pick_candidate_accounts(root, b) if c and c != "default"]
        if not cands:
            continue
        with _db(root) as con:
            con.execute(
                """
                UPDATE member_cursors
                SET status = 'ok', fail_strikes = 0, last_error = '',
                    active_account = ?, probe_status = 'ok',
                    probe_detail = ?, probe_at = ?
                WHERE room_id = ? AND bot = ? AND status = 'dead'
                """,
                (cands[0], f"账号池已恢复 ({cands[0]} 等 {len(cands)} 个可用)", time.time(), room_id, b),
            )
        revived.append(b)
    return revived


def _sync_pick_candidate_accounts(
    root: Path,
    bot: str,
    exclude: set[str] | None = None,
    preferred: str = "",
) -> list[str]:
    accts = solo_helper.list_solo_accounts(root, bot)
    skip = set(exclude or set())
    bridge_map: dict[str, dict[str, Any]] = {}
    is_web_bridge_pool = False
    try:
        model = solo_helper._model_entry(root, bot)
        pool_name = str(model.get("pool") or "")
        if pool_name in pools.WEB_BRIDGE_META:
            is_web_bridge_pool = True
            bridge_fn = getattr(solo_helper, "_web_bridge_pool_map", None)
            if callable(bridge_fn):
                bridge_map = bridge_fn(root, pool_name) or {}
    except Exception:
        bridge_map = {}

    cooldown_statuses = set(getattr(pools, "COOLDOWN_STATES", ()) or ()) | {
        "cooldown", "quota", "quota_429", "rate", "rate_429", "pool_quota_cooldown", "gw_quota_cooldown", "capacity_cooldown"
    }
    status_map: dict[str, str] = {}
    group_map: dict[str, str] = {}
    ok_list: list[str] = []
    soft_fallback: list[str] = []
    for a in accts:
        nm = str(a.get("name") or "").strip()
        if not nm:
            continue
        grp = str(a.get("group") or "").lower()
        group_map[nm] = grp
        if bridge_map and nm in bridge_map:
            bm = bridge_map[nm]
            if not bm.get("available_for_mcp"):
                skip.add(nm)
                status_map[nm] = str(bm.get("reason") or "unavailable")
                continue
        st = str(a.get("status") or "").lower()
        status_map[nm] = st
        if nm in skip:
            continue
        if is_web_bridge_pool and pools._is_profile_flock_held(root / "bots" / pool_name / "profiles" / nm):
            skip.add(nm)
            status_map[nm] = "external_lock"
            continue
        if grp in ("disabled", "invalid", "limited") or st in _HARD_BAD_ACCT_STATUSES or st in cooldown_statuses:
            continue
        if st in _VALID_ACCT_STATUSES:
            ok_list.append(nm)
        else:
            soft_fallback.append(nm)

    if bridge_map:
        for nm, bm in bridge_map.items():
            if nm and nm not in skip and nm not in ok_list and bm.get("available_for_mcp"):
                ok_list.append(nm)
                status_map.setdefault(nm, "ok")

    ordered: list[str] = []
    if preferred and preferred not in skip and status_map.get(preferred, "") in _VALID_ACCT_STATUSES:
        ordered.append(preferred)

    try:
        model = solo_helper._model_entry(root, bot)
        if model.get("pool") == "chatgpt":
            ap = solo_helper._load_bot_module(root, "chatgpt", "pool")
            ar = solo_helper._load_bot_module(root, "chatgpt-codex", "app_runtime")
            cands = ar.usable_accounts(ap.pick("", ap.load_config()))
            ok_set = set(ok_list)
            for nm in cands:
                if nm and nm not in skip and nm not in ordered and (not ok_set or nm in ok_set):
                    ordered.append(nm)
    except Exception:
        pass

    last_ok_map = {str(a.get("name") or ""): float(a.get("last_ok") or 0.0) for a in accts if isinstance(a, dict)}
    if bridge_map or any(last_ok_map.values()):
        ok_rest = [nm for nm in ok_list if nm not in ordered]
        ok_rest.sort(
            key=lambda nm: (
                0 if (bridge_map.get(nm) or {}).get("warm_in_mcp") else 1,
                -float(last_ok_map.get(nm) or 0.0),
            )
        )
        for nm in ok_rest:
            ordered.append(nm)
    for nm in ok_list:
        if nm not in ordered:
            ordered.append(nm)
    if not ordered and is_web_bridge_pool and bridge_map:
        for nm, bm in bridge_map.items():
            if not nm or nm in skip:
                continue
            rsn = str(bm.get("reason") or "")
            rem_m = float(bm.get("cooldown_rem_min") or 0.0)
            if rsn in ("state:cf_wall", "bridge_cooldown:cf_wall") and rem_m <= 0:
                ordered.append(nm)
    if not ordered and not (is_web_bridge_pool and bridge_map):
        for nm in soft_fallback:
            if nm not in ordered:
                ordered.append(nm)
    if not ordered and accts and not (is_web_bridge_pool and bridge_map):
        first_nm = str(accts[0].get("name") or "default")
        if (
            first_nm not in skip
            and status_map.get(first_nm, "") not in _HARD_BAD_ACCT_STATUSES
            and status_map.get(first_nm, "") not in cooldown_statuses
            and group_map.get(first_nm, "") not in ("disabled", "invalid", "limited")
        ):
            ordered.append(first_nm)
    return ordered[:12]


async def _pick_healthy_account(root: Path, bot: str, exclude: set[str] | None = None) -> str:
    cands = _sync_pick_candidate_accounts(root, bot, exclude=exclude)
    return cands[0] if cands else "default"


async def _call_solo_compat(
    root: Path,
    bot: str,
    acct: str,
    prompt_text: str,
    *,
    project_id: str,
    session_id: str,
    cwd_override: str,
    thread_ts: str = "",
    timeout_override: float = 0.0,
    ephemeral: bool = False,
    model_override: str = "",
    require_tools: bool = False,
) -> dict[str, Any]:
    call_kwargs: dict[str, Any] = {
        "project_id": project_id,
        "session_id": session_id,
        "cwd_override": cwd_override,
    }
    optional_kw: dict[str, Any] = {}
    if thread_ts:
        optional_kw["thread_ts"] = thread_ts
    if timeout_override and timeout_override > 0:
        optional_kw["timeout_override"] = timeout_override
    if ephemeral:
        optional_kw["ephemeral"] = True
    if str(model_override or "").strip():
        optional_kw["model_override"] = str(model_override).strip()
    if require_tools:
        optional_kw["require_tools"] = True

    try:
        sig = inspect.signature(solo_helper.execute_solo_chat)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        for k, v in optional_kw.items():
            if has_var_kw or k in sig.parameters:
                call_kwargs[k] = v
    except (TypeError, ValueError):
        pass

    for _ in range(len(optional_kw) + 1):
        try:
            return await solo_helper.execute_solo_chat(root, bot, acct, prompt_text, **call_kwargs)
        except TypeError as exc:
            msg_exc = str(exc)
            dropped = False
            for k in list(optional_kw):
                if k in msg_exc and k in call_kwargs:
                    call_kwargs.pop(k, None)
                    dropped = True
            if not dropped:
                raise
    return await solo_helper.execute_solo_chat(root, bot, acct, prompt_text, **call_kwargs)


def _record_member_failure(
    root: Path,
    room: dict[str, Any],
    bot: str,
    err_s: str,
    topic_idx: int = 0,
    *,
    exhausted_pool: bool = False,
    probe_latency_s: float | None = None,
) -> tuple[str, int]:
    with _db(root) as con:
        r = con.execute("SELECT fail_strikes FROM member_cursors WHERE room_id = ? AND bot = ?", (room["room_id"], bot)).fetchone()
        strikes = (int(r["fail_strikes"] or 0) if r else 0) + 1
        if exhausted_pool:
            strikes = max(strikes, 3)
        verdict = "dead" if (exhausted_pool or strikes >= 3) else "degraded"
        probe_st = "failed" if verdict == "dead" else "degraded"
        if verdict == "dead":
            con.execute(
                """
                UPDATE member_cursors
                SET fail_strikes = ?, status = 'dead', last_error = ?,
                    active_account = '', probe_status = ?, probe_detail = ?, probe_at = ?,
                    probe_latency_s = CASE WHEN ? IS NOT NULL THEN ? ELSE probe_latency_s END
                WHERE room_id = ? AND bot = ?
                """,
                (strikes, err_s[:240], probe_st, err_s[:200], time.time(), probe_latency_s, probe_latency_s, room["room_id"], bot),
            )
            if room.get("vice_captain") == bot:
                alive_rows = {
                    cr["bot"]: str(cr["status"] or "ok")
                    for cr in con.execute("SELECT bot, status FROM member_cursors WHERE room_id = ?", (room["room_id"],)).fetchall()
                }
                new_vc = next(
                    (m for m in room["members"] if m != room["captain"] and m != bot and alive_rows.get(m, "ok") != "dead"),
                    "",
                )
                con.execute("UPDATE rooms SET vice_captain = ? WHERE room_id = ?", (new_vc, room["room_id"]))
                room["vice_captain"] = new_vc
        else:
            con.execute(
                "UPDATE member_cursors SET fail_strikes = ?, status = ?, last_error = ?, probe_status = ? WHERE room_id = ? AND bot = ?",
                (strikes, verdict, err_s[:240], probe_st, room["room_id"], bot),
            )
        already_rep = con.execute(
            "SELECT 1 FROM rooms WHERE parent_id = ? AND kind = 'repair' AND (title LIKE ? OR topic_anchor LIKE ?)",
            (room["room_id"], f"%修复 {bot}%", f"%{bot}%"),
        ).fetchone()
    if room.get("kind") != "report":
        append_message(
            root, room["room_id"], "system",
            (
                f"🔴 `{bot}` 已判定失联 (`dead` · 失败 {strikes}/3)：{err_s[:200]}\n"
                f"- 禁止继续 `@` 呼叫或等待 `{bot}`，请新队长/成员仅在存活成员间完成协同。"
                if verdict == "dead" else
                f"⚠️ `{bot}` 调用异常 (`{verdict}` · 失败计数 {strikes}/3)：{err_s[:200]}"
            ),
            msg_kind="health_alert", topic_idx=topic_idx,
        )
    if verdict == "dead" and room.get("kind") not in ("repair", "retro", "report") and not already_rep:
        _spawn_repair_subroom(root, room, bot, err_s[:160])
    return verdict, strikes


def _sync_project_member_ok(
    root: Path,
    project_id: str,
    room_id: str,
    bot: str,
    conv_id: str = "",
    *,
    active_account: str = "",
    probe_detail: str = "",
    probe_latency_s: float = 0.0,
) -> None:
    """Propagate healthy recovery & verified active account across peer rooms in the same Project."""
    now = time.time()
    with _db(root) as con:
        con.execute(
            """
            UPDATE member_cursors
            SET fail_strikes = 0, status = 'ok', last_error = '',
                active_account = CASE WHEN ? != '' THEN ? ELSE active_account END,
                probe_status = CASE WHEN ? != '' OR ? != '' THEN 'ok' ELSE probe_status END,
                probe_detail = CASE WHEN ? != '' THEN ? ELSE probe_detail END,
                probe_at = CASE WHEN ? != '' OR ? != '' THEN ? ELSE probe_at END,
                probe_latency_s = CASE WHEN ? > 0 THEN ? ELSE probe_latency_s END,
                conversation_id = CASE WHEN room_id = ? AND ? != '' THEN ? ELSE conversation_id END
            WHERE bot = ? AND room_id IN (SELECT room_id FROM rooms WHERE project_id = ?)
            """,
            (
                active_account, active_account,
                active_account, probe_detail,
                probe_detail, probe_detail,
                active_account, probe_detail, now,
                probe_latency_s, probe_latency_s,
                room_id, conv_id, conv_id,
                bot, project_id,
            ),
        )
        # Archive recovered repair subrooms permanently instead of deleting their audit trail
        rep_title = f"🔧 修理工旁路：修复 {bot}"
        rep_rows = con.execute(
            "SELECT room_id, captain, phase, status FROM rooms WHERE project_id = ? AND kind = 'repair' AND title = ?",
            (project_id, rep_title),
        ).fetchall()
        resolved_rep_ids: list[tuple[str, str]] = []
        for rr in rep_rows:
            rr_id = str(rr["room_id"])
            if str(rr["phase"] or "") != "done" or str(rr["status"] or "") != "done":
                con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (now, rr_id))
                resolved_rep_ids.append((rr_id, str(rr["captain"] or "system")))
    for rr_id, rr_cap in resolved_rep_ids:
        append_message(
            root, rr_id, rr_cap,
            f"🟢 `{bot}` 已在同 Project 中恢复健康（当前账号：`{active_account or '已校验可用'}`），本旁路修理子群保留完整记录并归档为 `done`。",
            msg_kind="repair_resolved",
        )


def _filter_alive_bots(root: Path, room_id: str, bots: list[str]) -> tuple[list[str], list[str]]:
    _auto_revive_dead_cursors(root, room_id, bots)
    with _db(root) as con:
        status_map = {
            r["bot"]: str(r["status"] or "ok")
            for r in con.execute("SELECT bot, status FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()
        }
    alive: list[str] = []
    dead: list[str] = []
    for b in bots:
        if status_map.get(b, "ok") == "dead":
            dead.append(b)
        else:
            alive.append(b)
    return alive, dead


def _web_bridge_has_interactive_inflight(root: Path, bot: str) -> bool:
    """Return True when the bot's local Web MCP bridge is actively serving a non-probe job."""
    import tempfile as _tmpmod
    if str(root).startswith(_tmpmod.gettempdir()):
        return False
    try:
        pool = solo_helper._model_entry(root, bot, include_counts=False).get("pool") or ""
        meta = pools.WEB_BRIDGE_META.get(pool)
        if not meta:
            return False
        port = int(meta["port"])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/pool_status", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        in_flight = data.get("in_flight") if isinstance(data, dict) else {}
        if isinstance(in_flight, dict):
            return any(not str(ch).startswith("webui-probe-") for ch in in_flight.keys())
    except Exception:
        return False
    return False


async def preflight_room_members(
    root: Path,
    room_id: str,
    bots: list[str] | None = None,
    *,
    emit_report: bool = True,
    max_web_candidates: int = 8,
    skip_busy_web_bridge: bool = False,
) -> dict[str, Any]:
    """Keepalive probe on room launch/demand: ping each member, failover bad accounts, mark dead immediately."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    proj_dir = str(_room_dir(root, room["project_id"]))
    cursor_map = {c["bot"]: c for c in detail.get("cursors") or []}
    targets = [b for b in (bots or room["members"]) if b in room["members"]]
    if not targets:
        return {"ok": True, "room_id": room_id, "results": {}, "alive_bots": [], "dead_bots": [], "captain_switched": None}

    with _db(root) as con:
        for b in targets:
            con.execute(
                "UPDATE member_cursors SET probe_status = 'probing', probe_detail = '正在发送保活消息检测...' WHERE room_id = ? AND bot = ?",
                (room_id, b),
            )

    sem = asyncio.Semaphore(4)
    results: dict[str, dict[str, Any]] = {}

    async def _probe_one(bot: str) -> None:
        async with sem:
            t0 = time.time()
            pref = str((cursor_map.get(bot) or {}).get("active_account") or "")
            def _pick_pf_sync():
                _cands = _sync_pick_candidate_accounts(root, bot, preferred=pref)
                try:
                    _is_web = bool(solo_helper._model_entry(root, bot).get("is_web"))
                except Exception:
                    _is_web = bot.endswith("web")
                return _cands, _is_web
            cands, is_web_bot = await asyncio.to_thread(_pick_pf_sync)
            switched_from: list[str] = []
            last_err = f"{bot} 账号池无可用健康账号"
            if bot == "chatgpt":
                cx_st = await asyncio.to_thread(pools._codex_gateway_status)
                if cx_st.get("online"):
                    usable_rows = [a for a in (cx_st.get("accounts") or []) if isinstance(a, dict) and a.get("usable")]
                    if int(cx_st.get("usable_count") or 0) <= 0 or not usable_rows:
                        cands = []
                        last_err = "Codex :8047 网关当前 0 个可用账号（已停止穿透保活）"
                    else:
                        top_acct = str(usable_rows[0].get("account") or (cands[0] if cands else "gateway"))
                        lat = round(time.time() - t0, 2)
                        pdetail = f":8047 隔离网关就绪（{len(usable_rows)} 个可用 · {top_acct} · 免烧 token 巡检）"
                        await asyncio.to_thread(
                            _sync_project_member_ok,
                            root, room["project_id"], room_id, bot,
                            active_account=top_acct, probe_detail=pdetail, probe_latency_s=lat,
                        )
                        results[bot] = {
                            "ok": True,
                            "status": "ok",
                            "account": top_acct,
                            "switched_from": [],
                            "latency_s": lat,
                            "detail": pdetail,
                        }
                        return
            if skip_busy_web_bridge and is_web_bot and await asyncio.to_thread(_web_bridge_has_interactive_inflight, root, bot):
                cur_row = cursor_map.get(bot) or {}
                keep_st = str(cur_row.get("status") or "ok")
                keep_acct = pref or (cands[0] if cands else "")
                pdetail = "网页桥接正忙于交互对话，后台定时巡检自动礼让"
                with _db(root) as con:
                    con.execute(
                        "UPDATE member_cursors SET probe_status = ?, probe_detail = ? WHERE room_id = ? AND bot = ?",
                        ("ok" if keep_st != "dead" else "dead", pdetail, room_id, bot),
                    )
                results[bot] = {
                    "ok": keep_st != "dead",
                    "status": keep_st,
                    "account": keep_acct,
                    "switched_from": [],
                    "latency_s": 0.0,
                    "detail": pdetail,
                    "skipped_busy": True,
                }
                return
            probe_timeout = 90.0 if is_web_bot else 60.0
            cand_limit = max(1, int(max_web_candidates or 8)) if is_web_bot else 8
            attempted_accts: list[str] = []
            for acct in cands[:cand_limit]:
                attempted_accts.append(acct)
                try:
                    chosen_probe_model = _resolve_member_model(room, bot, acct)
                    res = await _call_solo_compat(
                        root, bot, acct,
                        "保活连通性检测：收到请仅回复 OK",
                        project_id=room["project_id"],
                        session_id=f"probe_{room_id}_{bot}_{acct}",
                        cwd_override=proj_dir,
                        thread_ts=room_id,
                        timeout_override=probe_timeout,
                        ephemeral=True,
                        model_override=chosen_probe_model,
                    )
                    reply = str(res.get("reply") or "").strip()
                    err_fn = getattr(solo_helper, "_looks_like_cli_error_reply", None)
                    bad_cli = bool(err_fn(reply)) if callable(err_fn) else False
                    ok_reply = bool(res.get("ok")) and bool(reply) and not bad_cli and not bcs.is_system_or_adapter_noise(reply)
                    if ok_reply:
                        lat = round(time.time() - t0, 2)
                        pdetail = (
                            f"已跳过异常账号({','.join(switched_from)}) -> 自动切换为 {acct} ({lat}s)"
                            if switched_from else
                            f"保活通过 · 当前账号 {acct} ({lat}s)"
                        )
                        await asyncio.to_thread(
                            _sync_project_member_ok,
                            root, room["project_id"], room_id, bot,
                            active_account=acct, probe_detail=pdetail, probe_latency_s=lat,
                        )
                        results[bot] = {
                            "ok": True,
                            "status": "ok",
                            "account": acct,
                            "switched_from": switched_from,
                            "latency_s": lat,
                            "detail": pdetail,
                        }
                        return
                    err_txt = str(res.get("detail") or reply or "保活无响应")[:180]
                    switched_from.append(f"{acct}({err_txt[:45]})")
                    last_err = err_txt
                except (Exception, SystemExit) as exc:
                    err_txt = str(exc)[:180]
                    switched_from.append(f"{acct}({err_txt[:45]})")
                    last_err = err_txt

            lat = round(time.time() - t0, 2)
            has_recoverable = _has_pool_recoverable_accounts(root, bot, exclude=set(attempted_accts))
            infra_only = _is_infra_timeout_or_lock_err(last_err)
            mark_degraded = has_recoverable or (bool(cands) and infra_only and _bot_has_real_config_accounts(root, bot))
            fail_detail = (
                f"候选暂不可用(池内仍有可恢复账号) [{'; '.join(switched_from[:3])}]"
                if (mark_degraded and cands) else
                (f"{last_err}（池内存在可恢复/保留账号，降级不判死）" if mark_degraded else (
                    f"全部 {len(cands)} 个候选账号不可用 [{'; '.join(switched_from[:3])}]"
                    if cands else
                    last_err
                ))
            )[:220]
            if mark_degraded:
                with _db(root) as con:
                    r_st = con.execute("SELECT fail_strikes FROM member_cursors WHERE room_id = ? AND bot = ?", (room_id, bot)).fetchone()
                    cur_strikes = int(r_st["fail_strikes"] or 0) + 1 if r_st else 1
                    degraded_st = "degraded" if (cur_strikes < 3 or has_recoverable) else "dead"
                    con.execute(
                        """
                        UPDATE member_cursors
                        SET status = ?, fail_strikes = ?, last_error = ?,
                            probe_status = 'degraded', probe_detail = ?, probe_at = ?, probe_latency_s = ?
                        WHERE room_id = ? AND bot = ?
                        """,
                        (degraded_st, min(cur_strikes, 2) if has_recoverable else cur_strikes, last_err[:240], fail_detail, time.time(), lat, room_id, bot),
                    )
                results[bot] = {
                    "ok": False,
                    "status": degraded_st,
                    "account": "",
                    "switched_from": switched_from,
                    "latency_s": lat,
                    "detail": fail_detail,
                }
            else:
                with _db(root) as con:
                    con.execute(
                        """
                        UPDATE member_cursors
                        SET status = 'dead', fail_strikes = 3, last_error = ?,
                            active_account = '', probe_status = 'failed', probe_detail = ?, probe_at = ?, probe_latency_s = ?
                        WHERE room_id = ? AND bot = ?
                        """,
                        (last_err[:240], fail_detail, time.time(), lat, room_id, bot),
                    )
                results[bot] = {
                    "ok": False,
                    "status": "dead",
                    "account": "",
                    "switched_from": switched_from,
                    "latency_s": lat,
                    "detail": fail_detail,
                }

    await asyncio.gather(*(_probe_one(b) for b in targets))

    alive_bots = [b for b in room["members"] if (results.get(b, {}).get("ok") is True) or (b not in results and (cursor_map.get(b) or {}).get("status", "ok") != "dead")]
    dead_bots = [b for b, r in results.items() if not r.get("ok")]

    captain_switched = None
    if room["captain"] in dead_bots and alive_bots:
        pref_next = room.get("vice_captain") if room.get("vice_captain") in alive_bots else alive_bots[0]
        captain_switched = switch_captain(
            root, room_id, pref_next,
            reason=f"preflight_captain_dead:{room['captain']}",
            source="preflight_auto",
        )
    elif room.get("vice_captain") in dead_bots:
        refreshed = get_room_detail(root, room_id)["room"]
        new_vc = next((m for m in alive_bots if m != refreshed["captain"]), "")
        with _db(root) as con:
            con.execute("UPDATE rooms SET vice_captain = ? WHERE room_id = ?", (new_vc, room_id))

    if emit_report:
        lines = [f"🩺 **全员开团保活检测完成**（存活 `{len(alive_bots)}` · 熔断 `{len(dead_bots)}`）"]
        if captain_switched and captain_switched.get("new_captain"):
            lines.append(f"- 👑 原队长 `{room['captain']}` 保活失败，已自动顺位切换为 `{captain_switched['new_captain']}`")
        for b in targets:
            r = results.get(b) or {}
            if r.get("ok"):
                sw = f"（已自动避开异常：`{', '.join(r['switched_from'])}`）" if r.get("switched_from") else ""
                lines.append(f"- 🟢 `{b}`：保活通过 · 绑定 `{r['account']}` · `{r['latency_s']}s` {sw}")
            else:
                lines.append(f"- 🔴 `{b}`：已标 `dead`（禁止后续 `@` 呼叫）· {r.get('detail', '不可用')}")
        append_message(
            root, room_id, "system", "\n".join(lines),
            at_targets=alive_bots or room["members"],
            msg_kind="preflight_report",
            extra_visual={"kind": "preflight", "results": results, "alive": alive_bots, "dead": dead_bots},
        )
    return {
        "ok": True,
        "room_id": room_id,
        "results": results,
        "alive_bots": alive_bots,
        "dead_bots": dead_bots,
        "captain_switched": captain_switched,
    }


async def tick_scheduled_room_health(root: Path, *, force: bool = False, emit_unchanged: bool = False) -> dict[str, Any]:
    """Run periodic health checks & auto account failover for rooms configured with health_check_interval_sec >= 60."""
    now = time.time()
    checked: list[dict[str, Any]] = []
    all_rooms = await asyncio.to_thread(list_rooms, root)
    rooms_by_id = {r["room_id"]: r for r in all_rooms}
    for room in all_rooms:
        if room.get("kind") in ("repair", "retro", "report") or room.get("status") == "running":
            continue
        rid = room["room_id"]
        st_map = room.get("settings") or {}
        try:
            interval = int(st_map.get("health_check_interval_sec") or 0)
        except (TypeError, ValueError):
            interval = 0
        if interval < 60:
            continue
        if await asyncio.to_thread(_is_room_finished, room, rooms_by_id):
            await asyncio.to_thread(stop_room_health_timers, root, [rid], include_descendants=False)
            continue
        try:
            max_idle_sec = int(os.environ.get("AGUI_ROOM_HEALTH_MAX_IDLE_SEC", "3600") or 3600)
        except (TypeError, ValueError):
            max_idle_sec = 3600
        if max_idle_sec > 0 and str(room.get("status") or "").strip().lower() != "running":
            last_real_activity = max(
                float(room.get("last_speak_at") or 0),
                float(room.get("created_at") or 0),
                float(st_map.get("health_timer_updated_at") or 0),
            )
            if last_real_activity > 0 and (now - last_real_activity) > max_idle_sec:
                await asyncio.to_thread(stop_room_health_timers, root, [rid], include_descendants=False)
                continue
        last_at = float(st_map.get("last_auto_probe_at") or 0)
        if not force and (now - last_at) < interval:
            continue

        def _prep_room_probe(target_rid: str = rid) -> dict[str, dict[str, str]]:
            with _db(root) as con:
                cursors = {
                    r["bot"]: {"status": str(r["status"] or "ok"), "account": str(r["active_account"] or "")}
                    for r in con.execute("SELECT bot, status, active_account FROM member_cursors WHERE room_id = ?", (target_rid,)).fetchall()
                }
            update_room_settings(root, target_rid, settings={"last_auto_probe_at": now})
            return cursors

        before_cursors = await asyncio.to_thread(_prep_room_probe)

        try:
            pf = await preflight_room_members(
                root,
                rid,
                emit_report=False,
                max_web_candidates=2,
                skip_busy_web_bridge=True,
            )
            results = pf.get("results") or {}
            changed_bits: list[str] = []
            for bot, r in results.items():
                prev = before_cursors.get(bot, {})
                new_status = str(r.get("status") or ("ok" if r.get("ok") else "dead"))
                new_acct = str(r.get("account") or "")
                if prev.get("status") != new_status:
                    changed_bits.append(f"`{bot}` 状态 {prev.get('status', '?')}→{new_status}")
                elif r.get("switched_from"):
                    changed_bits.append(f"`{bot}` 自动切号 →`{new_acct}`")
                elif prev.get("account") and new_acct and prev.get("account") != new_acct:
                    changed_bits.append(f"`{bot}` 账号 {prev.get('account')}→{new_acct}")

            if (pf.get("captain_switched") or {}).get("changed"):
                sw = pf["captain_switched"]
                changed_bits.append(f"👑 队长顺位 `{sw.get('old_captain')}`→`{sw.get('new_captain')}`")

            if changed_bits or emit_unchanged:
                alive_bots = pf.get("alive_bots") or []
                dead_bots = pf.get("dead_bots") or []
                lines = [
                    f"⏱️ **定时成员健康巡检触发**（周期 `{interval}s` · 存活 `{len(alive_bots)}` · 熔断 `{len(dead_bots)}`）"
                ]
                for cbit in changed_bits:
                    lines.append(f"- 🔄 变更：{cbit}")
                for b, r in results.items():
                    if r.get("ok"):
                        lines.append(f"- 🟢 `{b}`：`{r.get('account')}` ({r.get('latency_s', 0)}s)")
                    else:
                        lines.append(f"- 🔴 `{b}`：`dead` · {r.get('detail', '不可用')}")
                await asyncio.to_thread(
                    append_message,
                    root, rid, "system", "\n".join(lines),
                    at_targets=alive_bots or room["members"],
                    msg_kind="preflight_report",
                    extra_visual={"kind": "preflight", "results": results, "alive": alive_bots, "dead": dead_bots, "scheduled": True},
                )
            checked.append({"room_id": rid, "changed": bool(changed_bits), "alive": pf.get("alive_bots", []), "dead": pf.get("dead_bots", [])})
        except Exception as exc:
            checked.append({"room_id": rid, "error": str(exc)})
    return {"ok": True, "checked": checked, "ts": now}


async def _invoke_member(
    root: Path,
    room: dict[str, Any],
    bot: str,
    prompt_text: str,
    *,
    msg_kind: str = "chat",
    topic_idx: int = 0,
    speaker_bot: str = "",
    round_no: int = 0,
    reply_to_seq: int = 0,
    root_seq: int = 0,
    stance: str = "",
    at_targets: list[str] | None = None,
    pin_focus_seqs: list[int] | None = None,
    timeout_override: float = 0.0,
    require_at: bool = False,
    at_hint: str = "",
    require_tools: bool = False,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Call a single group member via solo_helper inside shared Project workspace, rotating unhealthy accounts cleanly."""
    _sync_live_room(root, room["room_id"], room)
    with _db(root) as con:
        cur = con.execute(
            "SELECT status, active_account FROM member_cursors WHERE room_id = ? AND bot = ?",
            (room["room_id"], bot),
        ).fetchone()
    if cur and str(cur["status"] or "") == "dead":
        if not _auto_revive_dead_cursors(root, room["room_id"], [bot]):
            return False, None, f"dead: {bot} 已失联熔断，跳过呼叫"

    proj_dir = str(_room_dir(root, room["project_id"]))
    full_prompt = _build_delta_prompt(
        root, room, bot, prompt_text,
        pin_topic_idx=topic_idx,
        pin_root_seq=root_seq,
        pin_focus_seqs=pin_focus_seqs,
    )
    session_id = f"{room['room_id']}_{bot}"
    pref_acct = str(cur["active_account"] or "") if cur else ""
    cands = await asyncio.to_thread(_sync_pick_candidate_accounts, root, bot, preferred=pref_acct)
    if not cands:
        has_rec = _has_pool_recoverable_accounts(root, bot)
        verdict, _ = _record_member_failure(root, room, bot, "账号池无可用健康账号", topic_idx, exhausted_pool=(not has_rec))
        err_msg = append_message(
            root, room["room_id"], bot, f"调用失败: {bot} 账号池无可用健康账号",
            account="", session_id=session_id,
            at_targets=at_targets or [room["captain"]], msg_kind=msg_kind,
            topic_idx=topic_idx, speaker_bot=speaker_bot, round_no=round_no,
            reply_to_seq=reply_to_seq, root_seq=root_seq,
        )
        return False, err_msg, f"{verdict}: no healthy accounts"

    tried_accts: list[str] = []
    last_err = ""
    last_res: dict[str, Any] = {}
    last_acct = cands[0]
    switched_notes: list[str] = []
    t_invoke0 = time.time()

    max_attempts = 1 if bot == "cursor" else max(2, min(6, len(cands)))
    for attempt in range(max_attempts):
        acct = cands[attempt] if attempt < len(cands) else cands[0]
        if acct not in tried_accts:
            tried_accts.append(acct)
        last_acct = acct
        t0 = time.time()
        try:
            chosen_model = _resolve_member_model(room, bot, acct)
            res = await _call_solo_compat(
                root, bot, acct, full_prompt,
                project_id=room["project_id"],
                session_id=session_id,
                cwd_override=proj_dir,
                thread_ts=room["room_id"],
                timeout_override=timeout_override,
                model_override=chosen_model,
                require_tools=require_tools,
            )
            last_res = res
            reply = str(res.get("reply") or "").strip()
            err_fn = getattr(solo_helper, "_looks_like_cli_error_reply", None)
            bad_cli = bool(err_fn(reply)) if callable(err_fn) else False
            ok_reply = bool(res.get("ok")) and bool(reply) and not bad_cli
            if ok_reply:
                lat = round(time.time() - t0, 2)
                is_noise = bcs.is_system_or_adapter_noise(reply) or reply.strip() in {".", "·", "…", "（无文字回复）"}
                at_extra_meta: dict[str, Any] | None = None
                if not is_noise and require_at:
                    cur_ats = [t for t in _parse_at_targets(root, reply, room["members"]) if t != bot]
                    if not cur_ats:
                        fallback_hint = at_hint or " ".join(f"@{t}" for t in (at_targets or []) if t and t != bot) or (
                            "@all" if msg_kind in ("breakdown", "speaker_post", "captain_verdict") else f"@{room['captain'] if room['captain'] != bot else (room.get('vice_captain') or 'all')}"
                        )
                        corr_prompt = (
                            f"【定向 @ 纠偏门禁】你刚才的回复正文中缺少明确的他向 `@`（或误写成了 `@{bot}`）。\n"
                            f"请保持你刚才的核心结论与实证不变，在第一行开头明确写出 `{fallback_hint}`（禁止 `@{bot}`），完整重发回答。\n"
                            f"上轮回答参考：\n{reply[:800]}"
                        )
                        try:
                            res2 = await _call_solo_compat(
                                root, bot, acct, corr_prompt,
                                project_id=room["project_id"],
                                session_id=session_id,
                                cwd_override=proj_dir,
                                thread_ts=room["room_id"],
                                timeout_override=min(180.0, timeout_override) if timeout_override and timeout_override > 0 else 180.0,
                                model_override=chosen_model,
                            )
                            reply2 = str((res2 or {}).get("reply") or "").strip()
                            bad2 = bool(err_fn(reply2)) if callable(err_fn) else False
                            noise2 = (not reply2) or bad2 or bcs.is_system_or_adapter_noise(reply2)
                            if bool((res2 or {}).get("ok")) and not noise2:
                                cur_ats2 = [t for t in _parse_at_targets(root, reply2, room["members"]) if t != bot]
                                if cur_ats2:
                                    orig_clean = re.sub(rf"^\s*@{re.escape(bot)}\b[\s:：,，]*", "", reply, flags=re.I).strip() or reply
                                    markers = [mk for mk in ("理解：", "观点：", "成果：", "补充：", "议题：", "子任务：", "纳入：", "不纳入：", "证据", "否定穷尽") if mk in orig_clean]
                                    keeps_markers = all(mk in reply2 for mk in markers)
                                    if len(reply2) >= max(40, int(len(orig_clean) * 0.85)) and keeps_markers:
                                        reply = reply2
                                    else:
                                        at_prefix = " ".join(f"@{t}" for t in cur_ats2)
                                        reply = f"{at_prefix}\n{orig_clean}"
                                    cur_ats = cur_ats2
                        except (Exception, SystemExit):
                            pass
                    if not cur_ats:
                        at_extra_meta = {"at_missing_in_text": True}
                is_rub = bool(RUBBER_STAMP_RE.match(bcs.first_substantive_line(reply)) and "否定穷尽" not in reply)
                if not is_noise:
                    sw_note = (
                        f"已跳过异常账号({','.join(switched_notes)}) -> 自动切换至 {acct}"
                        if switched_notes else
                        (f"账号 {acct} 正常" if acct and acct != "default" else "")
                    )
                    await asyncio.to_thread(
                        _sync_project_member_ok,
                        root, room["project_id"], room["room_id"], bot,
                        str(res.get("conversation_id") or ""),
                        active_account=acct, probe_detail=sw_note, probe_latency_s=lat,
                    )
                    if is_rub:
                        with _db(root) as con:
                            con.execute("UPDATE member_cursors SET refusal_strikes = refusal_strikes + 1 WHERE room_id = ? AND bot = ?", (room["room_id"], bot))
                else:
                    with _db(root) as con:
                        con.execute(
                            "UPDATE member_cursors SET fail_strikes = fail_strikes + 1, status = 'degraded', last_error = ? WHERE room_id = ? AND bot = ?",
                            ((reply or "empty/noise")[:160], room["room_id"], bot),
                        )
                eff_stance = stance or ("rubber_stamp" if is_rub else "")
                msg = append_message(
                    root, room["room_id"], bot, reply,
                    account=acct, session_id=str(res.get("conversation_id") or session_id),
                    at_targets=at_targets or [room["captain"]], msg_kind=msg_kind,
                    topic_idx=topic_idx, speaker_bot=speaker_bot, round_no=round_no,
                    reply_to_seq=reply_to_seq, root_seq=root_seq, stance=eff_stance,
                    rubber_stamp=is_rub, extra_visual=at_extra_meta,
                )
                return True, msg, ""
            last_err = str(res.get("detail") or reply or "empty/failed")[:240]
            switched_notes.append(acct)
        except (Exception, SystemExit) as exc:
            last_err = str(exc)[:240]
            switched_notes.append(acct)

        low_err = last_err.lower()
        if "content safety" in low_err or "safety filter" in low_err:
            break
        if attempt >= 1 and not _is_account_or_fatal_err(last_err):
            break

    all_tried = bool(tried_accts) and (len(tried_accts) >= len(cands))
    hard_fatal = _is_hard_perm_fatal_err(last_err)
    has_rec_rest = _has_pool_recoverable_accounts(root, bot, exclude=set(tried_accts))
    exhausted = (len(cands) == 0 and not _has_pool_recoverable_accounts(root, bot)) or (all_tried and hard_fatal and not has_rec_rest)
    verdict, _ = _record_member_failure(
        root, room, bot, last_err or "timeout/failed", topic_idx,
        exhausted_pool=exhausted,
        probe_latency_s=round(time.time() - t_invoke0, 2),
    )
    err_msg = append_message(
        root, room["room_id"], bot, (f"调用失败: {last_err}")[:500],
        account=last_acct, session_id=str(last_res.get("conversation_id") or session_id),
        at_targets=at_targets or [room["captain"]], msg_kind=msg_kind,
        topic_idx=topic_idx, speaker_bot=speaker_bot, round_no=round_no,
        reply_to_seq=reply_to_seq, root_seq=root_seq,
    )
    return False, err_msg, f"{verdict}: {last_err}"


def _open_wait_stall(root: Path, room_id: str, initiator: str, targets: list[str], ttl_sec: int = 300) -> str:
    sid = f"stall_{uuid.uuid4().hex[:8]}"
    now = time.time()
    acks = {t: {"state": "pending", "latency_s": 0.0, "msg_seq": 0} for t in targets}
    with _db(root) as con:
        con.execute(
            "INSERT INTO wait_stalls (stall_id, room_id, initiator, at_targets_json, acks_json, created_at, deadline_at, completed) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            (sid, room_id, initiator, json.dumps(targets), json.dumps(acks), now, now + ttl_sec),
        )
    return sid


def _finish_wait_stall(root: Path, stall_id: str, acks: dict[str, Any]) -> None:
    with _db(root) as con:
        con.execute(
            "UPDATE wait_stalls SET acks_json = ?, completed = 1 WHERE stall_id = ?",
            (json.dumps(acks, ensure_ascii=False), stall_id),
        )


def _validate_rebuttal_or_audit(reply: str, target_speaker: str, speech: str, root: Path) -> tuple[list[tuple[str, str]], bool, bool]:
    """Return (valid_hits[(quote, reason)], has_exhaustive_negation, is_rubber_stamp)."""
    first_ln = bcs.first_substantive_line(reply)
    first_clean = re.sub(r"^(?:@[A-Za-z0-9_.\-\u4e00-\u9fff]+\s*)+", "", first_ln).strip()
    clean_body = re.sub(r"@[A-Za-z0-9_.\-\u4e00-\u9fff]+", "", reply or "").strip()
    has_neg_proof = (
        ("否定穷尽" in reply and (bool(EVID_LINE_RE.search(reply or "")) or len(clean_body) >= 120))
        or ("否定不成立" in reply and bool(EVID_LINE_RE.search(reply or "")))
    )
    if (RUBBER_STAMP_RE.match(first_ln) or RUBBER_STAMP_RE.match(first_clean) or RUBBER_STAMP_RE.match(clean_body)) and not has_neg_proof:
        return [], False, True
    if (first_clean.startswith(("没问题", "没有问题", "否定表")) or "否定穷尽" in reply) and has_neg_proof and not REBUT_RE.search(reply or ""):
        return [], True, False
    hits: list[tuple[str, str]] = []
    compact_speech = re.sub(r"\s+", "", speech or "")
    for line in (reply or "").splitlines():
        norm_ln = re.sub(r"^\s*(?:[-*•\d.)]+\s*)?(?:\*\*)?", "", line.strip()).replace("**", "")
        m = REBUT_RE.search(norm_ln)
        if not m:
            continue
        tgt = _canon_bot(root, m.group(1))
        if tgt != target_speaker:
            continue
        quote = m.group(2).strip()
        reason = m.group(3).strip() or ""
        if re.sub(r"\s+", "", quote) not in compact_speech:
            continue
        if not EVID_LINE_RE.search(line) and not EVID_LINE_RE.search(reply):
            continue
        hits.append((quote, reason or "附带实证异议"))
    no_ev = not hits and not EVID_LINE_RE.search(reply or "") and len(clean_body) < 180
    return hits, False, no_ev


def _schedule_repair_subroom(
    root: Path,
    repair_room_id: str,
    *,
    parent_room_id: str,
    failed_bot: str,
    reason: str,
) -> bool:
    """Schedule background repair subroom execution when running inside a live event loop."""
    old = _REPAIR_TASKS.get(repair_room_id)
    if old and not old.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _REPAIR_TASKS[repair_room_id] = loop.create_task(
        run_repair_subroom_workflow(
            root,
            repair_room_id,
            parent_room_id=parent_room_id,
            failed_bot=failed_bot,
            reason=reason,
        )
    )
    return True


_REPAIR_CLI_ORDER: tuple[str, ...] = ("antigravity", "claude", "workbuddy", "cursor")


def _pick_repairman_candidates(root: Path, room: dict[str, Any] | None, target_bot: str) -> list[str]:
    """Pick healthy local CLI agents with real shell/tool execution capability (never stateless :8047 chatgpt or web bots)."""
    avail = set(_available_member_bots(root))
    members = list((room or {}).get("members") or [])
    rid = str((room or {}).get("room_id") or "")
    alive_in_room: set[str] = set()
    if rid and members:
        try:
            alive_bots, _ = _filter_alive_bots(root, rid, members)
            alive_in_room = set(alive_bots)
        except Exception:
            alive_in_room = set(members)
    pool_order = [b for b in _REPAIR_CLI_ORDER if b in avail and b != target_bot]
    # Prioritize alive CLI bots inside the room first, then any other healthy CLI bot in system
    ordered_pool = [b for b in pool_order if b in alive_in_room] + [b for b in pool_order if b not in alive_in_room]
    healthy: list[str] = []
    for b in ordered_pool:
        try:
            if _sync_pick_candidate_accounts(root, b):
                healthy.append(b)
        except Exception:
            continue
    if healthy:
        return healthy
    return ordered_pool[:2] or [next((b for b in members if b != target_bot), (room or {}).get("captain") or "claude")]


def _spawn_repair_subroom(root: Path, room: dict[str, Any], failed_bot: str, reason: str, *, auto_schedule: bool | None = None, force_new: bool = False) -> str:
    with _db(root) as con:
        existing = con.execute(
            "SELECT room_id, status, phase FROM rooms WHERE parent_id = ? AND kind = 'repair' AND title LIKE ? ORDER BY created_at DESC LIMIT 1",
            (room["room_id"], f"%修复 {failed_bot}%"),
        ).fetchone()
    if existing and str(existing["status"] or "") == "running":
        return existing["room_id"]
    if not force_new and existing and str(existing["phase"] or "") != "done":
        rep_id = str(existing["room_id"])
        should_run = AUTO_RUN_REPAIR_BG if auto_schedule is None else bool(auto_schedule)
        if should_run:
            _schedule_repair_subroom(root, rep_id, parent_room_id=room["room_id"], failed_bot=failed_bot, reason=reason)
        return rep_id
    rep_cands = _pick_repairman_candidates(root, room, failed_bot)
    repairman = rep_cands[0]
    rep_members = [repairman]
    sub = create_room(
        root,
        title=f"🔧 修理工旁路：修复 {failed_bot}",
        members=rep_members,
        captain=repairman,
        vice_captain="",
        mode="fast_repair",
        depth_level="low",
        parent_room_id=room["room_id"],
        kind="repair",
        topic_anchor=f"极速修复 {failed_bot} (≤5分钟): {reason}",
    )
    append_message(
        root, sub["room_id"], repairman,
        (
            f"🔧 **极速旁路修理子群已建群启动**（修理队长：`{repairman}` · 单兵模式：`fast_repair` · 硬限时：`{int(REPAIR_TOTAL_BUDGET_SEC)}s / 5分钟内`）\n"
            f"- **故障成员**：`{failed_bot}`\n"
            f"- **故障原因**：`{reason}`\n"
            f"- **所属主群**：`{room['title']}` (`{room['room_id']}`)\n"
            f"- **执行铁律**：禁止多 Bot 深度拉锯讨论；由强能力队长 `{repairman}` 单刀直入定位根因、执行安全恢复、单点真实探活复测并立即输出终报。"
        ),
        at_targets=rep_members,
        msg_kind="repair_brief",
    )
    append_message(
        root, room["room_id"], "system",
        f"🔧 已自动派生极速旁路修理子群 `{sub['title']}`（ID: `{sub['room_id']}` · 强力修理队长 `{repairman}` · `fast_repair` ≤5分钟单兵排查修复 `{failed_bot}`），主群议程继续不中断。",
        at_targets=[repairman],
        msg_kind="repair_notice",
        extra_visual={
            "kind": "repair_link",
            "repair_room_id": sub["room_id"],
            "repair_captain": repairman,
            "members": rep_members,
            "mode": "fast_repair",
            "budget_sec": int(REPAIR_TOTAL_BUDGET_SEC),
            "failed_bot": failed_bot,
            "reason": reason,
        },
    )
    should_run = AUTO_RUN_REPAIR_BG if auto_schedule is None else bool(auto_schedule)
    if should_run:
        _schedule_repair_subroom(
            root, sub["room_id"],
            parent_room_id=room["room_id"],
            failed_bot=failed_bot,
            reason=reason,
        )
    return sub["room_id"]


def _split_topics_from_text(text: str) -> list[str]:
    out: list[str] = []
    pre_lines: list[str] = []
    for raw_ln in (text or "").splitlines():
        chunks = re.split(r"(?=(?:[-*•\d.)、]+\s*)?(?:\*\*)?(?:议题|子任务)\s*(?:\d+\s*)?[:：])", raw_ln)
        for ch in chunks:
            ch_s = ch.strip()
            if ch_s:
                pre_lines.append(ch_s)
    for ln in pre_lines:
        clean_ln = re.sub(r"^\*\*(.+?)\*\*$", r"\1", ln.strip()).strip()
        m = ITEM_LINE_RE.match(clean_ln)
        if not m:
            continue
        item = m.group(1).strip()
        item = re.sub(r"^(?:\*\*|__)+|(?:\*\*|__)+$", "", item).strip()
        if not item or re.fullmatch(r"[\s*_`~\-•—.。:：、|（）()\[\]]+", item):
            continue
        if len(item) < 2:
            continue
        if item not in out:
            out.append(item)
    return out


def _is_failed_msg_text(text: str) -> bool:
    txt = str(text or "").strip()
    low_t = txt.lower()
    return (
        not txt
        or txt.startswith("调用失败:")
        or low_t in ("无响应", "(无响应)", "no response", "timeout")
        or '"type":"turn.failed"' in low_t
    )


def _update_message_meta(
    root: Path,
    seq: int,
    *,
    stance: str | None = None,
    at_targets: list[str] | None = None,
    evidence_valid: bool | None = None,
    rubber_stamp: bool | None = None,
    resolution_status: str | None = None,
    resolved_by: str | None = None,
) -> None:
    if not seq:
        return
    sets: list[str] = []
    vals: list[Any] = []
    if stance is not None:
        sets.append("stance = ?")
        vals.append(stance)
    if at_targets is not None:
        sets.append("at_targets_json = ?")
        vals.append(json.dumps(list(dict.fromkeys(at_targets)), ensure_ascii=False))
    if evidence_valid is not None:
        sets.append("evidence_valid = ?")
        vals.append(1 if evidence_valid else 0)
    if rubber_stamp is not None:
        sets.append("rubber_stamp = ?")
        vals.append(1 if rubber_stamp else 0)
    if resolution_status is not None:
        sets.append("resolution_status = ?")
        vals.append(resolution_status)
    if resolved_by is not None:
        sets.append("resolved_by = ?")
        vals.append(resolved_by)
        sets.append("resolved_at = ?")
        vals.append(time.time())
    if not sets:
        return
    vals.append(int(seq))
    with _db(root) as con:
        con.execute(f"UPDATE messages SET {', '.join(sets)} WHERE seq = ?", vals)


def _insert_interaction_event(
    root: Path,
    *,
    room_id: str,
    topic_idx: int,
    round_no: int,
    msg_seq: int,
    from_bot: str,
    to_bot: str,
    reply_to_seq: int,
    root_seq: int,
    category: str,
    stance: str,
    quote_text: str = "",
    detail_text: str = "",
    evidence_valid: bool = True,
    resolution: str = "pending",
) -> int:
    with _db(root) as con:
        cur = con.execute(
            """
            INSERT INTO interaction_events
            (room_id, topic_idx, round_no, msg_seq, from_bot, to_bot, reply_to_seq, root_seq,
             category, stance, quote_text, detail_text, evidence_valid, resolution, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id, int(topic_idx or 0), int(round_no or 0), int(msg_seq or 0),
                from_bot, to_bot, int(reply_to_seq or 0), int(root_seq or 0),
                category, stance, quote_text[:300], detail_text[:500],
                1 if evidence_valid else 0, resolution, time.time(),
            ),
        )
        return int(cur.lastrowid)


_NON_REBUT_COMPOUND_RE = re.compile(
    r"错误[码处理捕获日志提示信息类型页面栈恢复忽略返回状态]|否定不成立|未打穿|否定穷尽|并未否定|无否定|未否定"
)


def _parse_stance_entries(
    root: Path,
    text: str,
    *,
    from_bot: str,
    members: list[str],
    fallback_to: str = "",
    msg_kind: str = "chat",
    source_texts: dict[str, str] | None = None,
    explicit_rubber: bool = False,
    explicit_ats: list[str] | None = None,
) -> tuple[list[dict[str, Any]], bool, str]:
    """Parse peer message into structured stance entries shared by live logging and legacy backfill."""
    src_map = source_texts or {}
    has_ev = bool(EVID_LINE_RE.search(text))
    first_ln = bcs.first_substantive_line(text)
    first_clean = re.sub(r"^(?:@[A-Za-z0-9_.\-\u4e00-\u9fff]+\s*)+", "", first_ln).strip()
    clean_body = re.sub(r"@[A-Za-z0-9_.\-\u4e00-\u9fff]+", "", text).strip()
    has_neg_proof = (
        ("否定穷尽" in text and (has_ev or len(clean_body) >= 80))
        or ("否定不成立" in text and (has_ev or "打不穿" in text or len(clean_body) >= 40))
        or ("打不穿" in text and "否定成立" not in text)
    )
    is_rub = bool(explicit_rubber) or bool(
        (RUBBER_STAMP_RE.match(first_ln) or RUBBER_STAMP_RE.match(first_clean) or RUBBER_STAMP_RE.match(clean_body))
        and not has_neg_proof
    )

    rebut_cat = "audit_rebut" if msg_kind == "collab_audit" else "peer_rebut"
    affirm_cat = "audit_affirm" if msg_kind == "collab_audit" else "peer_affirm"
    suggest_cat = "audit_suggest" if msg_kind == "collab_audit" else "peer_suggest"

    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        norm_ln = re.sub(r"^\s*(?:[-*•\d.)]+\s*)?(?:\*\*)?", "", line.strip()).replace("**", "")
        if not norm_ln:
            continue
        m_rb = REBUT_RE.search(norm_ln)
        if m_rb:
            tgt = _canon_bot(root, m_rb.group(1)) or fallback_to
            if tgt and tgt != from_bot and tgt in members:
                q = m_rb.group(2).strip()
                rsn = m_rb.group(3).strip() or "附带实证异议"
                tgt_speech = src_map.get(tgt, "")
                ev_ok = (has_ev or bool(EVID_LINE_RE.search(norm_ln))) and (not tgt_speech or re.sub(r"\s+", "", q) in re.sub(r"\s+", "", tgt_speech))
                entries.append({
                    "to_bot": tgt,
                    "category": rebut_cat,
                    "stance": "rebut",
                    "quote_text": q,
                    "detail_text": rsn,
                    "evidence_valid": ev_ok or (msg_kind == "peer_hearing"),
                    "resolution": "pending",
                })
                continue

        m_rbl = REBUT_LOOSE_RE.search(norm_ln)
        if m_rbl:
            tgt = _canon_bot(root, m_rbl.group(1)) or fallback_to
            if tgt and tgt != from_bot and tgt in members:
                rsn = m_rbl.group(2).strip()
                entries.append({
                    "to_bot": tgt,
                    "category": rebut_cat,
                    "stance": "rebut",
                    "quote_text": "",
                    "detail_text": rsn,
                    "evidence_valid": has_ev or len(rsn) >= 12,
                    "resolution": "pending",
                })
                continue

        m_sg = SUGGEST_RE.search(norm_ln)
        if m_sg:
            tgt = _canon_bot(root, m_sg.group(1) or "") or fallback_to
            if tgt and tgt != from_bot and tgt in members:
                det = m_sg.group(2).strip()
                entries.append({
                    "to_bot": tgt,
                    "category": suggest_cat,
                    "stance": "suggest",
                    "quote_text": "",
                    "detail_text": det,
                    "evidence_valid": has_ev or len(det) >= 8,
                    "resolution": "pending",
                })
                continue

        m_af = AFFIRM_RE.search(norm_ln)
        if m_af and not is_rub:
            tgt = _canon_bot(root, m_af.group(1) or "") or fallback_to
            if tgt and tgt != from_bot and tgt in members:
                det = (m_af.group(2) or norm_ln).strip()
                entries.append({
                    "to_bot": tgt,
                    "category": affirm_cat,
                    "stance": "affirm",
                    "quote_text": "",
                    "detail_text": det,
                    "evidence_valid": has_ev or has_neg_proof or len(clean_body) >= 20,
                    "resolution": "no_action_needed",
                })

    if not entries:
        parsed_ats = [t for t in _parse_at_targets(root, text, members) if t in members and t != from_bot]
        extra_ats = [t for t in (explicit_ats or []) if t in members and t != from_bot]
        tgts = parsed_ats or extra_ats or ([fallback_to] if fallback_to and fallback_to in members and fallback_to != from_bot else [])
        text_for_neg = _NON_REBUT_COMPOUND_RE.sub("", text)
        if is_rub:
            stance_val, cat_val, res_val = "rubber_stamp", "rubber_stamp", "no_action_needed"
        elif any(k in text_for_neg for k in ("否定成立", "反驳", "不赞同", "否定", "强烈反对", "反对该", "反对", "有问题", "漏掉", "存在错误", "逻辑错误", "论证错误", "有误")):
            stance_val, cat_val, res_val = "rebut", rebut_cat, "pending"
        elif any(k in text for k in ("建议", "补充", "完善", "可以加上", "优化")):
            stance_val, cat_val, res_val = "suggest", suggest_cat, "pending"
        else:
            stance_val, cat_val, res_val = "affirm", affirm_cat, "no_action_needed"
        ev_valid = (not is_rub) and (has_ev or has_neg_proof or len(clean_body) >= 20)
        for tgt in tgts:
            entries.append({
                "to_bot": tgt,
                "category": cat_val,
                "stance": stance_val,
                "quote_text": "",
                "detail_text": text[:320],
                "evidence_valid": ev_valid,
                "resolution": res_val,
            })
        return entries, is_rub, stance_val

    pending_entries = [e for e in entries if e["resolution"] == "pending"]
    if pending_entries:
        overall = "rebut" if any(e["stance"] == "rebut" for e in pending_entries) else "suggest"
    elif is_rub:
        overall = "rubber_stamp"
    else:
        overall = "affirm"
    return entries, is_rub, overall


def _record_interaction_events(
    root: Path,
    room: dict[str, Any],
    msg: dict[str, Any],
    *,
    default_to_bot: str = "",
    source_texts: dict[str, str] | None = None,
    source_seqs: dict[str, int] | None = None,
    mode_hint: str = "",
) -> dict[str, Any]:
    """Parse a member's utterance into structured from->to interaction_events and return summary info."""
    room_id = room["room_id"]
    from_bot = str(msg.get("sender_bot") or "")
    text = str(msg.get("text") or "").strip()
    msg_seq = int(msg.get("seq") or 0)
    topic_idx = int(msg.get("topic_idx") or 0)
    round_no = int(msg.get("round_no") or 0)
    root_seq = int(msg.get("root_seq") or 0)
    reply_to_seq = int(msg.get("reply_to_seq") or 0)
    msg_kind = str(msg.get("msg_kind") or "chat")
    if not from_bot or from_bot in ("human", "system") or _is_failed_msg_text(text):
        return {"event_ids": [], "pending_ids": [], "stance": "", "at_targets": msg.get("at_targets") or []}

    cap = room["captain"]
    members = list(room.get("members") or [])
    fallback_to = default_to_bot or str(msg.get("speaker_bot") or "") or cap
    seq_map = source_seqs or {}
    event_ids: list[int] = []
    pending_ids: list[int] = []
    found_targets: list[str] = []

    if msg_kind == "supplement":
        sup_cat = "task_supplement" if (mode_hint == "collab" or room.get("mode") == "collab") else "topic_supplement"
        extras = _split_topics_from_text(text)
        if extras:
            for item in extras:
                eid = _insert_interaction_event(
                    root, room_id=room_id, topic_idx=topic_idx, round_no=round_no, msg_seq=msg_seq,
                    from_bot=from_bot, to_bot=cap, reply_to_seq=reply_to_seq, root_seq=root_seq,
                    category=sup_cat, stance="supplement", detail_text=item, evidence_valid=True, resolution="pending",
                )
                event_ids.append(eid)
                pending_ids.append(eid)
            _update_message_meta(root, msg_seq, stance="supplement", at_targets=[cap], resolution_status="pending")
            return {"event_ids": event_ids, "pending_ids": pending_ids, "stance": "supplement", "at_targets": [cap]}

    entries, is_rub, stance_val = _parse_stance_entries(
        root, text,
        from_bot=from_bot,
        members=members,
        fallback_to=fallback_to,
        msg_kind=msg_kind,
        source_texts=source_texts,
        explicit_ats=msg.get("at_targets") or [],
    )
    for ent in entries:
        tgt = ent["to_bot"]
        eid = _insert_interaction_event(
            root, room_id=room_id, topic_idx=topic_idx, round_no=round_no, msg_seq=msg_seq,
            from_bot=from_bot, to_bot=tgt, reply_to_seq=seq_map.get(tgt, reply_to_seq), root_seq=root_seq,
            category=ent["category"], stance=ent["stance"], quote_text=ent["quote_text"],
            detail_text=ent["detail_text"], evidence_valid=ent["evidence_valid"], resolution=ent["resolution"],
        )
        event_ids.append(eid)
        if ent["resolution"] == "pending":
            pending_ids.append(eid)
        found_targets.append(tgt)

    final_ats = list(dict.fromkeys([t for t in found_targets if t] + [t for t in (msg.get("at_targets") or []) if t]))
    _update_message_meta(
        root, msg_seq,
        stance=stance_val,
        at_targets=final_ats,
        evidence_valid=(not is_rub),
        rubber_stamp=is_rub,
        resolution_status="pending" if pending_ids else ("no_action_needed" if stance_val in ("affirm", "rubber_stamp") else ""),
    )
    return {"event_ids": event_ids, "pending_ids": pending_ids, "stance": stance_val, "at_targets": final_ats}


def _apply_closing_resolutions(
    root: Path,
    room_id: str,
    closer_bot: str,
    closing_text: str,
    closing_seq: int,
    event_ids: list[int],
) -> dict[str, list[dict[str, Any]]]:
    """Update pending interaction_events & messages with accepted/rejected decisions from closer_bot."""
    if not event_ids:
        return {"accepted": [], "rejected": []}
    decisions: dict[str, bool] = {}
    for ln in (closing_text or "").splitlines():
        for dm in CLOSE_RE.finditer(ln.replace("**", "")):
            act_word, tgt_raw = dm.group(1), dm.group(2)
            tgt_c = _canon_bot(root, tgt_raw)
            if tgt_c:
                decisions[tgt_c] = act_word in ("接受", "采纳", "同意修正")

    has_global_accept = any(w in (closing_text or "") for w in ("接受", "采纳", "同意修正")) and not any(
        w in (closing_text or "") for w in ("不接受", "不采纳", "拒绝")
    )
    accepted_items: list[dict[str, Any]] = []
    rejected_items: list[dict[str, Any]] = []
    now = time.time()
    ph = ",".join("?" for _ in event_ids)
    with _db(root) as con:
        rows = con.execute(
            f"SELECT * FROM interaction_events WHERE room_id = ? AND id IN ({ph}) AND resolution = 'pending'",
            (room_id, *event_ids),
        ).fetchall()
        for r in rows:
            src = str(r["from_bot"])
            if src in decisions:
                ok_acc = decisions[src]
            elif has_global_accept:
                ok_acc = True
            else:
                ok_acc = False
            new_res = "accepted" if ok_acc else "rejected"
            con.execute(
                "UPDATE interaction_events SET resolution = ?, resolved_by = ?, resolved_msg_seq = ?, resolved_at = ? WHERE id = ?",
                (new_res, closer_bot, int(closing_seq or 0), now, r["id"]),
            )
            if int(r["msg_seq"] or 0) > 0:
                con.execute(
                    "UPDATE messages SET resolution_status = ?, resolved_by = ?, resolved_at = ? WHERE seq = ? AND resolution_status IN ('', 'pending')",
                    (new_res, closer_bot, now, r["msg_seq"]),
                )
            item = dict(r)
            item["resolution"] = new_res
            (accepted_items if ok_acc else rejected_items).append(item)
    return {"accepted": accepted_items, "rejected": rejected_items}


async def _run_peer_hearing_wave(
    root: Path,
    room: dict[str, Any],
    *,
    source_msgs: list[dict[str, Any]],
    root_seq: int,
    topic_idx: int = 0,
    round_no: int = 1,
    phase_label: str = "全群听后思考",
    msg_kind: str = "peer_hearing",
) -> tuple[list[dict[str, Any]], list[int]]:
    """Broadcast every valid source message to every other alive member and capture active @speaker replies."""
    valid_sources = [m for m in source_msgs if m and m.get("sender_bot") != "system" and not _is_failed_msg_text(m.get("text", ""))]
    if not valid_sources:
        return [], []
    alive_members, _ = _filter_alive_bots(root, room["room_id"], list(room.get("members") or []))
    src_texts = {str(m["sender_bot"]): str(m.get("text") or "") for m in valid_sources}
    src_seqs = {str(m["sender_bot"]): int(m.get("seq") or 0) for m in valid_sources}
    wave_msgs: list[dict[str, Any]] = []
    pending_ids: list[int] = []

    async def _hear_one(bot: str) -> None:
        unheard = [m for m in valid_sources if m["sender_bot"] != bot]
        if not unheard:
            return
        digest = "\n".join(
            f"- [#{m['seq']}] @{m['sender_bot']}: {str(m.get('text') or '')[:900]}"
            for m in unheard
        )
        default_tgt = str(unheard[-1]["sender_bot"])
        prompt = (
            f"【{phase_label} · 第 {round_no} 轮】全群已听到以下成员的完整发言：\n{digest}\n\n"
            "请对照上方置顶的「原始议题/发起人原文锚点」与「你自己的初始独立思考锚点」（防被后续回复覆盖），"
            "逐一或对关键发言人做出明确独立判断并主动 `@` 发言人本人：\n"
            f"- 肯定：`肯定 @{default_tgt}：<你独立核验后的赞同理由>`\n"
            f"- 否定：`反驳 @{default_tgt}：「对方原话」；不赞同，因为…；证据：<文件:行号或命令/依据>`\n"
            f"- 补充/建议：`建议 @{default_tgt}：<具体补充或修改建议>`"
        )
        ok_h, hm, _ = await _invoke_member(
            root, room, bot, prompt,
            msg_kind=msg_kind,
            topic_idx=topic_idx,
            speaker_bot=default_tgt,
            round_no=round_no,
            reply_to_seq=int(unheard[-1]["seq"]),
            root_seq=root_seq,
            at_targets=list(dict.fromkeys(str(m["sender_bot"]) for m in unheard)),
            pin_focus_seqs=[int(m["seq"]) for m in unheard],
            require_at=True,
            at_hint=f"@{default_tgt}",
        )
        if ok_h and hm:
            wave_msgs.append(hm)
            info = _record_interaction_events(
                root, room, hm,
                default_to_bot=default_tgt,
                source_texts=src_texts,
                source_seqs=src_seqs,
            )
            pending_ids.extend(info["pending_ids"])

    await asyncio.gather(*(_hear_one(b) for b in alive_members))
    return wave_msgs, pending_ids


async def _run_target_closings(
    root: Path,
    room: dict[str, Any],
    *,
    event_ids: list[int],
    root_seq: int = 0,
    topic_idx: int = 0,
    round_no: int = 1,
    msg_kind: str = "speaker_closing",
) -> list[dict[str, Any]]:
    """Let each @'d speaker respond Accept/Reject to every pending rebuttal/suggestion aimed at them."""
    if not event_ids:
        return []
    ph = ",".join("?" for _ in event_ids)
    with _db(root) as con:
        rows = con.execute(
            f"SELECT * FROM interaction_events WHERE room_id = ? AND id IN ({ph}) AND resolution = 'pending' ORDER BY id ASC",
            (room["room_id"], *event_ids),
        ).fetchall()
    if not rows:
        return []
    alive_set = set(_filter_alive_bots(root, room["room_id"], list(room.get("members") or []))[0])
    by_target: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        tb = str(r["to_bot"] or "")
        if tb and tb in alive_set and tb not in ("human", "system"):
            by_target.setdefault(tb, []).append(dict(r))
    if not by_target:
        return []

    closing_msgs: list[dict[str, Any]] = []
    cap = room["captain"]

    async def _close_for(target_bot: str, items: list[dict[str, Any]]) -> None:
        proposers = list(dict.fromkeys(str(it["from_bot"]) for it in items if it.get("from_bot")))
        rows_txt = "\n".join(
            f"- [#{it['msg_seq']}] @{it['from_bot']} ({it['category']}): "
            + (f"「{it['quote_text']}」" if it.get("quote_text") else "")
            + str(it.get("detail_text") or "")[:240]
            for it in items
        )
        ok_cl, cl_msg, _ = await _invoke_member(
            root, room, target_bot,
            f"【仅被 @ 发言人可关闭 · 接受/拒绝回应】以下成员针对你的发言提出了实证反驳或建议（全群均已听到）：\n{rows_txt}\n"
            "请逐条回复：`接受 @提出者：<修正说明>` 或 `不接受 @提出者：<理由>`。",
            msg_kind=msg_kind,
            topic_idx=topic_idx,
            speaker_bot=target_bot,
            round_no=round_no,
            reply_to_seq=int(items[-1]["msg_seq"] or 0),
            root_seq=root_seq,
            stance="closing",
            at_targets=list(dict.fromkeys(proposers + ([cap] if cap != target_bot else []))),
            pin_focus_seqs=[int(it["msg_seq"]) for it in items if int(it.get("msg_seq") or 0) > 0],
            require_at=True,
            at_hint=" ".join(f"@{p}" for p in proposers) or f"@{cap}",
        )
        if ok_cl and cl_msg:
            closing_msgs.append(cl_msg)
            _apply_closing_resolutions(
                root, room["room_id"], target_bot, cl_msg["text"], cl_msg["seq"], [int(it["id"]) for it in items],
            )

    await asyncio.gather(*(_close_for(tb, items) for tb, items in by_target.items()))
    return closing_msgs


_DELEGATION_HINT_RE = re.compile(r"(?:征求补充|请补充|分工|派活|拆解|请各位|各自回复|请立即|补齐)")


async def _dispatch_mentioned_members(
    root: Path,
    room: dict[str, Any],
    initiator_bot: str,
    reply_text: str,
    *,
    depth: int = 0,
    max_hops: int = 2,
    root_seq: int = 0,
) -> dict[str, Any] | None:
    """Parse @mentions in captain_only mode, open Wait Stall, wake alive peers, and return packet to Captain."""
    if depth >= max_hops or not (reply_text or "").strip():
        return None
    cap, members, _ = _sync_live_room(root, room["room_id"], room)
    raw_targets = _parse_at_targets(root, reply_text, members)
    if not raw_targets:
        return None
    if raw_targets == ["all"]:
        if depth > 0 or not _DELEGATION_HINT_RE.search(reply_text):
            return None
        cand_targets = [m for m in members if m != initiator_bot]
    else:
        cand_targets = [t for t in raw_targets if t in members and t != initiator_bot]
    if not cand_targets:
        return None

    targets, dead_skipped = _filter_alive_bots(root, room["room_id"], cand_targets)
    if dead_skipped:
        append_message(
            root, room["room_id"], "system",
            f"⚠️ **纯 Web 总线拦截**：已自动跳过已失联(`dead`)成员 `{'、'.join(dead_skipped)}`。",
            msg_kind="health_alert",
        )
    if not targets:
        return {"ok": False, "stall_id": "", "acks": {}, "dead_skipped": dead_skipped}

    stall_id = _open_wait_stall(root, room["room_id"], initiator_bot, targets)
    acks: dict[str, Any] = {}

    async def _wake_peer(bot: str) -> None:
        bt0 = time.time()
        wake_prompt = (
            f"【🎫 纯 Web 总线实盘呼叫】`@{initiator_bot}` 在上一条发言中点名调用了你。\n"
            f"请务必针对你的分工任务或被追问点给出可核验的实质输出；第一行请直接 `@{initiator_bot}`。"
        )
        ok, msg, err = await _invoke_member(
            root, room, bot, wake_prompt,
            msg_kind="chat", at_targets=[initiator_bot, cap], root_seq=root_seq,
            require_at=True, at_hint=f"@{initiator_bot}",
        )
        if ok and msg:
            _record_interaction_events(root, room, msg, default_to_bot=initiator_bot)
        acks[bot] = {
            "state": "replied" if ok else "dropped",
            "latency_s": round(time.time() - bt0, 2),
            "msg_seq": msg["seq"] if msg else 0,
            "error": err,
        }

    try:
        await asyncio.gather(*(_wake_peer(b) for b in targets))
    finally:
        _finish_wait_stall(root, stall_id, acks)

    cap_live, _, _ = _sync_live_room(root, room["room_id"], room)
    replied_targets = [t for t in targets if acks.get(t, {}).get("state") == "replied"]
    if replied_targets or dead_skipped:
        summary_lines = [
            f"- `{b}`: {acks.get(b, {}).get('state', 'dropped')} (seq={acks.get(b, {}).get('msg_seq', 0)}, {acks.get(b, {}).get('latency_s', 0)}s)"
            for b in targets
        ]
        ok_v, v_msg, _ = await _invoke_member(
            root, room, cap_live,
            "🎫 @all 被点名成员卡座收口完成：\n"
            + "\n".join(summary_lines)
            + "\n请由你作为队长汇总各自实质成果，给出纳入/不纳入结论与最终答复；如仅剩个别存活成员需追问，可精准 `@成员名`。",
            msg_kind="captain_verdict", at_targets=replied_targets or [cap_live], root_seq=root_seq,
        )
        if ok_v and v_msg and depth + 1 < max_hops:
            await _dispatch_mentioned_members(root, room, cap_live, v_msg["text"], depth=depth + 1, max_hops=max_hops, root_seq=root_seq)

    return {"ok": True, "stall_id": stall_id, "acks": acks, "dead_skipped": dead_skipped}


async def run_casual_turn_with_stall(root: Path, room_id: str, user_text: str, explicit_targets: list[str] | None = None) -> dict[str, Any]:
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    settings = _normalize_room_settings(room.get("settings") or {})
    listen_mode = settings["listen_mode"]
    hear_max_rounds = int(settings["hear_max_rounds"])

    # Locate the latest human message seq as the initiator root anchor
    msgs_existing = detail.get("messages") or []
    latest_human_seq = next((int(m["seq"]) for m in reversed(msgs_existing) if m.get("msg_kind") == "human"), 0)

    targets = explicit_targets if explicit_targets is not None else _parse_at_targets(root, user_text, room["members"])
    if not targets or targets == ["all"]:
        cand_targets = list(room["members"])
    else:
        cand_targets = [t for t in targets if t in room["members"]] or list(room["members"])

    live_targets, dead_skipped = _filter_alive_bots(root, room_id, cand_targets)
    if dead_skipped:
        append_message(
            root, room_id, "system",
            f"⚠️ 已跳过失联(`dead`)成员 `{'、'.join(dead_skipped)}`，禁止等待其回复。",
            msg_kind="health_alert",
        )
    if not live_targets:
        cap_live = room["captain"]
        alive_all, _ = _filter_alive_bots(root, room_id, room["members"])
        live_targets = [cap_live] if cap_live in alive_all else (alive_all[:1] or [cap_live])

    stall_id = _open_wait_stall(root, room_id, "human", live_targets)
    t0 = time.time()
    acks: dict[str, Any] = {}
    wave0_msgs: list[dict[str, Any]] = []
    replied_msgs: dict[str, str] = {}

    async def _call_one(bot: str):
        bt0 = time.time()
        casual_at = "human" if bot == room["captain"] else room["captain"]
        ok, msg, err = await _invoke_member(
            root, room, bot, f"{user_text}\n（规则提醒：第一行请先用纯文本 `@{casual_at}` 回应，禁止 `@{bot}` 自艾特）",
            msg_kind="chat",
            at_targets=["human", room["captain"]],
            reply_to_seq=latest_human_seq,
            root_seq=latest_human_seq,
            require_at=True,
            at_hint=f"@{casual_at}",
        )
        acks[bot] = {
            "state": "replied" if ok else "dropped",
            "latency_s": round(time.time() - bt0, 2),
            "msg_seq": msg["seq"] if msg else 0,
            "error": err,
        }
        if ok and msg:
            replied_msgs[bot] = str(msg.get("text") or "")
            wave0_msgs.append(msg)
            # Lock each member's Wave-0 reply as their independent anchor for this root_seq
            _save_thought_anchor(
                root, room_id, topic_idx=0, root_seq=latest_human_seq,
                bot=bot, anchor_text=msg["text"], anchor_seq=msg["seq"],
            )

    try:
        await asyncio.gather(*(_call_one(b) for b in live_targets))
    finally:
        _finish_wait_stall(root, stall_id, acks)

    hearing_waves: list[dict[str, Any]] = []
    cascade = None

    if listen_mode == "all_hear_all" and wave0_msgs:
        current_sources = list(wave0_msgs)
        seen_wave_seqs = {int(m["seq"]) for m in current_sources}
        for wave_i in range(1, hear_max_rounds + 1):
            w_msgs, pending_ids = await _run_peer_hearing_wave(
                root, room,
                source_msgs=current_sources,
                root_seq=latest_human_seq,
                topic_idx=0,
                round_no=wave_i,
                phase_label="全员订阅 · 听后思考与主动@",
                msg_kind="peer_hearing",
            )
            c_msgs = await _run_target_closings(
                root, room,
                event_ids=pending_ids,
                root_seq=latest_human_seq,
                topic_idx=0,
                round_no=wave_i,
                msg_kind="speaker_closing",
            )
            hearing_waves.append({
                "wave": wave_i,
                "replies": len(w_msgs),
                "pending_rebuttals_or_suggestions": len(pending_ids),
                "closings": len(c_msgs),
            })
            if not pending_ids or not c_msgs:
                break
            next_sources: list[dict[str, Any]] = []
            for m in w_msgs + c_msgs:
                ms = int(m.get("seq") or 0)
                if ms and ms not in seen_wave_seqs:
                    seen_wave_seqs.add(ms)
                    next_sources.append(m)
            if not next_sources:
                break
            current_sources = next_sources

    cap, _, _ = _sync_live_room(root, room_id, room)
    if len(live_targets) > 1 or cap not in live_targets or hearing_waves:
        summary_lines = [f"- {b}: {acks.get(b, {}).get('state', 'dropped')} (seq={acks.get(b, {}).get('msg_seq', 0)}, {acks.get(b, {}).get('latency_s', 0)}s)" for b in live_targets]
        ok_v, v_msg, _ = await _invoke_member(
            root, room, cap,
            "🎫 @all 卡座全员已收齐：\n" + "\n".join(summary_lines)
            + (
                "\n（全员听后互评与接受/拒绝回应已完成。请作为队长给出**最终汇总汇报与最终结论**："
                "1) 首句给最终定案结论；2) 汇总被采纳的建议/修正与被拒绝的异议；3) 给出可执行下一步。）"
                if hearing_waves else
                "\n请你作为队长研判各成员答复是否有冲突/漏洞；如有疑问请点名 `@成员` 追问，无误则给出当前卡座汇总结论。"
            ),
            msg_kind="captain_verdict", at_targets=["human", *live_targets], root_seq=latest_human_seq,
        )
        if listen_mode == "captain_only" and ok_v and v_msg:
            cascade = await _dispatch_mentioned_members(root, room, cap, v_msg["text"], depth=0, max_hops=2, root_seq=latest_human_seq)
    elif listen_mode == "captain_only" and cap in replied_msgs:
        cascade = await _dispatch_mentioned_members(root, room, cap, replied_msgs[cap], depth=0, max_hops=2, root_seq=latest_human_seq)

    is_team_turn = bool(
        len(live_targets) >= 2
        or targets == ["all"]
        or re.search(r"@(?:all|所有人|全体|全员)\b", user_text or "", re.I)
    )
    await _maybe_auto_retrospective_async(root, room_id, is_team_turn=is_team_turn)
    return {
        "ok": True,
        "stall_id": stall_id,
        "listen_mode": listen_mode,
        "elapsed_s": round(time.time() - t0, 2),
        "acks": acks,
        "hearing_waves": hearing_waves,
        "cascade": cascade,
        "dead_skipped": dead_skipped,
    }


def _topic_scope_room_ids(root: Path, room_id: str) -> list[str]:
    """Return [room_id] plus direct child topic/subtask subrooms ('sub') for unified aggregation (excluding repair/retro/report)."""
    scope = [room_id]
    with _db(root) as con:
        rows = con.execute(
            "SELECT room_id FROM rooms WHERE parent_id = ? AND kind = 'sub' ORDER BY created_at ASC",
            (room_id,),
        ).fetchall()
    for r in rows:
        rid = str(r["room_id"] or "")
        if rid and rid not in scope:
            scope.append(rid)
    return scope


def _compute_room_interaction_stats(
    root: Path,
    room_id: str,
    members: list[str],
    captain: str = "",
    mode: str = "debate",
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build per-bot, pairwise (from->to), and per-topic/speech response statistics (aggregating topic sub-rooms)."""
    scope_ids = _topic_scope_room_ids(root, room_id)
    ph = ",".join("?" for _ in scope_ids)
    with _db(root) as con:
        ev_rows = con.execute(
            f"SELECT * FROM interaction_events WHERE room_id IN ({ph}) ORDER BY id ASC",
            tuple(scope_ids),
        ).fetchall()
        all_rows = con.execute(
            f"SELECT seq, sender_bot, at_targets_json, msg_kind, topic_idx, speaker_bot, round_no, reply_to_seq, root_seq, text, rubber_stamp, resolution_status FROM messages WHERE room_id IN ({ph}) ORDER BY seq ASC",
            tuple(scope_ids),
        ).fetchall()

    msg_rows = [r for r in all_rows if r["sender_bot"] not in ("human", "system")]
    topic_labels: dict[int, str] = {}
    seq_brief: dict[int, str] = {}
    for ar in all_rows:
        aseq = int(ar["seq"] or 0)
        amk = str(ar["msg_kind"] or "")
        atxt = str(ar["text"] or "").strip()
        atidx = int(ar["topic_idx"] or 0)
        first_ln = bcs.first_substantive_line(atxt) if atxt else ""
        if aseq > 0 and first_ln:
            seq_brief[aseq] = f"#{aseq} {ar['sender_bot']}: {first_ln[:28]}"
        if amk in ("breakdown", "finalized") and atxt:
            items = _split_topics_from_text(atxt)
            for idx_i, item_t in enumerate(items, 1):
                topic_labels[idx_i] = f"议题{idx_i}: {item_t[:36]}"
        elif amk == "collab_assign" and atxt:
            c_idx = 0
            for ln in atxt.splitlines():
                s_ln = ln.strip()
                if s_ln.startswith("- ") and ("：" in s_ln or ":" in s_ln):
                    c_idx += 1
                    topic_labels[c_idx] = f"任务{c_idx}: {s_ln[2:38]}"
        elif atidx > 0 and atidx not in topic_labels and first_ln:
            topic_labels[atidx] = f"议题{atidx}: {first_ln[:34]}"

    covered_seqs = {int(r["msg_seq"] or 0) for r in ev_rows if int(r["msg_seq"] or 0) > 0}
    synthetic_events: list[dict[str, Any]] = [dict(r) for r in ev_rows]

    # Backfill legacy / un-logged messages (e.g. rooms created prior to interaction_events) so pairwise & topic stats always appear
    closing_rows = [
        m for m in msg_rows
        if m["msg_kind"] in ("speaker_closing", "collab_closing") or CLOSE_RE.search(str(m["text"] or ""))
    ]
    inclusion_rows = [m for m in msg_rows if m["msg_kind"] == "inclusion"]
    cap_name = captain or (members[0] if members else "")

    for m in msg_rows:
        seq = int(m["seq"] or 0)
        if seq in covered_seqs:
            continue
        fb = str(m["sender_bot"] or "")
        mk = str(m["msg_kind"] or "chat")
        txt = str(m["text"] or "").strip()
        if not fb or _is_failed_msg_text(txt):
            continue
        if mk in (
            "private_understanding", "signoff", "final_report", "honesty_gate",
            "retrospective", "retro_host", "retro_reflection", "repair_brief", "repair_resolved",
            "breakdown", "finalized", "collab_assign", "subroom_spawn", "topic_digest",
        ):
            continue
        if mk in ("speaker_closing", "collab_closing", "inclusion"):
            continue

        tidx = int(m["topic_idx"] or 0)
        rseq = int(m["reply_to_seq"] or 0)
        rtseq = int(m["root_seq"] or 0)
        sp_bot = str(m["speaker_bot"] or "")
        if mk == "supplement":
            sup_cat = "task_supplement" if mode == "collab" else "topic_supplement"
            extras = _split_topics_from_text(txt) or [txt[:120]]
            for item in extras:
                res_s = "pending"
                for inc in inclusion_rows:
                    if int(inc["seq"] or 0) > seq:
                        itxt = str(inc["text"] or "")
                        is_rej = any((item[:10] in ln or item in ln) and "不纳入" in ln for ln in itxt.splitlines())
                        is_acc = (not is_rej) and (item[:10] in itxt or ("纳入" in itxt and "不纳入" not in itxt))
                        if is_rej or is_acc:
                            res_s = "rejected" if is_rej else "accepted"
                            break
                synthetic_events.append({
                    "from_bot": fb, "to_bot": cap_name or fb, "category": sup_cat, "stance": "supplement",
                    "resolution": res_s, "topic_idx": tidx, "reply_to_seq": rseq, "root_seq": rtseq,
                })
            continue

        # Peer rebuttal, peer hearing, collab audit, chat, captain verdict (and explicit-@ debate_turn/collab_work)
        explicit_ats = [t for t in _parse_at_targets(root, txt, members) if t != "all" and t != fb and t in members]
        stored_ats = [t for t in json.loads(m["at_targets_json"] or "[]") if t not in ("all", "human", "system", fb) and t in members]
        has_peer_speaker = bool(sp_bot and sp_bot != fb and sp_bot in members)
        if mk in ("debate_turn", "collab_work") and not explicit_ats and not stored_ats and not has_peer_speaker:
            continue
        if mk == "debate_turn" and CLOSE_RE.search(txt) and not (
            REBUT_RE.search(txt) or REBUT_LOOSE_RE.search(txt) or SUGGEST_RE.search(txt) or AFFIRM_RE.search(txt)
        ):
            continue

        fallback_tgt = sp_bot if has_peer_speaker else (cap_name if cap_name and cap_name != fb else "")
        parsed_entries, _, _ = _parse_stance_entries(
            root, txt,
            from_bot=fb,
            members=members,
            fallback_to=fallback_tgt,
            msg_kind=mk,
            explicit_rubber=bool(m["rubber_stamp"]),
            explicit_ats=stored_ats,
        )
        for ent in parsed_entries:
            tgt = ent["to_bot"]
            res_s = ent["resolution"]
            if res_s == "pending":
                for cl in closing_rows:
                    if int(cl["seq"] or 0) > seq and str(cl["sender_bot"]) == tgt and (tidx == 0 or int(cl["topic_idx"] or 0) == 0 or int(cl["topic_idx"] or 0) == tidx):
                        cl_txt = str(cl["text"] or "")
                        decided_val = None
                        for cl_ln in cl_txt.splitlines():
                            for dm in CLOSE_RE.finditer(cl_ln.replace("**", "")):
                                if _canon_bot(root, dm.group(2)) == fb:
                                    decided_val = "accepted" if dm.group(1) in ("接受", "采纳", "同意修正") else "rejected"
                        if decided_val:
                            res_s = decided_val
                            break
                        if cl["msg_kind"] in ("speaker_closing", "collab_closing") and "接受" in cl_txt and "不接受" not in cl_txt:
                            res_s = "accepted"
                            break
            synthetic_events.append({
                "from_bot": fb, "to_bot": tgt, "category": ent["category"], "stance": ent["stance"],
                "resolution": res_s, "topic_idx": tidx, "reply_to_seq": rseq, "root_seq": rtseq,
            })

    per_bot: dict[str, dict[str, Any]] = {}
    topic_agg: dict[tuple[str, str, int, str], dict[str, Any]] = {}

    def _ensure_bot(b: str) -> dict[str, Any]:
        if b not in per_bot:
            per_bot[b] = {
                "peer_interactions_sent": {},
                "peer_interactions_detail": {},
                "pairwise_rows": [],
                "supplements": {
                    "topic_proposed": 0, "topic_accepted": 0, "topic_rejected": 0,
                    "task_proposed": 0, "task_accepted": 0, "task_rejected": 0,
                },
                "thought_replies": {
                    "total": 0, "affirm": 0, "rebut": 0, "suggest": 0,
                    "rubber_stamps": 0, "active_at_count": 0,
                },
                "adoption_stats": {
                    "as_proposer": {"accepted": 0, "rejected": 0, "denied_process": 0, "pending": 0, "accept_rate": 0.0},
                    "as_target": {"received_rebuts": 0, "accepted_fixes": 0, "rejected_fixes": 0},
                },
            }
        return per_bot[b]

    for m in members:
        _ensure_bot(m)

    for r in synthetic_events:
        fb = str(r["from_bot"] or "")
        tb = str(r["to_bot"] or "")
        cat = str(r["category"] or "")
        st = str(r["stance"] or "")
        res = str(r["resolution"] or "pending")
        if not fb or not tb:
            continue

        f_stat = _ensure_bot(fb)
        t_stat = _ensure_bot(tb)

        f_stat["peer_interactions_sent"][tb] = int(f_stat["peer_interactions_sent"].get(tb, 0)) + 1
        det = f_stat["peer_interactions_detail"].setdefault(tb, {
            "total": 0, "affirm": 0, "rebut": 0, "suggest": 0,
            "topic_supplement": 0, "task_supplement": 0, "rubber_stamp": 0,
            "accepted": 0, "rejected": 0, "denied_process": 0, "pending": 0,
        })
        det["total"] += 1

        tidx = int(r.get("topic_idx") or 0)
        ref_seq = int(r.get("reply_to_seq") or r.get("root_seq") or 0)
        t_label = topic_labels.get(tidx) or (f"议题/任务{tidx}" if tidx > 0 else (seq_brief.get(ref_seq) or "主群讨论"))
        t_row = topic_agg.setdefault((fb, tb, tidx, t_label), {
            "from": fb, "to": tb, "topic_idx": tidx, "topic_label": t_label,
            "total": 0, "affirm": 0, "rebut": 0, "suggest": 0,
            "supplement": 0, "rubber_stamp": 0,
            "accepted": 0, "rejected": 0, "denied_process": 0, "pending": 0,
        })
        t_row["total"] += 1

        if cat == "topic_supplement":
            det["topic_supplement"] += 1
            t_row["supplement"] += 1
            f_stat["supplements"]["topic_proposed"] += 1
            if res == "accepted":
                f_stat["supplements"]["topic_accepted"] += 1
            elif res == "rejected":
                f_stat["supplements"]["topic_rejected"] += 1
        elif cat == "task_supplement":
            det["task_supplement"] += 1
            t_row["supplement"] += 1
            f_stat["supplements"]["task_proposed"] += 1
            if res == "accepted":
                f_stat["supplements"]["task_accepted"] += 1
            elif res == "rejected":
                f_stat["supplements"]["task_rejected"] += 1
        elif cat == "rubber_stamp" or st == "rubber_stamp":
            det["rubber_stamp"] += 1
            t_row["rubber_stamp"] += 1
            f_stat["thought_replies"]["total"] += 1
            f_stat["thought_replies"]["rubber_stamps"] += 1
        else:
            f_stat["thought_replies"]["total"] += 1
            if tb not in ("human", "system", "all"):
                f_stat["thought_replies"]["active_at_count"] += 1
            if st == "rebut" or cat in ("peer_rebut", "audit_rebut"):
                det["rebut"] += 1
                t_row["rebut"] += 1
                f_stat["thought_replies"]["rebut"] += 1
                t_stat["adoption_stats"]["as_target"]["received_rebuts"] += 1
            elif st == "suggest" or cat in ("peer_suggest", "audit_suggest"):
                det["suggest"] += 1
                t_row["suggest"] += 1
                f_stat["thought_replies"]["suggest"] += 1
                t_stat["adoption_stats"]["as_target"]["received_rebuts"] += 1
            else:
                det["affirm"] += 1
                t_row["affirm"] += 1
                f_stat["thought_replies"]["affirm"] += 1

        if res in ("accepted", "rejected", "denied_process", "pending"):
            det[res] += 1
            t_row[res] += 1
            if cat in ("topic_supplement", "task_supplement", "peer_rebut", "peer_suggest", "audit_rebut", "audit_suggest"):
                f_stat["adoption_stats"]["as_proposer"][res] += 1
                if cat in ("peer_rebut", "peer_suggest", "audit_rebut", "audit_suggest"):
                    if res == "accepted":
                        t_stat["adoption_stats"]["as_target"]["accepted_fixes"] += 1
                    elif res == "rejected":
                        t_stat["adoption_stats"]["as_target"]["rejected_fixes"] += 1

    matrix: list[dict[str, Any]] = []
    all_bots_order = list(dict.fromkeys(list(members) + list(per_bot.keys())))
    for b, st_obj in per_bot.items():
        ap = st_obj["adoption_stats"]["as_proposer"]
        decided = ap["accepted"] + ap["rejected"] + ap["denied_process"]
        ap["accept_rate"] = round((ap["accepted"] / decided) * 100, 1) if decided > 0 else 0.0
        for tb in all_bots_order:
            if tb == b and tb not in st_obj["peer_interactions_detail"]:
                continue
            det = st_obj["peer_interactions_detail"].get(tb) or {
                "total": 0, "affirm": 0, "rebut": 0, "suggest": 0,
                "topic_supplement": 0, "task_supplement": 0, "rubber_stamp": 0,
                "accepted": 0, "rejected": 0, "denied_process": 0, "pending": 0,
            }
            row_entry = {"from": b, "to": tb, **det}
            st_obj["pairwise_rows"].append(row_entry)
            if det["total"] > 0:
                matrix.append(row_entry)
    topic_matrix = sorted(topic_agg.values(), key=lambda x: (x["topic_idx"], x["from"], x["to"]))
    return per_bot, matrix, topic_matrix


def _ensure_retro_subroom(root: Path, room_id: str) -> dict[str, Any]:
    """Ensure a dedicated Captain-hosted retrospective child sub-room exists under non-retro rooms."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    if room.get("kind") == "retro":
        return room
    with _db(root) as con:
        existing = con.execute(
            "SELECT * FROM rooms WHERE parent_id = ? AND kind = 'retro' ORDER BY created_at DESC LIMIT 1",
            (room_id,),
        ).fetchone()
        max_seq_row = con.execute("SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE room_id = ?", (room_id,)).fetchone()
        max_seq = int(max_seq_row["s"] or 0) if max_seq_row else 0
        if existing:
            ret_room = _row_to_room(existing)
            con.execute(
                "UPDATE rooms SET captain = ?, vice_captain = ?, members_json = ?, inherit_upto_seq = ?, updated_at = ? WHERE room_id = ?",
                (
                    room["captain"],
                    room.get("vice_captain") or "",
                    json.dumps(room["members"], ensure_ascii=False),
                    max(int(ret_room.get("inherit_upto_seq") or 0), max_seq),
                    time.time(),
                    ret_room["room_id"],
                ),
            )
            for b in room["members"]:
                con.execute(
                    "INSERT OR IGNORE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                    (ret_room["room_id"], b),
                )
            refreshed = con.execute("SELECT * FROM rooms WHERE room_id = ?", (ret_room["room_id"],)).fetchone()
            return _row_to_room(refreshed) if refreshed else ret_room

    ret_title = f"🎓 复盘会议 · {room['title']}"
    return create_room(
        root,
        title=ret_title[:80],
        members=list(room["members"]),
        captain=room["captain"],
        vice_captain=str(room.get("vice_captain") or ""),
        mode=str(room.get("mode") or "debate"),
        depth_level=str(room.get("depth_level") or "high"),
        listen_mode=str(room.get("listen_mode") or DEFAULT_LISTEN_MODE),
        hear_max_rounds=int(room.get("hear_max_rounds") or DEFAULT_HEAR_MAX_ROUNDS),
        parent_room_id=room_id,
        kind="retro",
        topic_anchor=f"复盘会议负责人：队长 {room['captain']} · 原群 {room['title']}",
    )


def _parse_reflection_response(text: str, *, is_failed: bool = False, is_dead: bool = False) -> dict[str, str]:
    """Classify member self-reflection acknowledgement and experience-summary endorsement."""
    raw = (text or "").strip()
    if is_dead and not raw:
        return {
            "reflection_status": "absent",
            "reflection_text": "成员已失联(dead)，未参加本场复盘自省",
            "endorsement_status": "absent",
            "endorsement_text": "未参会确认经验总结",
        }
    if is_failed or _is_failed_msg_text(raw):
        return {
            "reflection_status": "absent",
            "reflection_text": "复盘响应失败/超时，未完成问题自省",
            "endorsement_status": "absent",
            "endorsement_text": "未完成经验总结确认",
        }
    if not raw:
        return {
            "reflection_status": "pending",
            "reflection_text": "",
            "endorsement_status": "pending",
            "endorsement_text": "",
        }

    ref_line = ""
    end_line = ""
    for ln in raw.splitlines():
        s = ln.strip().replace("**", "")
        if not s:
            continue
        if ("问题反省" in s or "自省" in s or "问题认领" in s) and not ref_line:
            ref_line = s
        elif ("经验总结" in s or "经验认可" in s or "SKILL" in s.upper()) and not end_line:
            end_line = s

    ref_probe = ref_line or raw
    if re.search(r"不认可(?:自身问题|问题)|否认(?:问题|不足)|没有(?:任何)?问题", ref_probe):
        ref_status = "rejected"
    elif re.search(r"部分认可|部分承认|附条件", ref_probe):
        ref_status = "partial"
    elif re.search(r"认可自身问题|认可问题|认可不足|问题反省与认可[:：]\s*认可|承认.*?(?:问题|不足|漏洞|疏忽|失误)|接受批评|深刻反省|检讨.*?(?:问题|不足)|已反省", ref_probe):
        ref_status = "acknowledged"
    elif any(k in ref_probe for k in ("反省", "反思", "改进", "整改", "补齐", "问题", "不足")) and "不认可" not in ref_probe:
        ref_status = "acknowledged" if ("认可" in ref_probe or "同意" in ref_probe or "✅" in raw) else "partial"
    else:
        ref_status = "partial"

    end_probe = end_line or raw
    if re.search(r"不认可(?:经验|总结|规则)|反对(?:经验|总结)", end_probe):
        end_status = "rejected"
    elif re.search(r"附条件认可|补充修订", end_probe):
        end_status = "conditional"
    elif re.search(r"认可经验总结|经验总结认可[:：]\s*认可|认可.*?(?:经验|总结|SKILL|规则)|确认.*?(?:经验|总结|SKILL|规则)|同意.*?(?:经验|总结)", end_probe) or (
        "✅" in raw and ("经验" in raw or "总结" in raw or "SKILL" in raw.upper() or "复盘" in raw)
    ):
        end_status = "endorsed"
    elif "认可" in end_probe and "不认可" not in end_probe:
        end_status = "endorsed"
    else:
        end_status = "pending"

    clean_ref = re.sub(r"^(?:\d+[.)、]\s*)?(?:问题反省与认可|问题反省|自省)\s*[:：]\s*", "", ref_line or bcs.first_substantive_line(raw)).strip()[:220]
    clean_end = re.sub(r"^(?:\d+[.)、]\s*)?(?:经验总结认可|经验总结|经验认可)\s*[:：]\s*", "", end_line or ("✅ 确认写入 SKILL 并执行" if end_status == "endorsed" else raw[:120])).strip()[:200]
    return {
        "reflection_status": ref_status,
        "reflection_text": clean_ref,
        "endorsement_status": end_status,
        "endorsement_text": clean_end,
    }


_REFLECTION_STATUS_ZH = {
    "acknowledged": "✅ 已反省并认可问题",
    "partial": "⚠ 部分认可/待深化",
    "rejected": "❌ 否认/不认可问题",
    "absent": "🚫 未参会/失败",
    "pending": "⏳ 待成员自省",
}
_ENDORSEMENT_STATUS_ZH = {
    "endorsed": "✅ 已认可经验总结",
    "conditional": "⚠ 附条件认可",
    "rejected": "❌ 不认可经验总结",
    "absent": "🚫 未确认/失败",
    "pending": "⏳ 待认可确认",
}


def _save_retrospective_record(
    root: Path,
    target_room_id: str,
    *,
    scorecard: dict[str, Any],
    distilled: dict[str, str],
    ledger_path: str,
    host_captain: str,
    retro_room_id: str,
    report_obj: dict[str, Any],
) -> None:
    now = time.time()
    with _db(root) as con:
        con.execute(
            """
            INSERT OR REPLACE INTO retrospectives
            (room_id, scorecard_json, distilled_skills_json, ledger_path, host_captain, retro_room_id, report_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                target_room_id,
                json.dumps(scorecard, ensure_ascii=False),
                json.dumps(distilled, ensure_ascii=False),
                ledger_path,
                host_captain,
                retro_room_id,
                json.dumps(report_obj, ensure_ascii=False),
                now,
            ),
        )


def _build_retrospective_report_markdown(
    *,
    room: dict[str, Any],
    cap: str,
    vice: str,
    retro_room_id: str,
    scorecard: dict[str, Any],
    interaction_matrix: list[dict[str, Any]],
    topic_response_matrix: list[dict[str, Any]],
    reflection_summary: dict[str, Any],
    distilled: dict[str, str],
) -> str:
    ack_n = reflection_summary.get("acknowledged_count", 0)
    end_n = reflection_summary.get("endorsed_count", 0)
    tot_n = reflection_summary.get("total_members", len(scorecard))
    sub_hint = f" · 复盘子群：`{retro_room_id}`" if retro_room_id else ""
    lines_out = [
        f"🎓 **【队长 `{cap}` 主持并负责】群聊复盘总结大会与统计报表**（群聊：`{room['title']}` `{room['room_id']}`{sub_hint}）",
        f"- **会议负责人/主持人**：👑 队长 `{cap}`" + (f"（法定顺位副队长：`{vice}`）" if vice else ""),
        f"- **自省与认可状态**：相关成员已反省并认可自身问题 **{ack_n}/{tot_n}** 位 · 已认可经验总结 **{end_n}/{tot_n}** 位",
        "",
        "### 表 1 · 成员个人发言统计与自省/经验认可汇总报表",
        "| 成员 | 得分(评级) | 发言(有效/总/失败/空赞) | 补充(议题/任务) | 思考回复(总·肯/驳/建/主动@) | 提出采纳/拒绝(率) | 被评(受/拒) | 核验签字 | 自省并认可问题 | 认可经验总结 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for b, sc in scorecard.items():
        tr = sc["thought_replies"]
        ap = sc["adoption_stats"]["as_proposer"]
        tgt = sc["adoption_stats"]["as_target"]
        sup = sc["supplements"]
        ref_zh = _REFLECTION_STATUS_ZH.get(sc.get("reflection_status") or "pending", "⏳ 待自省")
        end_zh = _ENDORSEMENT_STATUS_ZH.get(sc.get("endorsement_status") or "pending", "⏳ 待确认")
        lines_out.append(
            f"| `{b}` | {sc['score']} ({sc['verdict']}) | {sc['substantive_replies']}/{sc['total_replies']} (败{sc['failed_replies']}/空{sc['rubber_stamps']}) | "
            f"议题{sup['topic_proposed']}(纳{sup['topic_accepted']}/拒{sup['topic_rejected']}) · 任务{sup['task_proposed']}(纳{sup['task_accepted']}/拒{sup['task_rejected']}) | "
            f"{tr['total']} (肯{tr['affirm']}/驳{tr['rebut']}/建{tr['suggest']}/@{tr['active_at_count']}) | "
            f"{ap['accepted']}/{ap['rejected']}/留{ap['denied_process']} ({ap['accept_rate']}%) | "
            f"{tgt['received_rebuts']}(受{tgt['accepted_fixes']}/拒{tgt['rejected_fixes']}) | "
            f"{'✅' if sc['signed'] else '❌'} | {ref_zh} | {end_zh} |"
        )

    if topic_response_matrix:
        lines_out.extend([
            "",
            "### 表 2 · 对谁的议题/发言做出回应统计表（按议题 + 面向对象）",
            "| 发言成员 | 面向对象 | 所属议题 / 回应对象 | 总回应 | 👍 肯定 | ⚡ 否定/反驳 | 💡 建议 | ➕ 补充 | ✅ 采纳 | ❌ 拒绝 | ⚖️ 留存 |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for tr_row in topic_response_matrix[:48]:
            lbl = str(tr_row.get("topic_label") or "主群讨论").replace("|", "/")
            lines_out.append(
                f"| `{tr_row['from']}` | `@{tr_row['to']}` | {lbl} | {tr_row['total']} | {tr_row['affirm']} | {tr_row['rebut']} | "
                f"{tr_row['suggest']} | {tr_row['supplement']} | {tr_row['accepted']} | {tr_row['rejected']} | {tr_row['denied_process']} |"
            )

    lines_out.extend([
        "",
        "### 表 3 · 团队成员对每位成员发言的互评明细（谁 → 对谁）",
        "| 发言成员 | 面向对象 | 总回复 | 肯定 | 否定/反驳 | 建议 | 补充(议题/任务) | 采纳 | 拒绝 | 过程留存 | 空赞 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for b, sc in scorecard.items():
        for pr in (sc.get("pairwise_rows") or []):
            sup_cnt = int(pr.get("topic_supplement") or 0) + int(pr.get("task_supplement") or 0)
            lines_out.append(
                f"| `{b}` | `@{pr['to']}` | {pr['total']} | {pr['affirm']} | {pr['rebut']} | {pr['suggest']} | {sup_cnt} | {pr['accepted']} | {pr['rejected']} | {pr['denied_process']} | {pr['rubber_stamp']} |"
            )

    lines_out.extend(["", "### 表 4 · 相关人员复盘自省、经验总结认可记录与 Skill 归档"])
    for b, sc in scorecard.items():
        ref_zh = _REFLECTION_STATUS_ZH.get(sc.get("reflection_status") or "pending", "⏳ 待自省")
        end_zh = _ENDORSEMENT_STATUS_ZH.get(sc.get("endorsement_status") or "pending", "⏳ 待确认")
        ref_q = sc.get("reflection_text") or sc.get("comment") or "尚无成员自省原文"
        end_q = sc.get("endorsement_text") or "尚无成员经验认可表态"
        lines_out.append(
            f"- `{b}`：**{ref_zh}**（{ref_q}）｜**{end_zh}**（{end_q}）｜Skill：`{distilled.get(b, '-')}`"
        )
    return "\n".join(lines_out)


def generate_room_retrospective(
    root: Path,
    room_id: str,
    *,
    finalized_items: list[str] | None = None,
    sign_acks: dict[str, Any] | None = None,
    ledger_lines: list[str] | None = None,
    reflection_acks: dict[str, dict[str, str]] | None = None,
    emit_message: bool = True,
    mark_done: bool = False,
    create_subroom: bool = False,
) -> dict[str, Any]:
    """Score every room member with full topic/pairwise/reflection stats, persist report, and distill SKILL.md."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    cap = room["captain"]
    vice = str(room.get("vice_captain") or "")
    members = list(room["members"])
    mode = str(room.get("mode") or "debate")
    room_kind = str(room.get("kind") or "main")
    ledger_mode = "retro" if (room_kind == "report" or mode == "report") else mode
    ledger_path = root / "workspace" / f"WEB_{ledger_mode.upper()}_{room_id}.md"

    ret_room: dict[str, Any] | None = None
    if create_subroom and room.get("kind") != "retro":
        ret_room = _ensure_retro_subroom(root, room_id)
    elif room.get("kind") != "retro":
        with _db(root) as con:
            existing_ret = con.execute(
                "SELECT * FROM rooms WHERE parent_id = ? AND kind = 'retro' ORDER BY created_at DESC LIMIT 1",
                (room_id,),
            ).fetchone()
        if existing_ret:
            ret_room = _row_to_room(existing_ret)
    retro_room_id = ret_room["room_id"] if ret_room else (room_id if room.get("kind") == "retro" else "")

    scope_ids = _topic_scope_room_ids(root, room_id)
    ph_scope = ",".join("?" for _ in scope_ids)
    with _db(root) as con:
        all_rows = con.execute(
            f"SELECT sender_bot, msg_kind, evidence_valid, rubber_stamp, text FROM messages WHERE room_id IN ({ph_scope}) AND sender_bot NOT IN ('human','system') ORDER BY seq ASC",
            tuple(scope_ids),
        ).fetchall()
        cursor_rows = {
            r["bot"]: dict(r)
            for r in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (room_id,)).fetchall()
        }
        # Collect any existing retro_reflection messages from this room or its retro sub-room
        ref_rooms = [room_id] + ([retro_room_id] if retro_room_id and retro_room_id != room_id else [])
        ph = ",".join("?" for _ in ref_rooms)
        stored_ref_rows = con.execute(
            f"SELECT sender_bot, text FROM messages WHERE room_id IN ({ph}) AND msg_kind = 'retro_reflection' ORDER BY seq ASC",
            tuple(ref_rooms),
        ).fetchall()

    by_bot: dict[str, list[sqlite3.Row]] = {}
    for r in all_rows:
        sb = str(r["sender_bot"] or "")
        by_bot.setdefault(sb, []).append(r)
        if sb and sb not in members:
            members.append(sb)

    stored_ref_map: dict[str, dict[str, str]] = {}
    for rr in stored_ref_rows:
        rb = str(rr["sender_bot"] or "")
        if rb:
            stored_ref_map[rb] = _parse_reflection_response(str(rr["text"] or ""))

    per_bot_stats, interaction_matrix, topic_response_matrix = _compute_room_interaction_stats(
        root, room_id, members, captain=cap, mode=mode,
    )
    scorecard: dict[str, Any] = {}
    distilled: dict[str, str] = {}
    skill_contents: dict[str, str] = {}
    has_sign_phase = sign_acks is not None or any(r["msg_kind"] == "signoff" for r in all_rows)
    mirror_home_skills = root.resolve() == Path("/home/ubuntu/ai-group-chat")

    for b in members:
        msgs_b = by_bot.get(b, [])
        total_n = len(msgs_b)
        failed_n = 0
        rs_n = 0
        ev_rebuts = 0
        signed = bool((sign_acks or {}).get(b, {}).get("state") == "signed")
        for x in msgs_b:
            txt = str(x["text"] or "").strip()
            if _is_failed_msg_text(txt):
                failed_n += 1
                continue
            if int(x["rubber_stamp"] or 0) == 1 or RUBBER_STAMP_RE.match(bcs.first_substantive_line(txt)):
                rs_n += 1
            if (int(x["evidence_valid"] or 0) == 1 and x["msg_kind"] in ("peer_rebuttal", "collab_audit", "peer_hearing")) or EVID_LINE_RE.search(txt):
                ev_rebuts += 1
            if x["msg_kind"] == "signoff" and "签字" in txt and "核验" in txt:
                signed = True

        ist = per_bot_stats.get(b) or {}
        sup_s = ist.get("supplements") or {}
        tr_s = ist.get("thought_replies") or {}
        ap_s = (ist.get("adoption_stats") or {}).get("as_proposer") or {}
        tgt_s = (ist.get("adoption_stats") or {}).get("as_target") or {}

        substantive_n = max(0, total_n - failed_n)
        c_row = cursor_rows.get(b) or {}
        c_status = str(c_row.get("status") or "ok")
        accepted_cnt = int(ap_s.get("accepted") or 0)
        if substantive_n == 0:
            score = 15 if (failed_n > 0 or c_status == "dead") else 20
        else:
            raw_score = (
                72
                + min(18, ev_rebuts * 6)
                + min(10, accepted_cnt * 4)
                + (10 if signed else (-8 if has_sign_phase else 0))
                - rs_n * 15
                - failed_n * 16
            )
            if c_status == "dead":
                raw_score -= 15
            score = max(15, min(100, raw_score))
        verdict = "PASS" if score >= 75 else ("WARN" if score >= 55 else "NEEDS_FIX")

        notes: list[str] = []
        if substantive_n == 0:
            notes.append(f"无有效实质交付（失败/无响应 {failed_n} 次，状态 {c_status}）")
        if failed_n > 0 and substantive_n > 0:
            notes.append(f"出现 {failed_n} 次超时/无响应失败")
        if rs_n > 0:
            notes.append(f"敷衍/无否定穷尽空赞 {rs_n} 次")
        if ev_rebuts > 0:
            notes.append(f"有效实证/反驳引用 {ev_rebuts} 次")
        elif b != cap and substantive_n > 0:
            notes.append("缺少带路径:行号/命令的实证反驳")
        if accepted_cnt > 0 or int(ap_s.get("rejected") or 0) > 0:
            notes.append(f"补充/反驳被采纳 {accepted_cnt} 次、被拒 {int(ap_s.get('rejected') or 0)} 次")
        if signed:
            notes.append("已完成带核验签字")
        summary_comment = "；".join(notes) if notes else "正常参与群聊响应"

        ref_info = (reflection_acks or {}).get(b) or stored_ref_map.get(b) or _parse_reflection_response("", is_dead=(c_status == "dead"))
        ref_status = str(ref_info.get("reflection_status") or ("absent" if c_status == "dead" else "pending"))
        end_status = str(ref_info.get("endorsement_status") or ("absent" if c_status == "dead" else "pending"))
        ref_text = str(ref_info.get("reflection_text") or "")
        end_text = str(ref_info.get("endorsement_text") or "")

        scorecard[b] = {
            "total_replies": total_n,
            "substantive_replies": substantive_n,
            "failed_replies": failed_n,
            "rubber_stamps": rs_n,
            "valid_evidence_rebuttals": ev_rebuts,
            "signed": signed,
            "status": c_status,
            "score": score,
            "verdict": verdict,
            "comment": summary_comment,
            "reflection_status": ref_status,
            "reflection_text": ref_text,
            "endorsement_status": end_status,
            "endorsement_text": end_text,
            "peer_interactions_sent": ist.get("peer_interactions_sent") or {},
            "peer_interactions_detail": ist.get("peer_interactions_detail") or {},
            "pairwise_rows": ist.get("pairwise_rows") or [],
            "supplements": sup_s,
            "thought_replies": tr_s,
            "adoption_stats": ist.get("adoption_stats") or {},
        }

        sent_pairs = ", ".join(f"->{k}:{v}" for k, v in (ist.get("peer_interactions_sent") or {}).items()) or "无"
        lesson_lines = [
            "---",
            f"name: eval-{b}",
            f"description: Automated Retrospective & Verifier skill lessons for {b} inside AI Group Chat.",
            "---",
            f"# {b} 复盘强化规则（最近更新：{time.strftime('%Y-%m-%d %H:%M')} · 复盘负责人：队长 {cap} · 来源群聊：{room['title']} `{room_id}`）",
            "",
            f"- 最新 Verifier 评分：**{score}/100 ({verdict})** · 有效交付 `{substantive_n}/{total_n}` · 实证反驳 `{ev_rebuts}` 次 · 空赞 `{rs_n}` 次 · 失败 `{failed_n}` 次 · 核验签字：`{'✅' if signed else '❌'}`",
            f"- 复盘自省与认可：**{_REFLECTION_STATUS_ZH.get(ref_status, ref_status)}**（{ref_text or '待成员自省'}）｜经验认可：**{_ENDORSEMENT_STATUS_ZH.get(end_status, end_status)}**（{end_text or '待确认'}）",
            f"- 定向互动 (`from->to`)：{sent_pairs}",
            f"- 补充贡献：议题补充 `{sup_s.get('topic_proposed', 0)}`（纳入 `{sup_s.get('topic_accepted', 0)}` / 拒绝 `{sup_s.get('topic_rejected', 0)}`）· 任务补充 `{sup_s.get('task_proposed', 0)}`（纳入 `{sup_s.get('task_accepted', 0)}` / 拒绝 `{sup_s.get('task_rejected', 0)}`）",
            f"- 听后思考回复：总计 `{tr_s.get('total', 0)}`（肯定 `{tr_s.get('affirm', 0)}` / 反驳 `{tr_s.get('rebut', 0)}` / 建议 `{tr_s.get('suggest', 0)}` / 主动`@` `{tr_s.get('active_at_count', 0)}`）",
            f"- 采纳与被评议：提出被采纳 `{ap_s.get('accepted', 0)}` / 被拒 `{ap_s.get('rejected', 0)}` / 过程留存 `{ap_s.get('denied_process', 0)}`（采纳率 `{ap_s.get('accept_rate', 0.0)}%`）；作为发言人收到反驳 `{tgt_s.get('received_rebuts', 0)}` / 接受修正 `{tgt_s.get('accepted_fixes', 0)}` / 拒绝 `{tgt_s.get('rejected_fixes', 0)}`",
            f"- 复盘评语：{summary_comment}",
        ]
        if substantive_n == 0 or failed_n > 0:
            lesson_lines.append(f"- 🔴 **可用性与超时红线**：本场出现 `{failed_n}` 次 `无响应/调用失败`（状态 `{c_status}`）；下次被 `@` 或开团前必须保持登录态活跃。")
        if rs_n > 0:
            lesson_lines.append(f"- 🔴 **严禁空回**：本场出现 {rs_n} 次无否定穷尽说明的空赞；收到他人观点时必须对照初始独立思考与原始议题锚点，给出实证反驳或核验肯定。")
        if ev_rebuts == 0 and b != cap:
            lesson_lines.append("- 🟡 **实证强化**：跟贴/审核/建言需引用对方发言原文 + 精准 `文件:行号` / 命令输出，不得仅写概括性建议。")
        if has_sign_phase and not signed:
            lesson_lines.append("- 🔴 **履约补齐**：任务终了签字务必同时写 `✅ 签字` 与 `核验：<证据>`。")
        if score >= 85 and substantive_n > 0:
            lesson_lines.append("- 🟢 **保持优势**：实证引用清晰、按规则主动 `@` 发言人沟通，继续作为核心审核基准。")

        skill_md = "\n".join(lesson_lines) + "\n"
        skill_path = root / "team" / "skills" / f"eval-{b}" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_md, encoding="utf-8")
        distilled[b] = str(skill_path.relative_to(root))
        skill_contents[b] = skill_md
        if mirror_home_skills:
            try:
                home_skill = Path.home() / ".agents" / "skills" / f"eval-{b}" / "SKILL.md"
                home_skill.parent.mkdir(parents=True, exist_ok=True)
                home_skill.write_text(skill_md, encoding="utf-8")
            except OSError:
                pass

    ack_bots = [b for b, sc in scorecard.items() if sc["reflection_status"] == "acknowledged"]
    unack_bots = [b for b, sc in scorecard.items() if sc["reflection_status"] != "acknowledged"]
    end_bots = [b for b, sc in scorecard.items() if sc["endorsement_status"] == "endorsed"]
    unend_bots = [b for b, sc in scorecard.items() if sc["endorsement_status"] != "endorsed"]
    reflection_summary = {
        "host_captain": cap,
        "vice_captain": vice,
        "total_members": len(scorecard),
        "acknowledged_count": len(ack_bots),
        "endorsed_count": len(end_bots),
        "acknowledged_bots": ack_bots,
        "unacknowledged_bots": unack_bots,
        "endorsed_bots": end_bots,
        "unendorsed_bots": unend_bots,
    }

    report_markdown = _build_retrospective_report_markdown(
        room=room,
        cap=cap,
        vice=vice,
        retro_room_id=retro_room_id,
        scorecard=scorecard,
        interaction_matrix=interaction_matrix,
        topic_response_matrix=topic_response_matrix,
        reflection_summary=reflection_summary,
        distilled=distilled,
    )
    report_obj = {
        "host_captain": cap,
        "vice_captain": vice,
        "retro_room_id": retro_room_id,
        "reflection_summary": reflection_summary,
        "topic_response_matrix": topic_response_matrix,
        "report_markdown": report_markdown,
    }

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    retro_sec = "\n## 复盘大会 Verifier 记分卡与统计报表 (" + time.strftime("%Y-%m-%d %H:%M") + f" · 主持人：队长 {cap})\n" + report_markdown + "\n\n```json\n" + json.dumps(scorecard, ensure_ascii=False, indent=2) + "\n```\n"
    if ledger_lines is not None:
        ledger_path.write_text("\n".join(ledger_lines) + retro_sec, encoding="utf-8")
    else:
        existing_l = ledger_path.read_text(encoding="utf-8") if ledger_path.is_file() else f"# {mode.upper()} 台账 · {room['title']} ({room_id})\n"
        ledger_path.write_text(existing_l.rstrip() + "\n" + retro_sec, encoding="utf-8")

    _save_retrospective_record(
        root, room_id,
        scorecard=scorecard, distilled=distilled, ledger_path=str(ledger_path),
        host_captain=cap, retro_room_id=retro_room_id, report_obj=report_obj,
    )
    if retro_room_id and retro_room_id != room_id:
        _save_retrospective_record(
            root, retro_room_id,
            scorecard=scorecard, distilled=distilled, ledger_path=str(ledger_path),
            host_captain=cap, retro_room_id=retro_room_id, report_obj=report_obj,
        )
    if mark_done:
        done_targets = [room_id]
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'done', phase = 'done' WHERE room_id = ?", (room_id,))
            if retro_room_id and retro_room_id != room_id:
                con.execute("UPDATE rooms SET status = 'done', phase = 'done' WHERE room_id = ?", (retro_room_id,))
                done_targets.append(retro_room_id)
            _stop_room_health_timers_con(con, done_targets, include_descendants=True)

    if emit_message:
        visual_payload = {
            "kind": "scorecard",
            "host_captain": cap,
            "vice_captain": vice,
            "retro_room_id": retro_room_id,
            "reflection_summary": reflection_summary,
            "scorecard": scorecard,
            "distilled": distilled,
            "skill_contents": skill_contents,
            "interaction_matrix": interaction_matrix,
            "topic_response_matrix": topic_response_matrix,
        }
        append_message(
            root, room_id, cap,
            report_markdown,
            at_targets=["human", "all"],
            msg_kind="retrospective",
            extra_visual=visual_payload,
        )
        if retro_room_id and retro_room_id != room_id:
            append_message(
                root, retro_room_id, cap,
                report_markdown,
                at_targets=["human", "all"],
                msg_kind="retrospective",
                extra_visual=visual_payload,
            )
    return {
        "ok": True,
        "room_id": room_id,
        "host_captain": cap,
        "vice_captain": vice,
        "retro_room_id": retro_room_id,
        "topics": list(finalized_items or []),
        "reflection_summary": reflection_summary,
        "scorecard": scorecard,
        "interaction_matrix": interaction_matrix,
        "topic_response_matrix": topic_response_matrix,
        "report_markdown": report_markdown,
        "distilled_skills": distilled,
        "skill_contents": skill_contents,
        "ledger_path": str(ledger_path),
    }


async def run_retrospective_conference(
    root: Path,
    room_id: str,
    *,
    finalized_items: list[str] | None = None,
    sign_acks: dict[str, Any] | None = None,
    ledger_lines: list[str] | None = None,
    emit_message: bool = True,
    mark_done: bool = False,
    create_subroom: bool = True,
) -> dict[str, Any]:
    """Host an interactive Captain-led retrospective conference inside the retro sub-room with member self-reflection & lesson endorsement."""
    base_res = generate_room_retrospective(
        root, room_id,
        finalized_items=finalized_items,
        sign_acks=sign_acks,
        ledger_lines=ledger_lines,
        emit_message=False,
        mark_done=False,
        create_subroom=create_subroom,
    )
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    cap = str(base_res.get("host_captain") or room["captain"])
    vice = str(base_res.get("vice_captain") or room.get("vice_captain") or "")
    ret_rid = str(base_res.get("retro_room_id") or "")
    conf_rid = ret_rid or room_id
    conf_room = get_room_detail(root, conf_rid)["room"]

    base_sc = base_res["scorecard"]
    alive_members, dead_members = _filter_alive_bots(root, room_id, list(base_sc.keys()))
    if not alive_members:
        alive_members = [cap] if cap in base_sc else []

    host_intro = (
        f"@all 👑 **复盘会议正式开始（会议负责人/主持人：队长 `{cap}`"
        + (f" · 副队长 `{vice}`" if vice else "")
        + f"）**\n"
        f"- 复盘对象：`{room['title']}` (`{room_id}`) · 参会成员：`{'、'.join(alive_members)}`"
        + (f"（失联跳过：`{'、'.join(dead_members)}`）" if dead_members else "")
        + "\n- 本次议程：① 核对各自客观发言与议题回应统计；② 各相关成员对自身问题当场反省与认可；③ 对本场提炼的经验总结表态认可。\n\n"
        + "\n".join(
            f"- `{b}`：{sc['score']}分({sc['verdict']}) · 有效{sc['substantive_replies']}/{sc['total_replies']} · 失败{sc['failed_replies']} · 空赞{sc['rubber_stamps']} · 问题要点：{sc['comment']}"
            for b, sc in base_sc.items()
        )
    )
    host_msg = append_message(
        root, conf_rid, cap, host_intro,
        at_targets=alive_members or ["all"], msg_kind="retro_host",
    )

    stall_ref = _open_wait_stall(root, conf_rid, cap, alive_members)
    ref_acks: dict[str, Any] = {}
    reflection_acks: dict[str, dict[str, str]] = {}
    for db in dead_members:
        reflection_acks[db] = _parse_reflection_response("", is_dead=True)

    async def _ask_reflect(b: str) -> None:
        bt0 = time.time()
        sc_b = base_sc.get(b) or {}
        sup_b = sc_b.get("supplements") or {}
        tr_b = sc_b.get("thought_replies") or {}
        ap_b = (sc_b.get("adoption_stats") or {}).get("as_proposer") or {}
        tgt_b = (sc_b.get("adoption_stats") or {}).get("as_target") or {}
        cand_skill = (base_res.get("skill_contents") or {}).get(b, "")
        cand_rules = "\n".join(ln for ln in cand_skill.splitlines() if ln.strip().startswith("- "))[:700]
        prompt = (
            f"【🎓 队长 `{cap}` 主持复盘会议 · 请本人反省与经验认可】\n"
            f"复盘会议负责人/主持人：队长 {cap}（原群：{room['title']} `{room_id}`）\n"
            f"你的本场客观统计：得分 {sc_b.get('score', 0)}/100 ({sc_b.get('verdict', '-')}) · 发言 {sc_b.get('substantive_replies', 0)}/{sc_b.get('total_replies', 0)} · "
            f"失败 {sc_b.get('failed_replies', 0)} · 空赞 {sc_b.get('rubber_stamps', 0)} · 实证 {sc_b.get('valid_evidence_rebuttals', 0)} · "
            f"补充(议题{sup_b.get('topic_proposed', 0)}/任务{sup_b.get('task_proposed', 0)}) · 思考回复 {tr_b.get('total', 0)} · "
            f"提出采纳 {ap_b.get('accepted', 0)}/拒绝 {ap_b.get('rejected', 0)} · 收到反驳 {tgt_b.get('received_rebuts', 0)}/接受修正 {tgt_b.get('accepted_fixes', 0)}\n"
            f"本场暴露问题诊断：{sc_b.get('comment', '-')}\n"
            f"拟归档进 `eval-{b}/SKILL.md` 的经验总结：\n{cand_rules or '（见复盘评语）'}\n\n"
            "请务必以本人身份按以下 3 行逐一明确作答：\n"
            "1. 问题反省与认可：<认可自身问题 / 部分认可 / 不认可>｜<直面本场事实反省具体不足与整改方案>\n"
            "2. 经验总结认可：<认可经验总结 / 附条件认可 / 不认可>｜<确认将经验规则写入 SKILL 并遵守>\n"
            f"3. 复盘签字：@{cap} ✅ 已反省并认可经验总结"
        )
        ok_r, msg_r, _err_r = await _invoke_member(
            root, conf_room, b, prompt,
            msg_kind="retro_reflection",
            at_targets=[cap],
            reply_to_seq=int(host_msg["seq"]),
            root_seq=int(host_msg["seq"]),
        )
        r_txt = str(msg_r.get("text") or "") if (ok_r and msg_r) else ""
        parsed = _parse_reflection_response(r_txt, is_failed=(not ok_r or _is_failed_msg_text(r_txt)))
        reflection_acks[b] = parsed
        ref_acks[b] = {
            "state": "replied" if (ok_r and msg_r) else "dropped",
            "latency_s": round(time.time() - bt0, 2),
            "msg_seq": msg_r["seq"] if msg_r else 0,
            **parsed,
        }

    try:
        await asyncio.gather(*(_ask_reflect(b) for b in alive_members))
    finally:
        _finish_wait_stall(root, stall_ref, ref_acks)

    final_res = generate_room_retrospective(
        root, room_id,
        finalized_items=finalized_items,
        sign_acks=sign_acks,
        ledger_lines=ledger_lines,
        reflection_acks=reflection_acks,
        emit_message=emit_message,
        mark_done=mark_done,
        create_subroom=create_subroom,
    )
    final_res["conference_room_id"] = conf_rid
    final_res["host_seq"] = int(host_msg["seq"])
    return final_res


def _maybe_auto_retrospective(root: Path, room_id: str) -> None:
    """Trigger Verifier retrospective & Skill distillation synchronously when a multi-agent round concludes."""
    try:
        with _db(root) as con:
            last_retro = con.execute(
                "SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE room_id = ? AND msg_kind = 'retrospective'",
                (room_id,),
            ).fetchone()["s"]
            rows = con.execute(
                "SELECT sender_bot, msg_kind, text FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC",
                (room_id, last_retro),
            ).fetchall()
        bot_replies = [
            r["sender_bot"]
            for r in rows
            if r["sender_bot"] not in ("human", "system") and not _is_failed_msg_text(r["text"])
        ]
        has_verdict = any(r["msg_kind"] == "captain_verdict" for r in rows)
        if len(set(bot_replies)) >= 2 and (has_verdict or len(bot_replies) >= 3):
            generate_room_retrospective(root, room_id, emit_message=True, mark_done=False, create_subroom=False)
    except Exception:
        pass


async def _maybe_auto_retrospective_async(root: Path, room_id: str, *, is_team_turn: bool = False) -> None:
    """Trigger Captain-hosted retrospective conference (with sub-room & self-reflection) when a team chat round ends."""
    try:
        room = get_room_detail(root, room_id)["room"]
        if room.get("kind") in ("repair", "retro", "report"):
            return
        with _db(root) as con:
            last_retro = con.execute(
                "SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE room_id = ? AND msg_kind = 'retrospective'",
                (room_id,),
            ).fetchone()["s"]
            rows = con.execute(
                "SELECT sender_bot, msg_kind, text FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC",
                (room_id, last_retro),
            ).fetchall()
        bot_replies = [
            r["sender_bot"]
            for r in rows
            if r["sender_bot"] not in ("human", "system") and not _is_failed_msg_text(r["text"])
        ]
        has_verdict = any(r["msg_kind"] == "captain_verdict" for r in rows)
        if len(set(bot_replies)) >= 2 and (has_verdict or len(bot_replies) >= 3):
            if is_team_turn:
                await run_retrospective_conference(root, room_id, emit_message=True, mark_done=False, create_subroom=True)
            else:
                generate_room_retrospective(root, room_id, emit_message=True, mark_done=False, create_subroom=False)
    except Exception:
        pass


def _ensure_topic_subroom(
    root: Path,
    parent_room: dict[str, Any],
    *,
    tidx: int,
    item_text: str,
    mode: str,
    alive_members: list[str],
    cap: str,
    vice: str,
    ckpt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create or reuse a dedicated child sub-room ('sub') for one split topic or subtask."""
    parent_id = str(parent_room["room_id"])
    topic_map = dict((ckpt or {}).get("topic_subrooms") or {})
    mapped_rid = str(topic_map.get(str(tidx)) or "")
    prefix_lbl = "子任务" if mode == "collab" else "议题"
    with _db(root) as con:
        existing = None
        if mapped_rid:
            existing = con.execute("SELECT * FROM rooms WHERE room_id = ? AND kind = 'sub'", (mapped_rid,)).fetchone()
        if not existing:
            existing = con.execute(
                "SELECT * FROM rooms WHERE parent_id = ? AND kind = 'sub' AND (topic_anchor = ? OR title LIKE ?) ORDER BY created_at DESC LIMIT 1",
                (parent_id, item_text[:300], f"%{prefix_lbl} {tidx}：%"),
            ).fetchone()
        if existing:
            sub_r = _row_to_room(existing)
            con.execute(
                "UPDATE rooms SET captain = ?, vice_captain = ?, members_json = ?, status = 'running', updated_at = ? WHERE room_id = ?",
                (cap, vice, json.dumps(alive_members, ensure_ascii=False), time.time(), sub_r["room_id"]),
            )
            for b in alive_members:
                con.execute(
                    "INSERT OR IGNORE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                    (sub_r["room_id"], b),
                )
            refreshed = con.execute("SELECT * FROM rooms WHERE room_id = ?", (sub_r["room_id"],)).fetchone()
            return _row_to_room(refreshed) if refreshed else sub_r

    sub_title = f"🌿 {prefix_lbl} {tidx}：{item_text.strip()[:44]}"
    sub = create_room(
        root,
        title=sub_title,
        members=alive_members,
        captain=cap,
        vice_captain=vice,
        mode=mode,
        depth_level=str(parent_room.get("depth_level") or "high"),
        listen_mode=str(parent_room.get("listen_mode") or DEFAULT_LISTEN_MODE),
        hear_max_rounds=int(parent_room.get("hear_max_rounds") or DEFAULT_HEAR_MAX_ROUNDS),
        parent_room_id=parent_id,
        kind="sub",
        topic_anchor=item_text[:300],
    )
    with _db(root) as con:
        con.execute("UPDATE rooms SET status = 'running', updated_at = ? WHERE room_id = ?", (time.time(), sub["room_id"]))
    sub["status"] = "running"
    _sync_project_context(
        root, str(parent_room["project_id"]),
        subroom_entry=(sub["room_id"], {
            "title": sub["title"],
            "kind": "sub",
            "slot_name": sub["slot_name"],
            "captain": cap,
            "topic_idx": tidx,
            "status": "running",
        }),
    )
    append_message(
        root, parent_id, "system",
        f"🌿 已为{prefix_lbl} {tidx} 开设独立子群 `{sub['title']}`（ID: `{sub['room_id']}` · 队长 `{cap}` · 与主群共享同一 Project `{parent_room['project_id']}` 压缩记忆），所有深度探讨/执行将在该子群展开。",
        at_targets=[cap],
        msg_kind="subroom_spawn",
        topic_idx=tidx,
        extra_visual={
            "kind": "subroom_link",
            "subroom_id": sub["room_id"],
            "topic_idx": tidx,
            "title": sub["title"],
            "mode": mode,
            "topic_anchor": item_text[:200],
            "status": "running",
        },
    )
    return sub


def _ensure_report_subroom(root: Path, room_id: str, *, captain: str = "", vice_captain: str = "") -> dict[str, Any]:
    """Ensure a dedicated task final-report child sub-room ('report' / rpt_*) exists under room_id."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    if room.get("kind") == "report":
        return room
    eff_cap = captain or room["captain"]
    eff_vice = vice_captain or str(room.get("vice_captain") or "")
    with _db(root) as con:
        existing = con.execute(
            "SELECT * FROM rooms WHERE parent_id = ? AND kind = 'report' ORDER BY created_at DESC LIMIT 1",
            (room_id,),
        ).fetchone()
        max_seq_row = con.execute("SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE room_id = ?", (room_id,)).fetchone()
        max_seq = int(max_seq_row["s"] or 0) if max_seq_row else 0
        if existing:
            rpt_r = _row_to_room(existing)
            con.execute(
                "UPDATE rooms SET captain = ?, vice_captain = ?, members_json = ?, inherit_upto_seq = ?, updated_at = ? WHERE room_id = ?",
                (eff_cap, eff_vice, json.dumps(room["members"], ensure_ascii=False), max(int(rpt_r.get("inherit_upto_seq") or 0), max_seq), time.time(), rpt_r["room_id"]),
            )
            refreshed = con.execute("SELECT * FROM rooms WHERE room_id = ?", (rpt_r["room_id"],)).fetchone()
            return _row_to_room(refreshed) if refreshed else rpt_r

    return create_room(
        root,
        title=f"📋 任务汇报：{room['title'][:46]}",
        members=list(room["members"]),
        captain=eff_cap,
        vice_captain=eff_vice,
        mode="report",
        depth_level=str(room.get("depth_level") or "low"),
        listen_mode="captain_only",
        hear_max_rounds=1,
        parent_room_id=room_id,
        kind="report",
        topic_anchor=f"最终汇报群 · 负责人：队长 {eff_cap} · 原群 {room['title']}",
    )


def _clip_report_text(text: str, limit: int) -> str:
    """Trim report snippet cleanly on newline or sentence punctuation without mid-word truncation."""
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    head = s[:limit]
    min_keep = max(80, int(limit * 0.55))
    for sep in ("\n\n", "\n", "。", "；", ". ", "！", "？"):
        pos = head.rfind(sep)
        if pos >= min_keep:
            return head[: pos + len(sep)].rstrip() + "\n...(略，已提炼主干)"
    return head.rstrip() + " ..."


_UI_CLIPBOARD_NOISE_RE = re.compile(
    r"\s*Copied to clipboard\s*(?:Failed to copy to clipboard\.\s*)?(?:Try again later\.\s*)?(?:Copied)?(?:Failed to copy)?(?:Copy)?(?:Share)?(?:Good response|Bad response|MoreAbout this response)*",
    re.I,
)
_META_PROCESS_ITEM_RE = re.compile(
    r"(?:当前上下文已衔接至|不替队长定案|作为普通成员|请补充\s*#\d+|建议增加第\s*\d+\s*个议题|不必新增第\s*\d+|现有三项正交|四层顺序|已核验\s*/?[^\n]*PROJECT_CONTEXT\.json|静待\s*\*{0,2}@|已按讨论定案|已完成全员发言与交叉互审|诚实协作门禁)",
)
_REPORT_PLACEHOLDER_RE = re.compile(
    r"^(?:已按讨论定案|已完成全员发言与交叉互审|暂无核心结论|见上|详见上文|略)\s*[。.]?$"
)


def _is_placeholder_verdict(text: str) -> bool:
    cleaned = re.sub(r"[`*_#\s]+", "", _strip_report_noise_wrappers(text))
    if not cleaned:
        return True
    return bool(_REPORT_PLACEHOLDER_RE.match(cleaned))


def _strip_report_noise_wrappers(text: str) -> str:
    """Remove protocol wrappers ([V], Title:, <agent_summary>, CoT, UI clipboard junk, leading @chatter)."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"<agent_summary>[\s\S]*?</agent_summary>", "", s, flags=re.I).strip()
    s = _UI_CLIPBOARD_NOISE_RE.sub("", s).strip()
    s = re.sub(r"^已思考（用时[^）\n]*）[\s\S]*?(?=\n(?:[一二三四五六1-9#🎯📌•-]|\*\*))", "", s).strip()
    s = re.sub(r"(?m)^\s*(?:\[V\]\s.*|Title\s*[:：]\s.*)$", "", s).strip()
    lines = s.splitlines()
    out_lines: list[str] = []
    skip_head = True
    for ln in lines:
        st = ln.strip()
        if skip_head:
            if not st:
                continue
            if st.startswith("[V] ") or re.match(r"^Title\s*[:：]", st):
                continue
            if re.match(r"^(?:@[A-Za-z0-9_-]+(?:\s+@[A-Za-z0-9_-]+)*)\s*$", st):
                continue
            if _REPORT_PLACEHOLDER_RE.match(re.sub(r"[`*_#\s]+", "", st)):
                continue
            if st.startswith("🌿 ") and ("裁决完结" in st or "已在独立子群" in st):
                rest_m = st.split("：", 1)
                if len(rest_m) == 2 and rest_m[1].strip():
                    cleaned_tail = _strip_report_noise_wrappers(rest_m[1].strip())
                    if cleaned_tail:
                        out_lines.append(cleaned_tail)
                continue
            skip_head = False
        cleaned_ln = re.sub(r"^(?:`?@[A-Za-z0-9_-]+`?\s+){1,6}(?=(?:收到|肯定|接受|同意|反驳|回应|观点|成果|建议|✅|📌|🎯|#|1\.|一、))", "", ln)
        cleaned_ln = re.sub(r"^>\s*", "", cleaned_ln) if "自我修正" in cleaned_ln else cleaned_ln
        cleaned_ln = cleaned_ln.replace("...(下文详见对应议题子群)", "").rstrip()
        if re.match(r"^\s*(?:收到\s*#\d+|肯定\s+@\S+：?$|请\s*@\S+\s*准备下一|表态与辩证评议[（(]|身份[:：]普通成员)", cleaned_ln):
            continue
        if _REPORT_PLACEHOLDER_RE.match(re.sub(r"[`*_#\s]+", "", cleaned_ln)):
            continue
        out_lines.append(cleaned_ln)
    res = "\n".join(out_lines).strip()
    return res


def _clean_report_bullet_item(raw: str, max_len: int = 180) -> str:
    """Clean one action/rejection bullet from wrappers, @bot/#seq debate debris, and ragged trailing clips."""
    txt = _strip_report_noise_wrappers(raw).replace("\n", " ")
    txt = re.sub(r"\s+", " ", txt).strip()
    txt = re.sub(r"^(?:[-•*#>]+\s*)+", "", txt).strip()
    txt = re.sub(r"^(?:[一二三四五]、\s*)?(?:接受|肯定|同意|反驳|驳回|回应)\s+(?:`?@[A-Za-z0-9_-]+`?\s*)+", "", txt).strip()
    txt = re.sub(r"^(?:`?@[A-Za-z0-9_-]+`?\s*)+", "", txt).strip()
    txt = re.sub(r"^(?:自我修正[（(][^）)]*[）)]?\s*[:：]?\s*)", "", txt).strip()
    txt = re.sub(r"(?:`?@[A-Za-z0-9_-]+`?|#\d{2,5})\b", "", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" *·-:：—").strip()
    txt = re.sub(r"^第?\s*\d+\s*条(?:反驳|批评|质疑)[：:]?\s*", "", txt).strip()
    txt = txt.strip("*").strip()
    if _is_placeholder_verdict(txt):
        return ""
    if len(txt) > max_len:
        head = txt[:max_len]
        for sep in ("。", "；", "，", "）", ")"):
            pos = head.rfind(sep)
            if pos >= max(45, int(max_len * 0.55)):
                return head[: pos + 1].rstrip()
        return head.rstrip(" *-,:：") + "…"
    return txt


def _clean_snippet_for_fallback_report(text: str, max_len: int = 1200) -> str:
    """Distill a verdict or deliverable message into clean solution prose without debate-process noise."""
    cleaned = _strip_report_noise_wrappers(text)
    if _is_placeholder_verdict(cleaned):
        return ""
    cleaned = re.sub(
        r"(?m)^\s*\*{0,2}\d+\.\s*\*{0,2}(?:否定穷尽说明[^：:\n]*|下一阶段交接与点名[^：:\n]*|下一阶段交接[^：:\n]*|下一步点名[^：:\n]*|下步点名[^：:\n]*|点名推进下一位[^：:\n]*|点名下一位/下一议题[^：:\n]*|全组复核与签字说明[^：:\n]*|席位定案结论[^：:\n]*|席位核销与下步点名[^：:\n]*|席位结清与下步点名[^：:\n]*|签字与点名推进[^：:\n]*|签字归档与点名推进[^：:\n]*|签字核销与下步点名[^：:\n]*|全席签字核销与议题切换[^：:\n]*|全席签字核销与下步点名[^：:\n]*|流转点名[^：:\n]*|核销状态[^：:\n]*|实证核销结论[^：:\n]*|实证核销[^：:\n]*|闭环与归档口径确认[^：:\n]*)\*{0,2}\s*[:：].*(?:\n(?!\s*\*{0,2}\d+\.\s*\*{0,2}(?:最终|核心|关键|显存|协议|脚本|局部|已收口)).*)*",
        "",
        cleaned,
    )
    kept: list[str] = []
    for ln in cleaned.splitlines():
        st = ln.strip()
        if re.match(r"^(?:###?\s*)?[一二三四]、\s*(?:对\s*`?#?\d+|(?:接受|肯定|同意|反驳|回应)\s*`?@)", st):
            continue
        if re.match(r"^(?:[-•*]\s*)?(?:\*\*)?(?:肯定|同意|接受|回应|反驳)\s*(?:`?@[A-Za-z0-9_-]+`?|#\d{2,5}).*(?:纠偏|核销|补充|方向|修正|撤回|批评)", st) and len(st) < 140:
            continue
        if re.match(r"^>?(?:\*\*)?自我修正[（(]撤回", st) and len(st) < 140:
            continue
        if re.match(r"^(?:`?@[A-Za-z0-9_-]+`?\s+)+已逐行复核", st) and len(st) < 130:
            continue
        if re.match(r"^\*{0,2}表态与辩证评议", st):
            continue
        if st.startswith(("已于 `seq=", "准备进入项目整项汇总", "点名全组转入议题", "确认 `#", "[V] ", "Title: ", "已按讨论定案")):
            continue
        if "就上述议题" in st and ("补充各自核验签字" in st or "准备进入" in st):
            continue
        ln_clean = re.sub(r"^(?:`?@[A-Za-z0-9_-]+`?\s+){1,4}", "", ln)
        ln_clean = re.sub(r"(?:回应|同步)\s*`?@[A-Za-z0-9_-]+`?\s*#\d{2,5}\s*[:：]?", "", ln_clean)
        kept.append(ln_clean)
    joined = "\n".join(kept).strip()
    if len(joined) < 40 and not _is_placeholder_verdict(cleaned):
        joined = cleaned
    joined = re.sub(r"\n{3,}", "\n\n", joined).strip()
    if _is_placeholder_verdict(joined):
        return ""
    return _clip_report_text(joined, max_len)


def _clean_llm_final_report_output(text: str) -> str:
    """Polish Captain LLM final report: strip protocol wrappers and accidental bot-grading scorecards."""
    s = str(text or "").strip()
    s = re.sub(r"<agent_summary>[\s\S]*?</agent_summary>", "", s, flags=re.I).strip()
    lines = s.splitlines()
    if lines and (lines[0].strip().startswith("[V]") or lines[0].strip().startswith("Title:")):
        body_start = 0
        for idx, ln in enumerate(lines[:6]):
            st = ln.strip()
            if st.startswith(("已完成", "未完成", "# ", "📌", "最终结论", "1. 完成情况")):
                body_start = idx
                break
            if st.startswith("[V]") or st.startswith("Title:") or not st:
                body_start = idx + 1
        if body_start < len(lines):
            candidate = "\n".join(lines[body_start:]).strip()
            if len(candidate) >= 60:
                s = candidate
    s = re.sub(
        r"\n+(?:📊\s*)?(?:\*\*|#{2,3}\s*)?议题/任务\s*[×x]\s*每人发言总结与打分[\s\S]*?(?=\n+(?:---+\s*\n|##\s*📎|#{2,3}\s*(?:4\.|四、)|\*\*?4\.\s*问题\*\*?|\*\*?签字\*\*?|\Z))",
        "\n\n> ℹ️ 逐议题发言统计与成员四维考核打分表已独立归档于复盘子群 (`ret_*`)，本报告仅保留核心结论与方案交付。\n",
        s,
    )
    s_lines = s.splitlines()
    if s_lines and re.match(r"^(?:已完成|未完成)[:：]", s_lines[0].strip()):
        s_lines[0] = s_lines[0].replace("**", "")
        s = "\n".join(s_lines)
    return s.strip()


def _extract_solution_document_body(report_text: str) -> str:
    """Extract pure human-facing solution & conclusion Markdown for standalone FINAL_SOLUTION_*.md export."""
    txt = str(report_text or "").strip()
    m = re.search(
        r"\n+(?:---+\s*\n+)?#{1,3}\s*(?:📎\s*)?(?:[六七八]、\s*)?(?:交付核验与协作审计附注|交付核验|审计签字附注|审计与签字附注)",
        txt,
    )
    if m and m.start() > 120:
        return txt[: m.start()].strip() + "\n"
    return txt + "\n"


def _summarize_topic_one_liner(verdict_txt: str, post_txt: str, fallback_title: str) -> str:
    """Extract a crisp 1-sentence conclusion for the summary decision table."""
    for src in (verdict_txt, post_txt):
        if not src or _is_placeholder_verdict(src):
            continue
        clean = _clean_snippet_for_fallback_report(src, 420)
        for ln in clean.splitlines():
            st = ln.strip()
            if not st or st.startswith("|---") or st.startswith("|:"):
                continue
            if st.startswith("|") and st.endswith("|"):
                cells = [c.strip() for c in st.strip("|").split("|") if c.strip()]
                st = " · ".join(cells[:3])
            st = re.sub(r"^(?:[-•*#>]+\s*)", "", st)
            st = re.sub(r"^\d+[.、]\s*", "", st)
            st = re.sub(r"^\*{0,2}(?:最终采纳与否定定案|最终采纳定案|最终否定定案|队长/子群定案|子群定案|观点|核心结论|总体结论|定案结论|核心定案结论|前置声明)\*{0,2}\s*[:：]\s*", "", st)
            st = re.sub(r"\*\*", "", st).strip()
            if _is_placeholder_verdict(st):
                continue
            if len(st) >= 18 and not st.startswith(("@", "肯定", "反驳", "收到", "核验", "回应", "已逐行复核", "自我修正")):
                return st[:135] + ("…" if len(st) > 135 else "")
    return fallback_title[:120]


def _has_canonical_exec_sections(txt_rep: str) -> tuple[bool, list[str]]:
    """Verify required canonical executive report headings are present."""
    s = str(txt_rep or "")
    missing: list[str] = []
    if "# 📋 最终结论与完整解决方案" not in s and not re.search(r"(?m)^#\s+.*最终结论与完整解决方案", s):
        missing.append("H1总标题")
    checks = [
        ("一、核心最终结论", r"(?m)^#{2,3}\s*(?:🎯\s*)?一、"),
        ("二、决策对比矩阵", r"(?m)^#{2,3}\s*(?:📊\s*)?二、"),
        ("三、完整可落地方案", r"(?m)^#{2,3}\s*(?:🏗️\s*)?三、"),
        ("四、可执行落地行动清单", r"(?m)^#{2,3}\s*(?:🚀\s*)?四、"),
        ("五、已否定/淘汰路径", r"(?m)^#{2,3}\s*(?:⚖️\s*)?五、"),
    ]
    for label, pat in checks:
        if not re.search(pat, s):
            missing.append(label)
    return (len(missing) == 0), missing


def _normalize_executive_report_structure(
    raw_text: str,
    *,
    items: list[str] | None = None,
    topic_dossiers: list[dict[str, str]] | None = None,
    summary_table_rows: list[str] | None = None,
    ordered_solutions: list[str] | None = None,
    exec_summary_line: str = "",
    denied_process_lines: list[str] | None = None,
    sol_rel_path: str = "",
    next_actions_lines: list[str] | None = None,
) -> str:
    """Normalize minor heading deviations into the exact 7-section captain executive format and ensure all topics are represented."""
    raw = str(raw_text or "").strip()
    if not raw:
        return raw
    s = raw
    s = re.sub(r"(?m)^#{1,2}\s*(?:🎯\s*)?一、\s*(?:核心)?最终结论[^\n]*$", "## 🎯 一、核心最终结论（Executive Summary）", s)
    s = re.sub(r"(?m)^#{1,2}\s*(?:📊\s*)?二、\s*(?:核心方案对比|方案对比|对比矩阵|各课题)[^\n]*$", "## 📊 二、核心方案对比与选型决策矩阵", s)
    s = re.sub(r"(?m)^#{1,2}\s*(?:🏗️\s*)?三、\s*(?:完整|具体|落地方案|解决方案)[^\n]*$", "## 🏗️ 三、完整可落地方案与技术/业务细则", s)
    s = re.sub(r"(?m)^#{1,2}\s*(?:🚀\s*)?四、\s*(?:执行|行动|可执行|落地|核验)[^\n]*$", "## 🚀 四、可执行落地行动清单与待核验边界", s)
    s = re.sub(r"(?m)^#{1,2}\s*(?:⚖️\s*)?五、\s*(?:已否定|淘汰|未采纳)[^\n]*$", "## ⚖️ 五、已否定 / 淘汰路径", s)

    app_re = re.compile(
        r"\n+(?:---+\s*\n+)?#{1,3}\s*(?:📎\s*)?(?:[六七八]、\s*)?(?:交付核验与协作审计附注|交付核验|审计签字附注|审计与签字附注)[\s\S]*$"
    )
    app_m = app_re.search(s)
    sol_body = s[: app_m.start()].strip() if app_m else s
    trailing_app = s[app_m.start():].strip() if app_m else ""

    lines_sol = sol_body.splitlines()
    first_nonempty = lines_sol[0].strip() if lines_sol else ""
    if not re.match(r"^(?:已完成|未完成)[:：]", first_nonempty):
        lead = str(exec_summary_line or "").splitlines()[0]
        lead = re.sub(r"^📌\s*\*\*最终结论\*\*[:：]\s*", "", lead).strip() or "已完成各课题研判并整理完整解决方案"
        sol_body = f"已完成：{lead}\n\n" + sol_body
    if "# 📋 最终结论与完整解决方案" not in sol_body:
        first_l, _, rest_l = sol_body.partition("\n")
        sol_body = first_l.strip() + "\n\n# 📋 最终结论与完整解决方案\n\n" + rest_l.lstrip()

    has_sec, _ = _has_canonical_exec_sections(sol_body)
    if not has_sec:
        extra_secs: list[str] = []
        if not re.search(r"(?m)^#{2,3}\s*(?:🎯\s*)?一、", sol_body):
            extra_secs.extend(["## 🎯 一、核心最终结论（Executive Summary）", exec_summary_line or "📌 **最终结论**：已完成结构化方案整编。", ""])
        if not re.search(r"(?m)^#{2,3}\s*(?:📊\s*)?二、", sol_body):
            t_rows = summary_table_rows or []
            if t_rows:
                extra_secs.extend(["## 📊 二、核心方案对比与选型决策矩阵", "| 序号 | 课题 / 模块 | 核心定案结论 | 归属与状态 |", "| :---: | --- | --- | :---: |", *t_rows, ""])
        if not re.search(r"(?m)^#{2,3}\s*(?:🏗️\s*)?三、", sol_body):
            extra_secs.extend(["## 🏗️ 三、完整可落地方案与技术/业务细则", *(["\n\n".join(ordered_solutions)] if ordered_solutions else ["（核心细则见主体正文）"]), ""])
        if not re.search(r"(?m)^#{2,3}\s*(?:🚀\s*)?四、", sol_body):
            acts = next_actions_lines or [f"- 按 `{sol_rel_path or 'FINAL_SOLUTION'}` 执行落地并完成实测验证。"]
            extra_secs.extend(["## 🚀 四、可执行落地行动清单与待核验边界", *acts, ""])
        if not re.search(r"(?m)^#{2,3}\s*(?:⚖️\s*)?五、", sol_body):
            dens = denied_process_lines or ["- 讨论过程中的冗余与低效路径已在子群纠偏淘汰，未纳入终稿。"]
            extra_secs.extend(["## ⚖️ 五、已否定 / 淘汰路径", *dens, ""])
        if extra_secs:
            sol_body = sol_body.rstrip() + "\n\n" + "\n".join(extra_secs).strip()

    if topic_dossiers and ordered_solutions and len(topic_dossiers) >= 3:
        missing_blocks: list[str] = []
        sol_compact = re.sub(r"\s+", "", sol_body)
        for idx_td, td in enumerate(topic_dossiers):
            tidx_s = str(td.get("tidx") or idx_td + 1)
            t_title = str(td.get("title") or "").strip()
            t_probe = re.sub(r"[\s*_`]+", "", t_title)[:10]
            in_sol = (f"模块{tidx_s}" in sol_compact) or (f"议题{tidx_s}" in sol_compact) or (t_probe and t_probe in sol_compact)
            if not in_sol and idx_td < len(ordered_solutions):
                missing_blocks.append(ordered_solutions[idx_td])
        if missing_blocks:
            sec4_m = re.search(r"(?m)^#{2,3}\s*(?:🚀\s*)?四、", sol_body)
            patch_blk = "\n\n### 补充完整覆盖课题定案细则\n\n" + "\n\n".join(missing_blocks) + "\n\n"
            if sec4_m:
                sol_body = sol_body[:sec4_m.start()].rstrip() + patch_blk + sol_body[sec4_m.start():]
            else:
                sol_body = sol_body.rstrip() + patch_blk

    return (sol_body + ("\n\n" + trailing_app if trailing_app else "")).strip()


def _is_bad_final_report(txt_rep: str, *, total_src_chars: int = 0) -> tuple[bool, str]:
    """Validate that captain output is a real executive deliverable rather than debate chatter or pure audit noise."""
    if not txt_rep or _is_failed_msg_text(txt_rep):
        return True, "empty_or_failed"
    sol_part = _extract_solution_document_body(txt_rep)
    is_debate_leak = (
        bool(re.match(r"^\s*@(?!human\b|all\b)", txt_rep))
        or "不代行队长定案" in txt_rep
        or "作为普通成员" in txt_rep
        or "已按讨论定案" in sol_part
        or ("否定表" in txt_rep and "总结" not in txt_rep and "核心最终结论" not in txt_rep)
        or bool(re.match(r"^\s*(?:收到\s*#\d+|肯定\s+@|反驳\s+@)", txt_rep))
    )
    if is_debate_leak:
        return True, "debate_chatter_leak"
    bot_mentions = re.findall(r"(?<![\w.])@(?!human\b|all\b)[A-Za-z][A-Za-z0-9_-]{2,24}\b", sol_part)
    seq_refs = re.findall(r"#\d{3,5}\b", sol_part)
    if len(bot_mentions) >= 3 or len(seq_refs) >= 3:
        return True, "excessive_debate_mentions"
    if total_src_chars >= 900:
        has_substance_kw = any(k in txt_rep for k in ("最终结论", "核心最终结论", "总结", "方案", "选型", "结论"))
        has_structure = ("|" in sol_part and "---" in sol_part) or (sol_part.count("\n## ") >= 2)
        min_len = 260 if has_structure else 420
        if len(txt_rep) < min_len or not has_substance_kw:
            return True, "too_thin_for_real_report"
        has_canon, missing_secs = _has_canonical_exec_sections(sol_part)
        if not has_canon and len(missing_secs) >= 3 and not ("|" in sol_part and "---" in sol_part):
            return True, f"missing_exec_sections:{','.join(missing_secs[:3])}"
    return False, ""


_REPORT_REVISE_INTENT_RE = re.compile(
    r"(?:^/revise\b|^/update[-_]?report\b|(?:更新|修订|修改|重写|重生成|补写|补充到|写入|合并到|更新到|刷新)\s*(?:本|该|最终|任务)?(?:汇报|报告|终稿|方案|FINAL_SOLUTION))",
    re.I,
)
_REPORT_IMPLEMENT_INTENT_RE = re.compile(
    r"(?:^/implement\b|^/apply\b|(?:开始|立即|帮我|直接|实际|动手|真正)?(?:落实|实施|落地|修改代码|改代码|修代码|编写代码|补丁|修复代码|写入代码|执行修改|落地执行|完成代码|apply[\s_-]?patch|implement\s+(?:this|solution|fix)))",
    re.I,
)
_REPORT_STATUS_QUERY_RE = re.compile(
    r"(?:为什么|为何|怎么会|怎么没|没有修改|完全没有修改|有没有修改|是否修改|检查一下|核实一下|看下|怎么产生|是不是没)",
    re.I,
)


def _build_report_audit_appendix(
    *,
    items_count: int,
    members: list[str],
    signed_list: list[str],
    err_note: str,
    fulfillment_lines: list[str],
    artifact_paths: list[str],
    exec_summary_line: str,
    problem_lines: list[str],
    signoff_block_lines: list[str],
) -> str:
    summary_short = exec_summary_line.strip()
    if len(summary_short) > 650:
        summary_short = _clip_report_text(summary_short, 620)
    return "\n".join([
        "## 📎 交付核验与协作审计附注",
        "",
        "1. 完成情况",
        f"- 定稿课题（共 {max(items_count, 1)} 项）："
        + ("；".join(f"项{i} 已定案" for i in range(1, items_count + 1)) if items_count else "已完成")
        + f"（有效签字 `{len(signed_list)}/{len(members)}` 人 · {err_note}）",
        *fulfillment_lines,
        "",
        "2. 要看的文件",
        *([f"- `{ap}`" for ap in artifact_paths] if artifact_paths else ["- （无额外磁盘文件）"]),
        "",
        "3. 总结",
        f"最终结论：{summary_short}" if not summary_short.startswith("最终结论") else summary_short,
        "",
        "4. 问题",
        *([*problem_lines] if problem_lines else ["- 无。"]),
        "",
        "签字",
        *signoff_block_lines,
    ])


def _ensure_report_audit_integrity(
    report_text: str,
    *,
    items_count: int,
    members: list[str],
    signed_list: list[str],
    err_note: str,
    fulfillment_lines: list[str],
    artifact_paths: list[str],
    exec_summary_line: str,
    problem_lines: list[str],
    signoff_block_lines: list[str],
) -> str:
    """Ensure captain-synthesized reports never lose honest fulfillment, artifacts, problems, or verbatim signoff verifications."""
    raw = str(report_text or "").strip()
    if not raw:
        return raw
    authoritative_appendix = _build_report_audit_appendix(
        items_count=items_count,
        members=members,
        signed_list=signed_list,
        err_note=err_note or "队长执笔合成",
        fulfillment_lines=fulfillment_lines,
        artifact_paths=artifact_paths,
        exec_summary_line=exec_summary_line,
        problem_lines=problem_lines,
        signoff_block_lines=signoff_block_lines,
    )
    app_re = re.compile(
        r"\n+(?:---+\s*\n+)?#{1,3}\s*(?:📎\s*)?(?:[六七八]、\s*)?(?:交付核验与协作审计附注|交付核验|审计签字附注|审计与签字附注)[\s\S]*$"
    )
    m = app_re.search(raw)
    if m and m.start() > 100:
        sol_body = raw[: m.start()].strip()
        return sol_body + "\n\n---\n\n" + authoritative_appendix

    has_all_five = all(k in raw for k in ("1. 完成情况", "2. 要看的文件", "3. 总结", "4. 问题", "签字"))
    if has_all_five:
        has_stub_files = bool(re.search(r"(?m)^2\. 要看的文件\s*\n[-•*\s]*(?:none|a|无|略)\s*$", raw, re.I))
        has_missing_verify = bool(signoff_block_lines) and ("核验：" not in raw) and any("核验：" in ln for ln in signoff_block_lines)
        if not has_stub_files and not has_missing_verify:
            return raw
        sol_only = re.sub(r"\n+1\. 完成情况[\s\S]*$", "", raw).strip()
        if len(sol_only) >= 120:
            return sol_only + "\n\n---\n\n" + authoritative_appendix
    if "# 📋 最终结论与完整解决方案" in raw or "## 🎯" in raw:
        return raw + "\n\n---\n\n" + authoritative_appendix
    if len(raw) >= 180:
        normed = _normalize_executive_report_structure(raw, exec_summary_line=exec_summary_line)
        return normed + "\n\n---\n\n" + authoritative_appendix
    return raw


def _collect_parent_audit_bundle(
    root: Path,
    target_parent: str,
    p_room: dict[str, Any],
    *,
    resolved_task: str = "",
    finalized_items: list[str] | None = None,
    sign_acks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Collect deterministic per-member fulfillment, error details, signoff verifications, and artifact paths for a parent room."""
    scope_ids = _topic_scope_room_ids(root, target_parent)
    ph = ",".join("?" for _ in scope_ids)
    with _db(root) as con:
        all_scope_msgs = con.execute(
            f"SELECT seq, room_id, sender_bot, msg_kind, topic_idx, speaker_bot, text, created_at FROM messages WHERE room_id IN ({ph}) ORDER BY seq ASC",
            tuple(scope_ids),
        ).fetchall()
        sub_room_rows = con.execute(
            "SELECT room_id, title, topic_anchor, created_at FROM rooms WHERE parent_id = ? AND kind = 'sub' ORDER BY created_at ASC",
            (target_parent,),
        ).fetchall()
        cursor_rows = {
            r["bot"]: dict(r)
            for r in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (target_parent,)).fetchall()
        }
    p_ctx = _load_project_context(root, p_room["project_id"])
    items = list(finalized_items or [])
    if not items:
        for m in reversed(all_scope_msgs):
            if m["msg_kind"] in ("finalized", "breakdown"):
                items = _split_topics_from_text(str(m["text"] or ""))
                if items:
                    break
    if not items:
        items = list(p_ctx.get("finalized_items") or [])
    if len(sub_room_rows) > len(items):
        recovered_items = list(items)
        for idx_s, sr in enumerate(sub_room_rows, 1):
            if idx_s > len(recovered_items):
                cand_t = str(sr["topic_anchor"] or sr["title"] or f"课题 {idx_s}").strip()
                cand_t = re.sub(r"^[🌿📋\s]*(?:议题|子任务)\s*\d+\s*[:：]\s*", "", cand_t)
                recovered_items.append(cand_t)
        items = recovered_items

    signoff_rows = [m for m in all_scope_msgs if m["msg_kind"] == "signoff" and not _is_failed_msg_text(str(m["text"] or ""))]
    sol_rel_path = str(
        (root / "workspace" / "group_projects" / p_room["project_id"] / f"FINAL_SOLUTION_{target_parent}.md").relative_to(root)
    )
    artifact_paths = _collect_room_artifact_paths(root, p_room, p_ctx=p_ctx)
    if sol_rel_path not in artifact_paths:
        artifact_paths.insert(0, sol_rel_path)

    member_sub_cnt: dict[str, int] = {b: 0 for b in p_room["members"]}
    member_fail_cnt: dict[str, int] = {b: 0 for b in p_room["members"]}
    member_last_err: dict[str, str] = {}
    for m in all_scope_msgs:
        sb = str(m["sender_bot"] or "")
        if sb not in member_sub_cnt:
            continue
        txt_m = str(m["text"] or "")
        if _is_failed_msg_text(txt_m):
            member_fail_cnt[sb] += 1
            member_last_err[sb] = txt_m[:140]
        else:
            member_sub_cnt[sb] += 1
    for m in all_scope_msgs:
        if m["msg_kind"] == "health_alert" and "已判定失联" in str(m["text"] or ""):
            m_b = re.search(r"`([A-Za-z0-9_.\-]+)`\s*已判定失联[^：:\n]*[:：]\s*(.+)", str(m["text"] or ""))
            if m_b and m_b.group(1) in member_sub_cnt:
                member_last_err.setdefault(m_b.group(1), m_b.group(2).strip()[:140])

    signed_map: dict[str, dict[str, Any]] = {}
    for sr in signoff_rows:
        sb = str(sr["sender_bot"] or "")
        stxt = str(sr["text"] or "").strip()
        if "签字" in stxt:
            ts_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(sr["created_at"] or time.time())))
            ver_m = re.search(r"核验\*{0,2}\s*[:：][*\s\r\n]*([^\n]+)", stxt)
            ver_line = re.sub(r"\*+", "", ver_m.group(1)).strip()[:220] if ver_m else stxt.replace("\n", " ")[:220]
            signed_map[sb] = {"seq": int(sr["seq"]), "ts": ts_str, "verify": ver_line, "full_text": stxt}
    signed_list = [b for b, st in (sign_acks or {}).items() if st.get("state") == "signed"]
    if not signed_list:
        signed_list = list(signed_map.keys())

    fulfillment_lines: list[str] = []
    problem_lines: list[str] = []
    signoff_block_lines: list[str] = []
    for b in p_room["members"]:
        ok_n = member_sub_cnt.get(b, 0)
        fl_n = member_fail_cnt.get(b, 0)
        c_st = str((cursor_rows.get(b) or {}).get("status") or "ok")
        err_s = member_last_err.get(b) or str((cursor_rows.get(b) or {}).get("last_error") or "")
        if b in signed_list:
            sm = signed_map.get(b) or {}
            ts_v = sm.get("ts", "-")
            ver_v = sm.get("verify", "已完成签字核验")
            fulfillment_lines.append(f"- `{b}`：✅ 签字（有效发言 {ok_n} 条" + (f"，异常 {fl_n} 次" if fl_n else "") + "）")
            signoff_block_lines.append(f"- {b} | ✅ 签字 | {ts_v} | 核验：{ver_v}")
        else:
            why_s = err_s or ("当前状态 dead" if c_st == "dead" else ("运行期间超时/掉线未完成签字" if fl_n else "未参与最终签字"))
            fulfillment_lines.append(f"- `{b}`：❌ 未签字（有效发言 {ok_n} 条 · 失败 {fl_n} 次 · {why_s[:90]}）")
            signoff_block_lines.append(f"- {b} | ❌ 未签字/缺席 | 原因：{why_s[:140]}")
            problem_lines.append(f"- `{b}`：失败 {fl_n} 次，未完成结案签字（{why_s[:140]}）。")
    if len(signed_list) < 2:
        signoff_block_lines.append("- 注：当前有效签字不足 2 人，依 2026-11-23 铁律由在场队长/核验成员兜底结案汇报。")
    return {
        "items": items,
        "sol_rel_path": sol_rel_path,
        "artifact_paths": artifact_paths,
        "signed_list": signed_list,
        "fulfillment_lines": fulfillment_lines,
        "problem_lines": problem_lines,
        "signoff_block_lines": signoff_block_lines,
    }


async def create_or_update_report_subroom(
    root: Path,
    room_id: str,
    *,
    task_text: str = "",
    finalized_items: list[str] | None = None,
    sign_acks: dict[str, Any] | None = None,
    ledger_lines: list[str] | None = None,
    synthesize_with_captain: bool = True,
    refresh: bool = False,
) -> dict[str, Any]:
    """Consolidate a solution-first Captain Executive Deliverable Report into a dedicated Report Sub-room (rpt_*) + standalone .md."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    target_parent = str(room.get("parent_id") or "") if room.get("kind") == "report" else room_id
    parent_detail = get_room_detail(root, target_parent)
    p_room = parent_detail["room"]
    cap, _, _ = _sync_live_room(root, target_parent, p_room)
    vice = str(p_room.get("vice_captain") or "")
    rpt_room = _ensure_report_subroom(root, target_parent, captain=cap, vice_captain=vice)
    rpt_rid = rpt_room["room_id"]

    if refresh:
        with _db(root) as con:
            con.execute("DELETE FROM messages WHERE room_id = ? AND msg_kind IN ('final_report', 'health_alert')", (rpt_rid,))

    scope_ids = _topic_scope_room_ids(root, target_parent)
    ph = ",".join("?" for _ in scope_ids)
    with _db(root) as con:
        all_scope_msgs = con.execute(
            f"SELECT seq, room_id, sender_bot, msg_kind, topic_idx, speaker_bot, text, created_at FROM messages WHERE room_id IN ({ph}) ORDER BY seq ASC",
            tuple(scope_ids),
        ).fetchall()
        sub_room_rows = con.execute(
            "SELECT room_id, title, topic_anchor, created_at FROM rooms WHERE parent_id = ? AND kind = 'sub' ORDER BY created_at ASC",
            (target_parent,),
        ).fetchall()
        accepted_rows = con.execute(
            f"SELECT from_bot, to_bot, quote_text, detail_text FROM interaction_events WHERE room_id IN ({ph}) AND resolution = 'accepted' ORDER BY id ASC LIMIT 24",
            tuple(scope_ids),
        ).fetchall()
        denied_rows = con.execute(
            f"SELECT from_bot, to_bot, quote_text, detail_text, resolution FROM interaction_events WHERE room_id IN ({ph}) AND resolution IN ('rejected', 'denied_process') ORDER BY id ASC LIMIT 16",
            tuple(scope_ids),
        ).fetchall()
        cursor_rows = {
            r["bot"]: dict(r)
            for r in con.execute("SELECT * FROM member_cursors WHERE room_id = ?", (target_parent,)).fetchall()
        }

    resolved_task = task_text.strip()
    if not resolved_task:
        first_human = next((str(m["text"] or "").strip() for m in all_scope_msgs if m["msg_kind"] == "human" and str(m["text"] or "").strip()), "")
        resolved_task = first_human or str(p_room.get("topic_anchor") or p_room.get("title") or "")

    p_ctx = _load_project_context(root, p_room["project_id"])
    items = list(finalized_items or [])
    if not items:
        for m in reversed(all_scope_msgs):
            if m["msg_kind"] in ("finalized", "breakdown"):
                items = _split_topics_from_text(str(m["text"] or ""))
                if items:
                    break
    if not items:
        items = list(p_ctx.get("finalized_items") or [])
    # Recover missing topics from actual subrooms if finalized list only held initial subset
    if len(sub_room_rows) > len(items):
        recovered_items: list[str] = list(items)
        for idx_s, sr in enumerate(sub_room_rows, 1):
            if idx_s > len(recovered_items):
                cand_t = str(sr["topic_anchor"] or sr["title"] or f"课题 {idx_s}").strip()
                cand_t = re.sub(r"^[🌿📋\s]*(?:议题|子任务)\s*\d+\s*[:：]\s*", "", cand_t)
                recovered_items.append(cand_t)
        items = recovered_items

    # Extract high-signal deliverables, post-rebuttal closings, and ALL verdicts
    signoff_rows = [m for m in all_scope_msgs if m["msg_kind"] == "signoff" and not _is_failed_msg_text(str(m["text"] or ""))]
    draft_posts = [m for m in all_scope_msgs if m["msg_kind"] in ("speaker_post", "collab_result") and not _is_failed_msg_text(str(m["text"] or ""))]
    closing_posts = [m for m in all_scope_msgs if m["msg_kind"] in ("speaker_closing", "collab_closing") and not _is_failed_msg_text(str(m["text"] or ""))]
    cap_verdicts = [m for m in all_scope_msgs if m["msg_kind"] in ("captain_verdict", "topic_digest") and not _is_failed_msg_text(str(m["text"] or ""))]

    sol_rel_path = str(
        (root / "workspace" / "group_projects" / p_room["project_id"] / f"FINAL_SOLUTION_{target_parent}.md").relative_to(root)
    )
    artifact_paths: list[str] = [sol_rel_path]
    proj_dir = _room_dir(root, p_room["project_id"])
    workspace_doc_snippets: list[tuple[str, str]] = []
    if proj_dir.is_dir():
        for md_p in sorted(proj_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
            if md_p.name.startswith(("FINAL_SOLUTION_", "GROUP_MEMORY", "WEB_", "obs_")):
                continue
            rel_md = str(md_p.relative_to(root)) if md_p.is_relative_to(root) else str(md_p)
            if rel_md not in artifact_paths:
                artifact_paths.append(rel_md)
            try:
                raw_doc = md_p.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                raw_doc = ""
            if raw_doc and len(workspace_doc_snippets) < 3:
                workspace_doc_snippets.append((rel_md, _clip_report_text(raw_doc, 2200)))
    for r in cap_verdicts[-12:] + closing_posts[-8:] + draft_posts[-12:] + signoff_rows:
        for ap in _extract_artifact_paths(str(r["text"] or ""), limit=12, root=root):
            if "/obs_" in ap or ap.startswith("obs_"):
                continue
            if ap not in artifact_paths:
                artifact_paths.append(ap)
    for candidate_ledger in (
        root / "workspace" / f"WEB_{str(p_room.get('mode') or 'debate').upper()}_{target_parent}.md",
        _project_context_path(root, p_room["project_id"]),
        proj_dir / "GROUP_MEMORY.md",
    ):
        if candidate_ledger.is_file():
            rel = str(candidate_ledger.relative_to(root)) if candidate_ledger.is_relative_to(root) else str(candidate_ledger)
            if rel not in artifact_paths:
                artifact_paths.append(rel)
    artifact_paths = artifact_paths[:16]

    # Per-member fulfillment & failure diagnostics (concise audit footer)
    member_sub_cnt: dict[str, int] = {b: 0 for b in p_room["members"]}
    member_fail_cnt: dict[str, int] = {b: 0 for b in p_room["members"]}
    member_last_err: dict[str, str] = {}
    for m in all_scope_msgs:
        sb = str(m["sender_bot"] or "")
        if sb not in member_sub_cnt:
            continue
        txt_m = str(m["text"] or "")
        if _is_failed_msg_text(txt_m):
            member_fail_cnt[sb] += 1
            member_last_err[sb] = txt_m[:120]
        else:
            member_sub_cnt[sb] += 1
    for m in all_scope_msgs:
        if m["msg_kind"] == "health_alert" and "已判定失联" in str(m["text"] or ""):
            m_b = re.search(r"`([A-Za-z0-9_.\-]+)`\s*已判定失联[^：:\n]*[:：]\s*(.+)", str(m["text"] or ""))
            if m_b and m_b.group(1) in member_sub_cnt:
                member_last_err.setdefault(m_b.group(1), m_b.group(2).strip()[:120])

    signed_map: dict[str, dict[str, Any]] = {}
    for sr in signoff_rows:
        sb = str(sr["sender_bot"] or "")
        stxt = str(sr["text"] or "").strip()
        if "签字" in stxt:
            ts_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(sr["created_at"] or time.time())))
            ver_m = re.search(r"核验\*{0,2}\s*[:：][*\s\r\n]*([^\n]+)", stxt)
            ver_line = re.sub(r"\*+", "", ver_m.group(1)).strip()[:220] if ver_m else stxt.replace("\n", " ")[:220]
            signed_map[sb] = {"seq": int(sr["seq"]), "ts": ts_str, "verify": ver_line, "full_text": stxt}
    signed_list = [b for b, st in (sign_acks or {}).items() if st.get("state") == "signed"]
    if not signed_list:
        signed_list = list(signed_map.keys())

    fulfillment_lines: list[str] = []
    problem_lines: list[str] = []
    signoff_block_lines: list[str] = []
    for b in p_room["members"]:
        ok_n = member_sub_cnt.get(b, 0)
        fl_n = member_fail_cnt.get(b, 0)
        c_st = str((cursor_rows.get(b) or {}).get("status") or "ok")
        err_s = member_last_err.get(b) or str((cursor_rows.get(b) or {}).get("last_error") or "")
        if b in signed_list:
            sm = signed_map.get(b) or {}
            fulfillment_lines.append(f"- `{b}`：✅ 签字（有效发言 {ok_n} 条" + (f"，异常 {fl_n} 次" if fl_n else "") + "）")
            signoff_block_lines.append(f"- {b} | ✅ 签字 | {sm.get('ts', '-')} | 核验：{sm.get('verify', '已完成签字核验')}")
        else:
            why_s = err_s or ("当前状态 dead" if c_st == "dead" else ("运行期间超时/掉线未完成签字" if fl_n else "未参与最终签字"))
            fulfillment_lines.append(f"- `{b}`：❌ 未签字（有效发言 {ok_n} 条 · 失败 {fl_n} 次 · {why_s[:90]}）")
            signoff_block_lines.append(f"- {b} | ❌ 未签字/缺席 | 原因：{why_s[:140]}")
            problem_lines.append(f"- `{b}`：失败 {fl_n} 次，未完成结案签字（{why_s[:140]}）。")

    if len(signed_list) < 2:
        signoff_block_lines.append("- 注：当前有效签字不足 2 人，依 2026-11-23 铁律由在场队长/核验成员兜底结案汇报。")

    # Aggregate FULL-FIDELITY per-topic dossier across ALL topics (merging real verdicts + post-rebuttal closings + top deliverables!)
    ctx_outcomes = p_ctx.get("topic_outcomes") if isinstance(p_ctx.get("topic_outcomes"), dict) else {}
    max_msg_topic = max([int(m["topic_idx"] or 0) for m in (draft_posts + cap_verdicts + closing_posts)] + [0])
    total_items = max(len(items), max_msg_topic, 1)
    per_topic_budget = max(1800, min(3200, 18000 // total_items))
    summary_table_rows: list[str] = []
    solution_blocks: list[str] = []
    topic_dossiers: list[dict[str, str]] = []
    repaired_outcomes: list[tuple[int, dict[str, Any]]] = []

    def _score_deliverable_row(msg_row: Any) -> tuple[int, int, int]:
        txt_r = str(msg_row["text"] or "")
        cleaned_r = _clean_snippet_for_fallback_report(txt_r, 2000)
        if not cleaned_r or _is_placeholder_verdict(cleaned_r):
            return (-9999, 0, 0)
        has_table = 1 if ("|---" in cleaned_r or "|:---" in cleaned_r or cleaned_r.count("|") >= 6) else 0
        has_steps = 1 if re.search(r"(?m)^(?:\d+\.|###?\s+|[-*]\s*\[.\])", cleaned_r) else 0
        chatter_pen = len(re.findall(r"(?<![\w.])@(?!human\b|all\b)[A-Za-z][A-Za-z0-9_-]{2,24}\b", cleaned_r)) * 180 + len(re.findall(r"#\d{2,5}\b", cleaned_r)) * 90
        score = len(cleaned_r) + has_table * 550 + has_steps * 220 - chatter_pen
        kind_bonus = 1 if msg_row["msg_kind"] in ("collab_result", "speaker_post", "speaker_closing") else 0
        return (score, kind_bonus, len(txt_r))

    for tidx in range(1, total_items + 1):
        t_label = items[tidx - 1] if (tidx - 1) < len(items) else f"议题/任务 {tidx}"
        t_posts = [m for m in draft_posts if int(m["topic_idx"] or 0) == tidx]
        t_closings = [m for m in closing_posts if int(m["topic_idx"] or 0) == tidx]
        t_verd = [m for m in cap_verdicts if int(m["topic_idx"] or 0) == tidx]
        if total_items == 1:
            t_posts = t_posts or draft_posts
            t_closings = t_closings or closing_posts
            t_verd = t_verd or cap_verdicts
        c_out = str((ctx_outcomes.get(str(tidx)) or {}).get("verdict") or "")
        if _is_placeholder_verdict(c_out):
            c_out = ""

        # Prefer rich Captain/Outcome verdict per topic, ignoring stub '已核销...' / '已按讨论定案' lines when substantive verdicts exist
        real_verdicts = [v for v in t_verd if v["msg_kind"] == "captain_verdict"] or t_verd
        cap_verdicts_only = [v for v in real_verdicts if str(v["sender_bot"] or "") == cap]
        verdict_pool = cap_verdicts_only or real_verdicts
        substantive_verdicts = [
            v for v in verdict_pool
            if not _is_placeholder_verdict(str(v["text"] or ""))
            and not (len(str(v["text"] or "")) < 110 and re.match(r"^(?:\[V\]\s*)?已核销", str(v["text"] or "").strip()))
        ]
        preferred_verdict_row = (substantive_verdicts[-1] if substantive_verdicts else (verdict_pool[-1] if verdict_pool else None))
        verdict_bits: list[str] = []
        if c_out:
            vc_ctx = _clean_snippet_for_fallback_report(c_out, max(850, int(per_topic_budget * 0.55)))
            if vc_ctx and not _is_placeholder_verdict(vc_ctx):
                verdict_bits.append(vc_ctx)
        if (not verdict_bits or len("\n".join(verdict_bits)) < 120) and preferred_verdict_row is not None:
            vc_row = _clean_snippet_for_fallback_report(str(preferred_verdict_row["text"] or ""), max(850, int(per_topic_budget * 0.6)))
            if vc_row and not _is_placeholder_verdict(vc_row) and vc_row[:45] not in "".join(verdict_bits):
                verdict_bits.append(vc_row)
        merged_verdict = "\n\n".join(verdict_bits)

        # Prefer rich deliverables/tables/SOPs across closings & posts, stripping debate preambles BEFORE clipping
        valid_post_pool = [
            m for m in (t_closings + t_posts)
            if not _META_PROCESS_ITEM_RE.search(str(m["text"] or "")[:200])
        ] or (t_closings + t_posts)
        post_candidates = sorted(valid_post_pool, key=_score_deliverable_row, reverse=True)
        post_bits: list[str] = []
        seen_p_heads: set[str] = set()
        post_budget = max(900, per_topic_budget - min(len(merged_verdict), per_topic_budget // 3))
        used_post_chars = 0
        for pm in post_candidates[:2]:
            rem_post = max(450, post_budget - used_post_chars)
            if rem_post < 450 and post_bits:
                break
            pc = _clean_snippet_for_fallback_report(str(pm["text"] or ""), min(1350, rem_post))
            p_head = re.sub(r"\s+", "", pc[:50])
            if pc and p_head not in seen_p_heads and p_head != re.sub(r"\s+", "", merged_verdict[:50]):
                seen_p_heads.add(p_head)
                post_bits.append(pc)
                used_post_chars += len(pc)
        merged_posts = "\n\n".join(post_bits)

        clean_title = re.sub(r"^[🌿📋\s]*(?:议题|子任务)\s*\d+\s*[:：]\s*", "", t_label).strip()
        short_name = clean_title[:38] + ("…" if len(clean_title) > 38 else "")
        one_line = _summarize_topic_one_liner(merged_verdict, merged_posts, short_name)
        sub_meta_row = next((sr for idx_sr, sr in enumerate(sub_room_rows, 1) if _extract_sub_topic_idx(sr, idx_sr) == tidx), None)
        out_rec_existing = ctx_outcomes.get(str(tidx)) if isinstance(ctx_outcomes.get(str(tidx)), dict) else {}
        td_owner = str(out_rec_existing.get("owner") or ((sub_meta_row["captain"] if (sub_meta_row is not None and "captain" in sub_meta_row.keys()) else "")) or cap).strip()
        td_impl_st = str(out_rec_existing.get("impl_status") or "已定案（已交付汇报群）").strip()
        summary_table_rows.append(f"| {tidx} | {short_name} | {one_line.replace('|', '/')} | `{td_owner}` · {td_impl_st} |")

        if not c_out and one_line and not _is_placeholder_verdict(one_line):
            old_out = dict(out_rec_existing)
            old_out["title"] = old_out.get("title") or clean_title[:140]
            old_out["verdict"] = _clean_snippet_for_fallback_report(merged_verdict or merged_posts, 450) or one_line
            old_out["owner"] = old_out.get("owner") or td_owner
            old_out["status"] = old_out.get("status") or "done"
            repaired_outcomes.append((tidx, old_out))

        bits: list[str] = [f"### 模块 {tidx}：{clean_title[:160]}（归属：`{td_owner}`）"]
        if merged_verdict:
            bits.append("**核心定案结论**：\n" + merged_verdict)
        if merged_posts:
            bits.append("**关键方案参数与实施要点**：\n" + merged_posts)
        blk = _clip_report_text("\n\n".join(bits), per_topic_budget + 350)
        solution_blocks.append(blk)
        topic_dossiers.append({
            "tidx": str(tidx),
            "title": clean_title,
            "verdict": merged_verdict or one_line,
            "deliverable": merged_posts,
            "owner": td_owner,
            "impl_status": td_impl_st,
        })

    if repaired_outcomes:
        for r_tidx, r_obj in repaired_outcomes:
            _sync_project_context(root, p_room["project_id"], topic_outcome=(r_tidx, r_obj))

    ordered_solutions = list(solution_blocks)

    closing_decisions: list[str] = []
    for sr in signoff_rows:
        raw_sr = str(sr["text"] or "").strip()
        if _META_PROCESS_ITEM_RE.search(raw_sr) or "全量定稿项" in raw_sr or "诚实协作门禁" in raw_sr:
            continue
        stxt = _clean_snippet_for_fallback_report(raw_sr, 700)
        if len(stxt) >= 140 and not re.match(r"^@?\S+\s*✅\s*签字\s*\n\s*核验[:：]", stxt):
            closing_decisions.append(f"- **`{sr['sender_bot']}` 终审补充定案**：{stxt}")

    def _norm_dedup_key(s_in: str) -> str:
        s_k = re.sub(r"[^\w\u4e00-\u9fff]+", "", s_in.lower())
        return s_k[:48]

    accepted_fix_lines: list[str] = []
    seen_acc_keys: set[str] = set()
    for r in accepted_rows:
        c_acc = _clean_report_bullet_item(str(r["detail_text"] or r["quote_text"] or ""), 170)
        k_acc = _norm_dedup_key(c_acc)
        if len(c_acc) >= 18 and k_acc and k_acc not in seen_acc_keys and not _META_PROCESS_ITEM_RE.search(c_acc):
            seen_acc_keys.add(k_acc)
            accepted_fix_lines.append(f"- {c_acc}")
        if len(accepted_fix_lines) >= 8:
            break

    denied_process_lines: list[str] = []
    seen_den_keys: set[str] = set()
    for r in denied_rows:
        c_den = _clean_report_bullet_item(str(r["quote_text"] or r["detail_text"] or ""), 170)
        k_den = _norm_dedup_key(c_den)
        if not k_den or k_den in seen_den_keys:
            continue
        if len(c_den) >= 18 and not _META_PROCESS_ITEM_RE.search(c_den):
            seen_den_keys.add(k_den)
            denied_process_lines.append(f"- {c_den}")
        if len(denied_process_lines) >= 6:
            break

    action_items_md: list[str] = []
    seen_act_keys: set[str] = set()
    for doc_rel, doc_txt in workspace_doc_snippets:
        for ln in doc_txt.splitlines():
            st_ln = ln.strip()
            if re.match(r"^(?:-\s*\[[ xX]?\]|\d+\.)\s+\S+", st_ln) and 16 <= len(st_ln) <= 180:
                c_act = _clean_report_bullet_item(st_ln, 170)
                k_act = _norm_dedup_key(c_act)
                if c_act and k_act not in seen_act_keys:
                    seen_act_keys.add(k_act)
                    action_items_md.append(f"- {c_act}")
            if len(action_items_md) >= 5:
                break
        if len(action_items_md) >= 5:
            break
    if len(action_items_md) < 5:
        for td in topic_dossiers:
            for ln in (td["verdict"] + "\n" + td["deliverable"]).splitlines():
                st_ln = ln.strip()
                if any(kw in st_ln for kw in ("Gate", "第 0 问", "P0", "P1", "第一步", "第二步", "先", "必须", "前置", "核验")) and re.match(r"^(?:[-•*]|\d+\.|\*\*)", st_ln):
                    c_act = _clean_report_bullet_item(st_ln, 170)
                    k_act = _norm_dedup_key(c_act)
                    if len(c_act) >= 18 and k_act not in seen_act_keys and "采纳修正" not in c_act:
                        seen_act_keys.add(k_act)
                        action_items_md.append(f"- {c_act}")
                if len(action_items_md) >= 6:
                    break
            if len(action_items_md) >= 6:
                break

    total_src_chars = sum(len(b) for b in ordered_solutions) + sum(len(d[1]) for d in workspace_doc_snippets)

    final_report_text = ""
    rep_msg: dict[str, Any] | None = None
    err_note = ""
    if synthesize_with_captain:
        healthy_order: list[str] = []
        degraded_order: list[str] = []
        base_pool: list[str] = []
        priority_pref = ("claude", "chatgpt", "chatgpt-codex-new", "antigravity", "geminiweb", "googleweb", "workbuddy", "cursor", "deepseekweb")
        def _has_auth_or_hard_err(b_name: str) -> bool:
            e_txt = (member_last_err.get(b_name) or str((cursor_rows.get(b_name) or {}).get("last_error") or "")).lower()
            return any(tok in e_txt for tok in ("refresh", "logged_out", "401", "cf_wall", "unauthorized", "account could not"))
        if cap and not _has_auth_or_hard_err(cap):
            base_pool.append(cap)
        for pref_b in priority_pref:
            if pref_b in p_room["members"] and pref_b in signed_list and pref_b not in base_pool and not _has_auth_or_hard_err(pref_b):
                base_pool.append(pref_b)
        for pref_b in priority_pref:
            if pref_b in p_room["members"] and pref_b not in base_pool and not _has_auth_or_hard_err(pref_b):
                base_pool.append(pref_b)
        for mem_b in p_room["members"]:
            if mem_b not in base_pool:
                base_pool.append(mem_b)
        for cand_b in base_pool:
            c_st = str((cursor_rows.get(cand_b) or {}).get("status") or "ok")
            if c_st == "dead":
                continue
            if c_st == "degraded" or _has_auth_or_hard_err(cand_b):
                degraded_order.append(cand_b)
            else:
                healthy_order.append(cand_b)
        synth_candidates = healthy_order + degraded_order

        fair_slice = max(1400, 22000 // max(1, len(ordered_solutions)))
        fair_blocks = [_clip_report_text(b, fair_slice) for b in ordered_solutions]
        dossier_body = "\n\n".join(fair_blocks) or "（详见台账）"
        workspace_docs_md = ""
        if workspace_doc_snippets:
            workspace_docs_md = "项目工作区关键交付底稿（已落盘文件，请把核心规则/表/清单直接吸收进方案正文）：\n" + "\n\n".join(
                f"#### 文档 `{rel_p}`\n{doc_body}" for rel_p, doc_body in workspace_doc_snippets
            ) + "\n\n"
        prompt_text = (
            f"【📋 专用任务汇报群 · 向发起人交付「最终方案与结论性报告」】\n"
            f"任务群：{p_room['title']} (`{target_parent}` · 汇报子群 `{rpt_rid}`)\n"
            f"重要执行约束：以下已附完整定稿素材与工作区交付摘要；若某条代码路径/行号/实测细节仍需确认，允许只读 Read 工作区关键文件核实（禁跑耗时构建），严禁凭空编造未核验结果或伪造 ✅ 签字，请一次输出完整纯文本 Markdown 终稿。\n\n"
            f"发起人原始需求：\n{resolved_task[:750]}\n\n"
            f"已定案课题清单（共 {len(items)} 项）：\n" + ("\n".join(f"{i}. {it}" for i, it in enumerate(items, 1)) or "（详见下）") + "\n\n"
            f"各课题定案结论与实证交付素材（覆盖全部 {total_items} 项）：\n{dossier_body}\n\n"
            + workspace_docs_md
            + ("讨论中实证采纳的关键业务/技术约束纠偏（仅吸收结论要点，严禁保留 `@xxx` 互评口气）：\n" + "\n".join(accepted_fix_lines) + "\n\n" if accepted_fix_lines else "")
            + ("已被淘汰/否定的方案与原因（去重提炼）：\n" + "\n".join(denied_process_lines) + "\n\n" if denied_process_lines else "")
            + ("签字核定补充：\n" + "\n".join(closing_decisions)[:1100] + "\n\n" if closing_decisions else "")
            + f"可交付成果与参考文档：{', '.join(artifact_paths) or '无'}\n"
            + "审计附注备用素材：\n" + "\n".join(fulfillment_lines) + "\n" + "\n".join(signoff_block_lines) + "\n\n"
            "【⚠️ 交付要求 — 对标高标准 Slack 队长正式调研与方案交付报告】\n"
            "1. **结论放第一行与第一屏（占 80%+ 篇幅）**：不要在开头堆砌发言条数、掉线记录、互相肯定/反驳或占位词；第一屏必须让决策者一眼看清**最终结论 + 关键选型/渠道对比表 + 完整可落地方案与实操步骤 + P0/P1 行动清单**。\n"
            "2. **禁止元描述占位与过程流水账（命中即打回重做）**：\n"
            "   - 禁止仅写「已按讨论定案」「已完成全员发言」「已给出对照表」等空洞占位语！\n"
            "   - 严禁正文出现 `@claude`、`@workbuddy`、`#920`、`#1263`、`肯定/接受/反驳 @xxx`、`采纳修正 (a->b)`、`自我修正撤回` 等内部辩论聊天残渣！\n"
            "   - 严禁在汇报正文放「议题×每人发言打分表」（成员考核已在独立复盘子群 `ret_*`）。\n"
            "3. **硬核实操信息必须写实**：若是调研报告，必须直接写出具体平台/工具/选型名称、收益/成本/起付线/结算周期/硬性限制（如锁定期 39 天、14 天清算、地域限制、KYC 门槛）与可落地路径；若是工程方案，写出架构图、模块分工、命令与风控底线。\n"
            "4. **严格按以下「结论前置 · 方案主导」版式输出**：\n"
            "   - **第 1 行**：`已完成：<一句话直接给出最终答案与核心结论>（共 N 项课题已定案）。`\n"
            "   - **`# 📋 最终结论与完整解决方案`**\n"
            "   - **`## 🎯 一、核心最终结论（Executive Summary）`**：`📌 **最终结论**：🟢 PASS / 已定案 ...` 用 3–5 句把最终调查结果/选型答案说透，再列 `1..N` 一句话定论。\n"
            "   - **`## 📊 二、核心方案对比与选型决策矩阵`**：至少 1 张完整 Markdown 对比表格（推荐优先 / 有条件备选 / 明确淘汰，列清成本、到账/见效周期、前提门槛、主要风险）。\n"
            "   - **`## 🏗️ 三、完整可落地方案与技术/业务细则`**：将所有课题与工作区底稿（如过滤规则卡/SOP/自核清单）融合成连贯、可直接照做的完整方案（含分步流程与 `mermaid` 流程图/架构图）。\n"
            "   - **`## 🚀 四、可执行落地行动清单与待核验边界`**：按 `P0 / P1 / P2` 给出用户立刻可执行的动作、需补齐的前置条件与真实边界。\n"
            "   - **`## ⚖️ 五、已否定 / 淘汰路径（未进入最终方案）`**：条理清晰、去重后的淘汰项及淘汰硬理由。\n"
            "   - **`---`**\n"
            "   - **`## 📎 交付核验与协作审计附注`**（诚实审计、不折叠不漏项）：\n"
            "     - **`1. 完成情况`**：逐课题收口状态 + 逐成员履约事实（含 ✅ 签字发言数与 ❌ 未签字/失败真实报错）。\n"
            "     - **`2. 要看的文件`**：把独立方案文档 `" + f"`{sol_rel_path}`" + "` 放第一条，再列全部可交付工作区文件。\n"
            "     - **`3. 总结`**：`最终结论：...`（2–3 句精华定论 + 可核验实证依据）。\n"
            "     - **`4. 问题`**：客观阻塞/缺口/未验证项（仅全员无失败无未决时写「无」）。\n"
            "     - **`签字`**：原样保留上方每位成员签字行及其 `核验：` 实证。"
        )
        last_err_r = ""
        synth_deadline = time.monotonic() + 540.0
        for idx_c, cand_b in enumerate(synth_candidates[:4]):
            rem_s = synth_deadline - time.monotonic()
            if rem_s < 35.0:
                break
            call_budget = min(270.0 if idx_c == 0 else 210.0, max(35.0, rem_s))
            try:
                ok_rep, rep_msg, err_rep = await _invoke_member(
                    root, rpt_room, cand_b, prompt_text,
                    msg_kind="final_report", at_targets=["human", "all"],
                    stance="final_report",
                    timeout_override=call_budget,
                )
            except Exception as exc_inv:
                ok_rep, rep_msg, err_rep = False, None, str(exc_inv)
            raw_rep = str(rep_msg.get("text") or "").strip() if (ok_rep and rep_msg) else ""
            txt_rep = _clean_llm_final_report_output(raw_rep)
            is_bad, bad_reason = _is_bad_final_report(txt_rep, total_src_chars=total_src_chars)
            if not is_bad:
                exec_sum_fallback = "；".join(
                    _summarize_topic_one_liner(td["verdict"], td["deliverable"], td["title"])
                    for td in topic_dossiers[:4]
                ) or (p_room.get("title") or resolved_task[:120])
                txt_rep = _normalize_executive_report_structure(
                    txt_rep,
                    items=items,
                    topic_dossiers=topic_dossiers,
                    summary_table_rows=summary_table_rows,
                    ordered_solutions=ordered_solutions,
                    exec_summary_line=f"📌 **最终结论**：🟢 已完成全部 {len(items)} 项课题定案 —— {exec_sum_fallback}",
                    denied_process_lines=denied_process_lines,
                    sol_rel_path=sol_rel_path,
                    next_actions_lines=action_items_md[:5] or accepted_fix_lines[:4],
                )
                txt_rep = _ensure_report_audit_integrity(
                    txt_rep,
                    items_count=len(items),
                    members=list(p_room["members"]),
                    signed_list=signed_list,
                    err_note=f"队长 {cand_b} 执笔汇总",
                    fulfillment_lines=fulfillment_lines,
                    artifact_paths=artifact_paths,
                    exec_summary_line=exec_sum_fallback,
                    problem_lines=problem_lines,
                    signoff_block_lines=signoff_block_lines,
                )
                final_report_text = txt_rep
                if rep_msg and rep_msg.get("seq"):
                    try:
                        _, new_dual = _extract_dual_modal(
                            txt_rep,
                            msg_kind="final_report",
                            extra_visual={
                                "kind": "report_link",
                                "report_room_id": rpt_rid,
                                "parent_room_id": target_parent,
                                "captain": cand_b,
                                "finalized_count": len(items),
                                "signed": signed_list,
                                "artifact_paths": artifact_paths,
                                "solution_file": sol_rel_path,
                                "fulfillment": fulfillment_lines,
                                "signoffs": signoff_block_lines,
                                "problems": problem_lines,
                            },
                        )
                    except Exception:
                        new_dual = {}
                    with _db(root) as con:
                        if new_dual:
                            con.execute(
                                "UPDATE messages SET text = ?, dual_json = ? WHERE room_id = ? AND seq = ?",
                                (txt_rep, json.dumps(new_dual, ensure_ascii=False), rpt_rid, int(rep_msg["seq"])),
                            )
                        elif txt_rep != raw_rep:
                            con.execute("UPDATE messages SET text = ? WHERE room_id = ? AND seq = ?", (txt_rep, rpt_rid, int(rep_msg["seq"])))
                cap = cand_b
                break
            if rep_msg and rep_msg.get("seq"):
                with _db(root) as con:
                    con.execute("DELETE FROM messages WHERE room_id = ? AND seq = ? AND msg_kind = 'final_report'", (rpt_rid, int(rep_msg["seq"])))
            last_err_r = err_rep or bad_reason or "N/A"
        if not final_report_text:
            err_note = f"队长模型汇总未返回（{last_err_r}），已按结论前置方案模板从各课题定案整编"
    else:
        err_note = "已按结论前置方案模板从各课题定案正文整编"

    if not final_report_text:
        all_done = len(items) > 0 and (len(signed_list) > 0 or len(topic_dossiers) > 0)
        verdict_pill = "🟢 PASS / 已定案收口" if len(signed_list) >= 2 else "🟡 WARN / 结构化整编定案"
        lead_takeaways = "；".join(
            _summarize_topic_one_liner(td["verdict"], td["deliverable"], td["title"])
            for td in topic_dossiers[:3]
        )
        first_line = (
            f"已完成：{p_room['title']}——{_summarize_topic_one_liner(topic_dossiers[0]['verdict'], topic_dossiers[0]['deliverable'], p_room['title'])}（共 {len(items)} 项课题已定案）。"
            if (all_done and topic_dossiers) else
            f"未完成：{p_room['title']}，尚缺足够定稿项或签字收口。"
        )
        clean_goal = re.sub(r"^(?:@[A-Za-z0-9_-]+\s+)+", "", resolved_task).strip()
        exec_summary_line = (
            f"📌 **最终结论**：{verdict_pill} —— 围绕「{p_room['title']}」（{clean_goal[:110].replace(chr(10), ' ')}），已完成全部 {len(items)} 项核心课题研判与定案：\n"
            + ("\n".join(f"  {i}. {td['title'][:36]} → {_summarize_topic_one_liner(td['verdict'], td['deliverable'], td['title'])}" for i, td in enumerate(topic_dossiers, 1)))
        )
        table_md = "\n".join([
            "| 序号 | 课题 / 模块 | 核心定案结论 | 归属与状态 |",
            "| :---: | --- | --- | :---: |",
            *summary_table_rows,
        ])
        full_modules_md = "\n\n".join(ordered_solutions) if ordered_solutions else "（各子课题定案正文为空，请查看群聊台账）"
        if workspace_doc_snippets:
            full_modules_md += "\n\n### 工作区核心交付底稿摘编\n" + "\n\n".join(
                f"#### `{rel_p}`\n{doc_body}" for rel_p, doc_body in workspace_doc_snippets[:2]
            )
        if closing_decisions:
            full_modules_md += "\n\n### 终审补充定案\n" + "\n".join(closing_decisions)
        next_actions_md = "\n".join([
            f"- 查阅或导出完整方案文档：`{sol_rel_path}`。",
            *(action_items_md[:5] if action_items_md else (accepted_fix_lines[:4] if accepted_fix_lines else ["- 按上述分模块硬约束与推荐选型执行落地验证。"])),
        ])
        final_report_text = "\n".join([
            first_line,
            "",
            "# 📋 最终结论与完整解决方案",
            "",
            "## 🎯 一、核心最终结论（Executive Summary）",
            exec_summary_line,
            "",
            "## 📊 二、各课题定案决策速览表",
            table_md,
            "",
            "## 🏗️ 三、完整解决方案与核心定案内容",
            full_modules_md,
            "",
            "## 🚀 四、行动建议与核验要点",
            next_actions_md,
            "",
            "## ⚖️ 五、已否定 / 未采纳路径",
            *([*denied_process_lines] if denied_process_lines else ["- 讨论过程中的误判/过宽推论均已在子群纠偏并剔除，未进入上述最终方案。"]),
            "",
            "---",
            "",
            "## 📎 交付核验与协作审计附注",
            "",
            "1. 完成情况",
            f"- 定稿课题（共 {len(items)} 项）：" + ("；".join(f"项{i} 已定案" for i in range(1, len(items) + 1)) or "已完成") + f"（有效签字 `{len(signed_list)}/{len(p_room['members'])}` 人 · {err_note}）",
            *fulfillment_lines,
            "",
            "2. 要看的文件",
            *([f"- `{ap}`" for ap in artifact_paths] if artifact_paths else ["- （无额外磁盘文件）"]),
            "",
            "3. 总结",
            f"最终结论：{exec_summary_line}",
            "",
            "4. 问题",
            *([*problem_lines] if problem_lines else ["- 无。"]),
            "",
            "签字",
            *signoff_block_lines,
        ])
        rep_msg = append_message(
            root, rpt_rid, cap, final_report_text,
            at_targets=["human", "all"], msg_kind="final_report",
            stance="final_report",
            extra_visual={
                "kind": "report_link",
                "report_room_id": rpt_rid,
                "parent_room_id": target_parent,
                "captain": cap,
                "finalized_count": len(items),
                "signed": signed_list,
                "artifact_paths": artifact_paths,
                "solution_file": sol_rel_path,
                "fulfillment": fulfillment_lines,
                "signoffs": signoff_block_lines,
                "problems": problem_lines,
            },
        )

    # Append deterministic subroom traceability table so report & FINAL_SOLUTION always close the evidence chain
    trace_md = _build_topic_trace_markdown(target_parent, sub_room_rows, all_scope_msgs, topic_dossiers, topic_outcomes=ctx_outcomes)
    if trace_md and "议题结论溯源与证据链闭环表" not in final_report_text:
        final_report_text = final_report_text.rstrip() + "\n\n" + trace_md + "\n"
        if rep_msg and rep_msg.get("seq"):
            try:
                with _db(root) as con:
                    con.execute("UPDATE messages SET text = ? WHERE room_id = ? AND seq = ?", (final_report_text, rpt_rid, int(rep_msg["seq"])))
            except Exception:
                pass

    # Persist standalone clean deliverable solution markdown file for direct download/reading
    sol_abs_path = root / sol_rel_path
    try:
        sol_abs_path.parent.mkdir(parents=True, exist_ok=True)
        sol_body = _extract_solution_document_body(final_report_text)
        if trace_md and "议题结论溯源与证据链闭环表" not in sol_body:
            sol_body = sol_body.rstrip() + "\n\n" + trace_md + "\n"
        sol_header = (
            f"<!-- Generated by AI Group Chat Report Engine · Room {target_parent} · Report {rpt_rid} · Captain {cap} -->\n\n"
        )
        tmp_sol = sol_abs_path.with_suffix(".tmp")
        tmp_sol.write_text(sol_header + sol_body, encoding="utf-8")
        tmp_sol.replace(sol_abs_path)
    except OSError:
        pass

    # Mark report sub-room done and sync project context
    with _db(root) as con:
        con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (time.time(), rpt_rid))
    _update_progress(root, rpt_rid, phase="done", topic=len(items), total_topics=len(items), note="任务最终方案报告已归档", percent=100)
    _sync_project_context(
        root, p_room["project_id"],
        goal=resolved_task,
        finalized_items=items or None,
        artifacts=artifact_paths or None,
        report_room_id=rpt_rid,
        final_solution_path=sol_rel_path,
        subroom_entry=(rpt_rid, {
            "title": rpt_room["title"],
            "kind": "report",
            "slot_name": rpt_room["slot_name"],
            "captain": cap,
            "status": "done",
        }),
    )

    # Emit clickable link & executive report summary inside parent room
    if refresh:
        with _db(root) as con:
            con.execute("DELETE FROM messages WHERE room_id = ? AND msg_kind = 'final_report'", (target_parent,))
    parent_link_msg = append_message(
        root, target_parent, cap,
        final_report_text if synthesize_with_captain else (
            f"@human 📋 **已生成最终方案与结论报告子群 `{rpt_rid}`**（负责人：队长 `{cap}` · 涵盖 {len(items)} 项课题 · 独立交付文档 `{sol_rel_path}`），点击下方按钮直达阅读完整方案。"
        ),
        at_targets=["human", "all"],
        msg_kind="final_report",
        stance="final_report",
        extra_visual={
            "kind": "report_link",
            "report_room_id": rpt_rid,
            "captain": cap,
            "finalized_count": len(items),
            "signed": signed_list,
            "artifact_paths": artifact_paths,
            "solution_file": sol_rel_path,
        },
    )
    if ledger_lines is not None:
        ledger_lines.append("\n## 最终汇总汇报与定案结论 (汇报子群 " + rpt_rid + ")\n" + final_report_text)
    return {
        "ok": True,
        "parent_room_id": target_parent,
        "report_room_id": rpt_rid,
        "captain": cap,
        "final_report": final_report_text,
        "final_report_seq": int(parent_link_msg["seq"]) if parent_link_msg else 0,
        "report_msg_seq": int(rep_msg["seq"]) if rep_msg else 0,
        "artifact_paths": artifact_paths,
        "solution_file": sol_rel_path,
        "signed": signed_list,
    }



async def run_report_room_turn(
    root: Path,
    room_id: str,
    user_text: str,
    *,
    revise_report: bool | None = None,
    implement_solution: bool | None = None,
) -> dict[str, Any]:
    """Handle interactive human Q&A, code/evidence verification, and live report revision inside a report subroom (rpt_*)."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    if str(room.get("kind") or "") != "report":
        return await run_casual_turn_with_stall(root, room_id, user_text)

    t0 = time.time()
    msgs_existing = detail.get("messages") or []
    latest_human_seq = next((int(m["seq"]) for m in reversed(msgs_existing) if m.get("msg_kind") == "human"), 0)
    latest_rep_msg = next((m for m in reversed(msgs_existing) if m.get("msg_kind") == "final_report" and str(m.get("text") or "").strip()), None)
    parent_rid = str(room.get("parent_id") or "").strip()
    parent_detail = get_room_detail(root, parent_rid) if parent_rid else None
    p_room = (parent_detail or {}).get("room") or room
    target_parent = parent_rid or room_id

    cap, members, _ = _sync_live_room(root, room_id, room)
    artifact_paths = list(detail.get("artifact_paths") or [])
    if not artifact_paths:
        artifact_paths = _collect_room_artifact_paths(root, room)
    sol_rel_path = str(
        (root / "workspace" / "group_projects" / room["project_id"] / f"FINAL_SOLUTION_{target_parent}.md").relative_to(root)
    )
    if sol_rel_path not in artifact_paths:
        artifact_paths.insert(0, sol_rel_path)

    cur_report_text = str((latest_rep_msg or {}).get("text") or "").strip()
    if not cur_report_text:
        sol_abs = root / sol_rel_path
        if sol_abs.is_file():
            cur_report_text = sol_abs.read_text(encoding="utf-8", errors="ignore").strip()

    is_revision = bool(revise_report) if revise_report is not None else bool(_REPORT_REVISE_INTENT_RE.search(user_text or ""))
    if implement_solution is not None:
        is_implement = bool(implement_solution)
    else:
        is_implement = (
            not is_revision
            and bool(_REPORT_IMPLEMENT_INTENT_RE.search(user_text or ""))
            and not bool(_REPORT_STATUS_QUERY_RE.search(user_text or ""))
        )

    explicit_targets = _parse_at_targets(root, user_text or "", members)
    priority_pref = ("claude", "chatgpt", "chatgpt-codex-new", "antigravity", "geminiweb", "googleweb", "workbuddy", "cursor", "deepseekweb")
    if is_implement:
        impl_pref = ("workbuddy", "claude", "antigravity", "chatgpt", "cursor", "chatgpt-codex-new", "geminiweb", "googleweb", "deepseekweb")
        impl_cands: list[str] = []
        for t in explicit_targets:
            if t in members and t not in impl_cands:
                impl_cands.append(t)
        for pb in impl_pref:
            if pb in members and pb not in impl_cands:
                impl_cands.append(pb)
        if cap and cap not in impl_cands:
            impl_cands.append(cap)
        for m in members:
            if m not in impl_cands:
                impl_cands.append(m)
        live_impl, dead_skipped = _filter_alive_bots(root, room_id, impl_cands)
        targets = live_impl[:1] or (impl_cands[:1] if impl_cands else ([cap] if cap else []))
    elif is_revision:
        cand_pool: list[str] = []
        for t in explicit_targets:
            if t in members and t not in cand_pool:
                cand_pool.append(t)
        if cap and cap not in cand_pool:
            cand_pool.append(cap)
        for pb in priority_pref:
            if pb in members and pb not in cand_pool:
                cand_pool.append(pb)
        for m in members:
            if m not in cand_pool:
                cand_pool.append(m)
        live_cands, dead_skipped = _filter_alive_bots(root, room_id, cand_pool)
        targets = live_cands[:1] or (cand_pool[:1] if cand_pool else ([cap] if cap else []))
    else:
        if explicit_targets == ["all"]:
            req_bots = list(members)
        elif explicit_targets:
            req_bots = [t for t in explicit_targets if t in members] or [cap]
        else:
            req_bots = [cap] if cap else list(members[:1])
        live_req, dead_skipped = _filter_alive_bots(root, room_id, req_bots)
        if not live_req:
            fallback_pool = [b for b in priority_pref if b in members] + [m for m in members if m not in priority_pref]
            live_fb, _ = _filter_alive_bots(root, room_id, fallback_pool)
            live_req = live_fb[:1] or (fallback_pool[:1] if fallback_pool else req_bots[:1])
        targets = live_req

    if dead_skipped:
        dead_str = "、".join(dead_skipped)
        tgt_str = "、".join(targets)
        append_message(
            root, room_id, "system",
            f"⚠️ **汇报子群对话提示**：原指派/失联成员 `{dead_str}` 当前不可用，已自动路由至存活执笔/专业席位 `{tgt_str}`。",
            msg_kind="health_alert",
        )

    recent_qa_lines: list[str] = []
    for m in msgs_existing[-10:]:
        if m.get("msg_kind") == "final_report":
            continue
        sb = str(m.get("sender_bot") or "")
        txt_m = str(m.get("text") or "").strip()
        if txt_m and sb not in ("system",):
            seq_m = m["seq"]
            clip_m = _clip_report_text(txt_m, 420)
            recent_qa_lines.append(f"- [#{seq_m} {sb}]: {clip_m}")
    recent_qa_md = "\n".join(recent_qa_lines) if recent_qa_lines else "（首轮追问）"
    rep_clip = _clip_report_text(cur_report_text, 10500) if cur_report_text else "（当前汇报群尚未归档正式报告）"
    artifacts_md = "\n".join(f"- `{ap}`" for ap in artifact_paths) if artifact_paths else "- （暂无）"

    with _db(root) as con:
        con.execute("UPDATE rooms SET status = 'running', updated_at = ? WHERE room_id = ?", (time.time(), room_id))
    stall_id = _open_wait_stall(root, room_id, "human", targets)
    acks: dict[str, Any] = {}
    revised_report_text = ""
    revised_seq = 0

    try:
        if is_revision:
            audit_bundle = _collect_parent_audit_bundle(root, target_parent, p_room)
            items = audit_bundle["items"]
            signed_list = audit_bundle["signed_list"]
            fulfillment_lines = audit_bundle["fulfillment_lines"]
            problem_lines = audit_bundle["problem_lines"]
            signoff_block_lines = audit_bundle["signoff_block_lines"]
            b_artifacts = audit_bundle["artifact_paths"] or artifact_paths
            b_sol_rel = audit_bundle["sol_rel_path"] or sol_rel_path
            b_art_md = "\n".join(f"- `{ap}`" for ap in b_artifacts)

            revise_prompt = (
                f"【📋 专用任务汇报群 · 按发起人指令修订并输出更新后的完整任务汇报】\n"
                f"汇报子群 `{room_id}` · 关联主群 `{target_parent}` · 独立交付文件 `{b_sol_rel}`\n\n"
                f"发起人最新修订指令：\n{user_text}\n\n"
                f"近期汇报群追问与补充上下文：\n{recent_qa_md}\n\n"
                f"当前已归档终稿（请在其基础上吸收上述修订指令与最新实证，保持深度与可核验性）：\n{rep_clip}\n\n"
                f"可交付成果路径：\n{b_art_md}\n\n"
                f"审计附注真实素材（修订终稿中禁止丢弃或伪造）：\n"
                + "\n".join(fulfillment_lines) + "\n" + "\n".join(signoff_block_lines) + "\n\n"
                "重要执行约束：若指令涉及代码/文件/测试核实，允许只读 Read 相关文件确认真实行号与事实；严禁输出 `[V]`/`Title:` 协议头；禁止元描述占位；"
                "请直接输出修订后的完整报告（首行 `已完成：...` 或 `未完成：...`，含 `# 📋 最终结论与完整解决方案` 与 `## 📎 交付核验与协作审计附注`）。"
            )
            fb_cands = list(targets)
            for pb in [cap, *priority_pref, *members]:
                if pb and pb in members and pb not in fb_cands:
                    fb_cands.append(pb)
            live_fb_cands, _ = _filter_alive_bots(root, room_id, fb_cands)
            run_cands = live_fb_cands[:3] or fb_cands[:2]
            last_rev_err = ""
            p_title = str(p_room.get("title") or "")
            for cand_b in run_cands:
                bt0 = time.time()
                ok_r, rep_m, err_r = await _invoke_member(
                    root, room, cand_b, revise_prompt,
                    msg_kind="final_report", at_targets=["human", "all"],
                    root_seq=latest_human_seq, stance="final_report",
                    timeout_override=300.0,
                )
                raw_r = str(rep_m.get("text") or "").strip() if (ok_r and rep_m) else ""
                cleaned_r = _clean_llm_final_report_output(raw_r)
                bad_r, bad_why = _is_bad_final_report(cleaned_r, total_src_chars=max(900, len(cur_report_text)))
                if not bad_r:
                    final_txt = _ensure_report_audit_integrity(
                        cleaned_r,
                        items_count=len(items),
                        members=list(p_room["members"]),
                        signed_list=signed_list,
                        err_note=f"队长 {cand_b} 按发起人指令在线修订",
                        fulfillment_lines=fulfillment_lines,
                        artifact_paths=b_artifacts,
                        exec_summary_line=f"{p_title}（已按人类追问指令修订更新）",
                        problem_lines=problem_lines,
                        signoff_block_lines=signoff_block_lines,
                    )
                    revised_report_text = final_txt
                    revised_seq = int(rep_m["seq"]) if rep_m and rep_m.get("seq") else 0
                    if revised_seq:
                        try:
                            _, new_dual = _extract_dual_modal(
                                final_txt,
                                msg_kind="final_report",
                                extra_visual={
                                    "kind": "report_link",
                                    "report_room_id": room_id,
                                    "parent_room_id": target_parent,
                                    "captain": cand_b,
                                    "finalized_count": len(items),
                                    "signed": signed_list,
                                    "artifact_paths": b_artifacts,
                                    "solution_file": b_sol_rel,
                                    "fulfillment": fulfillment_lines,
                                    "signoffs": signoff_block_lines,
                                    "problems": problem_lines,
                                    "revised": True,
                                },
                            )
                        except Exception:
                            new_dual = {}
                        with _db(root) as con:
                            if new_dual:
                                con.execute(
                                    "UPDATE messages SET text = ?, dual_json = ? WHERE room_id = ? AND seq = ?",
                                    (final_txt, json.dumps(new_dual, ensure_ascii=False), room_id, revised_seq),
                                )
                            else:
                                con.execute("UPDATE messages SET text = ? WHERE room_id = ? AND seq = ?", (final_txt, room_id, revised_seq))
                    sol_abs = root / b_sol_rel
                    try:
                        sol_abs.parent.mkdir(parents=True, exist_ok=True)
                        sol_body = _extract_solution_document_body(final_txt)
                        sol_header = f"<!-- Updated by AI Group Chat Report Dialogue · Room {target_parent} · Report {room_id} · Captain {cand_b} -->\n\n"
                        tmp_s = sol_abs.with_suffix(".tmp")
                        tmp_s.write_text(sol_header + sol_body, encoding="utf-8")
                        tmp_s.replace(sol_abs)
                    except OSError:
                        pass
                    _sync_project_context(
                        root, room["project_id"],
                        artifacts=b_artifacts or None,
                        report_room_id=room_id,
                        final_solution_path=b_sol_rel,
                    )
                    if parent_rid:
                        append_message(
                            root, parent_rid, cand_b, final_txt,
                            at_targets=["human", "all"], msg_kind="final_report",
                            stance="final_report",
                            extra_visual={
                                "kind": "report_link",
                                "report_room_id": room_id,
                                "parent_room_id": parent_rid,
                                "captain": cand_b,
                                "finalized_count": len(items),
                                "signed": signed_list,
                                "artifact_paths": b_artifacts,
                                "solution_file": b_sol_rel,
                                "revised": True,
                            },
                        )
                    acks[cand_b] = {"state": "done", "latency_s": round(time.time() - bt0, 2), "msg_seq": revised_seq, "error": ""}
                    break
                if rep_m and rep_m.get("seq"):
                    with _db(root) as con:
                        con.execute("DELETE FROM messages WHERE room_id = ? AND seq = ? AND msg_kind = 'final_report'", (room_id, int(rep_m["seq"])))
                last_rev_err = err_r or bad_why or "revision_rejected"
                acks[cand_b] = {"state": "dropped", "latency_s": round(time.time() - bt0, 2), "msg_seq": 0, "error": last_rev_err}
            if not revised_report_text:
                err_display = last_rev_err or "模型未返回合规正文"
                append_message(
                    root, room_id, "system",
                    f"⚠️ 汇报修订未能产出有效终稿（{err_display}），请补充更具体指示或切换队长后重试。",
                    msg_kind="health_alert",
                )
        elif is_implement:
            sol_clip = _clip_report_text(cur_report_text, 7500)
            impl_prompt = (
                f"【⚙️ 正式落地执行指令 · 将已定案方案真正落盘实现并验证】\n"
                f"汇报群 `{room_id}` · 关联主群 `{target_parent}` · 工作区 `{_room_dir(root, room['project_id'])}`\n\n"
                f"发起人 @human 落地指令：\n{user_text}\n\n"
                f"已锁定工作区文件 / 产出：\n{artifacts_md}\n\n"
                f"定案解决方案基准（`{sol_rel_path}`）：\n{sol_clip or '（请先读取相关定案文档及工作区代码）'}\n\n"
                "强制执行规则：\n"
                "1. 你当前具备完整本地工具执行权限（DSH 或原生读写执行能力）；**严禁**回复“无仓库权限/只能给建议/请人工修改”。\n"
                "2. 请立刻检查目标代码/配置 -> 完成真实修改落盘 -> 执行对应单测/语法检查/编译构建验证。\n"
                "3. 第一行 `@human`，正文严格列出：`实际修改文件清单`、`关键改动摘要`、`实测命令与真实输出/退出码`、`若存在真实外部阻塞则明示精确报错`。"
            )
            impl_done = False
            impl_last_err = ""
            impl_pref_fb = [b for b in targets]
            for extra_b in ("workbuddy", "claude", "antigravity", "chatgpt", "cursor"):
                if extra_b in members and extra_b not in impl_pref_fb:
                    impl_pref_fb.append(extra_b)
            live_impl_cands, _ = _filter_alive_bots(root, room_id, impl_pref_fb)
            for idx_ib, cand_impl in enumerate((live_impl_cands or targets)[:3]):
                bt0 = time.time()
                prompt_ib = impl_prompt if idx_ib == 0 else (impl_prompt + f"\n\n（备注：前序席位未完成落地 `{impl_last_err[:120]}`，由你接管真正修改与测试验证。）")
                ok_i, msg_i, err_i = await _invoke_member(
                    root, room, cand_impl, prompt_ib,
                    msg_kind="collab_result", at_targets=["human", cap] if cap and cap != cand_impl else ["human"],
                    reply_to_seq=latest_human_seq, root_seq=latest_human_seq,
                    timeout_override=420.0,
                    require_tools=True,
                )
                if ok_i and msg_i and not _is_failed_msg_text(str(msg_i.get("text") or "")):
                    txt_i = str(msg_i.get("text") or "")
                    refusal_like = any(k in txt_i for k in ("没有访问代码仓库的权限", "没有仓库执行权限", "只能只读", "无法修改本地文件", "无权修改"))
                    if refusal_like and idx_ib + 1 < len((live_impl_cands or targets)[:3]):
                        impl_last_err = f"{cand_impl} 仍推诿只读未执行"
                        acks[cand_impl] = {"state": "rejected_readonly", "latency_s": round(time.time() - bt0, 2), "msg_seq": int(msg_i.get("seq") or 0), "error": impl_last_err}
                        continue
                    new_arts = _extract_artifact_paths(txt_i)
                    _sync_project_context(root, room["project_id"], artifacts=new_arts or None, report_room_id=room_id)
                    if parent_rid:
                        append_message(
                            root, parent_rid, cand_impl,
                            f"⚙️ **汇报群已分派并回传落地执行结果**（由 `{cand_impl}` 执笔/落地）：\n{_clip_report_text(txt_i, 1800)}",
                            at_targets=["human"], msg_kind="collab_result",
                        )
                    acks[cand_impl] = {"state": "done", "latency_s": round(time.time() - bt0, 2), "msg_seq": int(msg_i.get("seq") or 0), "error": ""}
                    impl_done = True
                    break
                impl_last_err = str(err_i or "implement_failed")
                acks[cand_impl] = {"state": "dropped", "latency_s": round(time.time() - bt0, 2), "msg_seq": 0, "error": impl_last_err}
            if not impl_done:
                append_message(
                    root, room_id, "system",
                    f"⚠️ 落地执行派工未能由存活工具席位完成（{impl_last_err or '全部工具席位未完成有效改动'}），请指定具工具权限席位（如 `workbuddy`/`claude`/`chatgpt`）重试。",
                    msg_kind="health_alert",
                )
        else:
            art_cnt = len(artifact_paths)
            qa_prompt = (
                f"【汇报子群交互追问 · 面向发起人 @human 精准核查与答疑】\n"
                f"汇报群 `{room_id}`（关联主群 `{target_parent}` · 工作区交付文件数 `{art_cnt}`）\n\n"
                f"发起人当前提问/指令：\n{user_text}\n\n"
                f"可核查工作区交付文件列表：\n{artifacts_md}\n\n"
                f"近期追问对话记录：\n{recent_qa_md}\n\n"
                f"当前已归档任务汇报终稿参考：\n{rep_clip}\n\n"
                "执行要求：请以高信息密度直接回答 @human；涉及源码/架构/脚本必须核查并标出 `file:line` 或实际命令与观察结果；"
                "未验证或失败成员请诚实说明真实状态；第一行请直接 `@human`（必要时 `@其他协作成员`）作答。"
            )
            async def _ask_qa_bot(bot: str) -> None:
                bt0 = time.time()
                ok_q, q_msg, err_q = await _invoke_member(
                    root, room, bot, qa_prompt,
                    msg_kind="chat", at_targets=["human"],
                    reply_to_seq=latest_human_seq, root_seq=latest_human_seq,
                    timeout_override=270.0,
                )
                if not ok_q and len(targets) == 1:
                    fb_list = [pb for pb in [cap, *priority_pref, *members] if pb in members and pb != bot]
                    live_fbs, _ = _filter_alive_bots(root, room_id, fb_list)
                    for fb in live_fbs[:1]:
                        err_clip = str(err_q or "")[:100]
                        ok_q, q_msg, err_q = await _invoke_member(
                            root, room, fb,
                            qa_prompt + f"\n（注：原席位 `{bot}` 调用失败：{err_clip}，由你接管作答并如实告知）",
                            msg_kind="chat", at_targets=["human"],
                            reply_to_seq=latest_human_seq, root_seq=latest_human_seq,
                            timeout_override=270.0,
                        )
                        if ok_q:
                            acks[fb] = {"state": "replied", "latency_s": round(time.time() - bt0, 2), "msg_seq": int(q_msg["seq"]) if q_msg else 0, "error": ""}
                            return
                acks[bot] = {
                    "state": "replied" if ok_q else "dropped",
                    "latency_s": round(time.time() - bt0, 2),
                    "msg_seq": int(q_msg["seq"]) if (ok_q and q_msg) else 0,
                    "error": err_q,
                }
            await asyncio.gather(*(_ask_qa_bot(b) for b in targets))
    finally:
        _finish_wait_stall(root, stall_id, acks)
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (time.time(), room_id))

    return {
        "ok": True,
        "room_id": room_id,
        "mode": "revise" if is_revision else "qa",
        "stall_id": stall_id,
        "elapsed_s": round(time.time() - t0, 2),
        "acks": acks,
        "dead_skipped": dead_skipped,
        "revised": bool(revised_report_text),
        "revised_seq": revised_seq,
    }


async def run_orchestrated_workflow(
    root: Path,
    room_id: str,
    task_text: str,
    *,
    mode: str = "debate",
    topics: list[str] | None = None,
    resume_checkpoint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute Breakdown -> Per-Topic/Subtask Isolated Subrooms (Shared Project Memory) -> Report Subroom -> Retro Subroom."""
    with _db(root) as con:
        con.execute("UPDATE rooms SET status = 'running', mode = ? WHERE room_id = ?", (mode, room_id))

    detail = get_room_detail(root, room_id)
    room = detail["room"]
    settings = _normalize_room_settings(room.get("settings") or {})
    listen_mode = settings["listen_mode"]
    all_hear = (listen_mode == "all_hear_all")

    msgs_existing = detail.get("messages") or []
    task_root_seq = next((int(m["seq"]) for m in reversed(msgs_existing) if m.get("msg_kind") == "human"), 0)

    cap, members, raw_peers = _sync_live_room(root, room_id, room)
    peers, dead_peers = _filter_alive_bots(root, room_id, raw_peers)
    if dead_peers:
        append_message(
            root, room_id, "system",
            f"⚠️ 编排开局已屏蔽 `dead` 成员 `{'、'.join(dead_peers)}`，仅调度存活 peers `{', '.join(peers) or cap}`。",
            msg_kind="health_alert",
        )
    max_depth = DEPTH_MAP.get(room["depth_level"], 32)
    ledger_path = root / "workspace" / f"WEB_{mode.upper()}_{room_id}.md"
    ledger_lines = [f"# {mode.upper()} 台账 · {room['title']} ({room_id})", f"队长: {cap} · 订阅模式: {listen_mode} · 深度上限: {max_depth}", f"原题: {task_text}", ""]
    _sync_project_context(root, room["project_id"], root_room_id=room_id, root_title=room["title"], goal=task_text, mode=mode)

    ckpt: dict[str, Any] = dict(resume_checkpoint or {})
    ckpt.setdefault("task_text", task_text)
    ckpt.setdefault("mode", mode)
    ckpt.setdefault("topic_subrooms", {})
    completed_topics: set[int] = set(int(x) for x in (ckpt.get("completed_topics") or []))
    completed_collab: set[int] = set(int(x) for x in (ckpt.get("completed_collab") or []))
    last_percent = 10

    try:
        pre_topics = [t.strip() for t in (topics or []) if t.strip()]
        resumed_items = [str(x).strip() for x in (ckpt.get("finalized_items") or []) if str(x).strip()]

        if resumed_items and ckpt.get("phase") not in ("", "idle", "awaiting_breakdown", "awaiting_supplements"):
            finalized_items = resumed_items
            ledger_lines.append(f"## 👑 队长交接续跑（{cap}）\n- 继承锁定清单（共 {len(finalized_items)} 项），跳过重复拆分。")
        else:
            last_percent = 10
            ckpt["phase"] = "awaiting_breakdown"
            _update_progress(root, room_id, phase="awaiting_breakdown", note=f"队长 {cap} 正在拆分议题/子任务", percent=10, checkpoint=ckpt)
            if len(pre_topics) >= 2:
                split_items = pre_topics
                split_msg_txt = f"@all 【队长即时拆分（共 {len(split_items)} 项）】\n" + "\n".join(f"议题：{it}" for it in split_items)
                bd_msg = append_message(root, room_id, cap, split_msg_txt, at_targets=["all"], msg_kind="breakdown", root_seq=task_root_seq)
            else:
                ok_cap, bd_msg, err_cap = await _invoke_member(
                    root, room, cap,
                    f"你是队长（禁止 `@{cap}` 自艾特），原题：{task_text}\n第一行先写 `@all`，再拆成至少 2 个独立{'子任务' if mode == 'collab' else '议题'}（每行 `{'子任务' if mode == 'collab' else '议题'}：<具体内容>`），不要自己写结论。",
                    msg_kind="breakdown", at_targets=["all"], root_seq=task_root_seq,
                    require_at=True, at_hint="@all",
                )
                cap, members, raw_peers = _sync_live_room(root, room_id, room)
                peers, _ = _filter_alive_bots(root, room_id, raw_peers)
                split_items = _split_topics_from_text(bd_msg["text"] if bd_msg else "") if ok_cap else []
                if not ok_cap:
                    cap = await _promote_vice_captain_if_needed(root, room, err_cap or "captain breakdown failed")
                    cap, members, raw_peers = _sync_live_room(root, room_id, room)
                    peers, _ = _filter_alive_bots(root, room_id, raw_peers)
                if len(split_items) < 2:
                    split_items = [f"{task_text} · 议题 1（方案与架构论证）", f"{task_text} · 议题 2（边界条件与风险审查）"]

            cap, members, raw_peers = _sync_live_room(root, room_id, room)
            peers, _ = _filter_alive_bots(root, room_id, raw_peers)
            last_percent = 20
            ckpt.update({"phase": "awaiting_supplements", "split_items": split_items})
            _update_progress(root, room_id, phase="awaiting_supplements", note=f"@all 卡座征求补充（{len(split_items)}项）", percent=20, checkpoint=ckpt)
            stall_sup = _open_wait_stall(root, room_id, cap, peers or members)
            sup_acks: dict[str, Any] = {}
            sup_proposed: list[tuple[str, str, int, list[int]]] = []
            sup_msgs: list[dict[str, Any]] = []
            if peers:
                listed = "\n".join(f"{i}. {it}" for i, it in enumerate(split_items, 1))
                bd_seq = int(bd_msg["seq"]) if bd_msg else task_root_seq

                async def _ask_sup(b: str):
                    bt0 = time.time()
                    cur_cap = room["captain"]
                    ok, msg, err = await _invoke_member(
                        root, room, b,
                        f"【@all 卡座征求补充】原题：{task_text}\n队长已拆分：\n{listed}\n第一行必须先写 `@{cur_cap}`，再回复未覆盖项（每行 `补充：<内容>`）或先拆点确认写 `没问题`（带否定穷尽说明）。",
                        msg_kind="supplement", at_targets=[cur_cap], reply_to_seq=bd_seq, root_seq=task_root_seq,
                        pin_focus_seqs=[bd_seq] if bd_seq else None,
                        require_at=True, at_hint=f"@{cur_cap}",
                    )
                    sup_acks[b] = {"state": "replied" if ok else "dropped", "latency_s": round(time.time() - bt0, 2), "msg_seq": msg["seq"] if msg else 0}
                    if ok and msg:
                        sup_msgs.append(msg)
                        info = _record_interaction_events(root, room, msg, default_to_bot=cur_cap, mode_hint=mode)
                        for extra in _split_topics_from_text(msg["text"]):
                            sup_proposed.append((b, extra, msg["seq"], info["event_ids"]))

                await asyncio.gather(*(_ask_sup(b) for b in peers))
            _finish_wait_stall(root, stall_sup, sup_acks)

            if all_hear and len(sup_msgs) > 1:
                w_sup, p_sup = await _run_peer_hearing_wave(
                    root, room,
                    source_msgs=sup_msgs,
                    root_seq=task_root_seq,
                    topic_idx=0,
                    round_no=1,
                    phase_label="全员听取成员补充 · 互评建议",
                    msg_kind="peer_hearing",
                )
                if p_sup:
                    await _run_target_closings(
                        root, room, event_ids=p_sup, root_seq=task_root_seq, topic_idx=0, round_no=1, msg_kind="speaker_closing",
                    )

            cap, members, raw_peers = _sync_live_room(root, room_id, room)
            peers, _ = _filter_alive_bots(root, room_id, raw_peers)
            finalized_items = list(split_items)
            if sup_proposed:
                sup_lines = "\n".join(f"- {b}: {txt}" for b, txt, _sq, _eids in sup_proposed)
                fold_hint = "（因用户已明确锁定既有议题清单，纳入项将直接归并进既有议题深化核查，不再新增独立议题轮次）" if len(pre_topics) >= 2 else ""
                inc_ats = " ".join(f"@{b}" for b in dict.fromkeys(b for b, *_ in sup_proposed) if b != cap) or "@all"
                ok_inc, inc_msg, _ = await _invoke_member(
                    root, room, cap,
                    f"成员补充如下{fold_hint}，第一行先写 `{inc_ats}`，再逐条写 `纳入：<原文>` 或 `不纳入：<原文>｜理由：<一句>`：\n{sup_lines}",
                    msg_kind="inclusion", at_targets=list(dict.fromkeys([b for b, *_ in sup_proposed] + ["all"])),
                    root_seq=task_root_seq,
                    pin_focus_seqs=[m["seq"] for m in sup_msgs],
                    require_at=True, at_hint=inc_ats,
                )
                if ok_inc and inc_msg:
                    inc_txt = inc_msg["text"]
                    now_ts = time.time()
                    for b, txt, s_seq, eids in sup_proposed:
                        is_rej = any((txt[:10] in ln or txt in ln) and "不纳入" in ln for ln in inc_txt.splitlines())
                        is_acc = (not is_rej) and (
                            f"纳入：{txt[:10]}" in inc_txt
                            or any((txt[:10] in ln or txt in ln) and "纳入" in ln for ln in inc_txt.splitlines())
                            or ("纳入" in inc_txt and "不纳入" not in inc_txt)
                        )
                        new_res = "accepted" if is_acc else "rejected"
                        if eids:
                            ph = ",".join("?" for _ in eids)
                            with _db(root) as con:
                                con.execute(
                                    f"UPDATE interaction_events SET resolution = ?, resolved_by = ?, resolved_msg_seq = ?, resolved_at = ? WHERE id IN ({ph}) AND category IN ('topic_supplement', 'task_supplement')",
                                    (new_res, cap, inc_msg["seq"], now_ts, *eids),
                                )
                        _update_message_meta(root, s_seq, resolution_status=new_res, resolved_by=cap)
                        if is_acc:
                            if len(pre_topics) >= 2:
                                if txt[:30] not in finalized_items[0]:
                                    finalized_items[0] = f"{finalized_items[0]}（兼顾成员补充：{txt[:90]}）"
                            elif txt not in finalized_items and len(finalized_items) < 6:
                                finalized_items.append(txt)

            cap, members, raw_peers = _sync_live_room(root, room_id, room)
            append_message(
                root, room_id, cap,
                "@all ✅ **定稿清单（finalized）**：\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(finalized_items, 1)),
                at_targets=["all"], msg_kind="finalized", root_seq=task_root_seq,
                extra_visual={"kind": "checklist", "items": finalized_items},
            )
            ledger_lines.append("## 定稿清单\n" + "\n".join(f"- {i}. {x}" for i, x in enumerate(finalized_items, 1)))

        _sync_project_context(root, room["project_id"], goal=task_text, mode=mode, finalized_items=finalized_items)
        ckpt.update({"phase": "collab" if mode == "collab" else "debate", "finalized_items": finalized_items})
        cap, members_now, _ = _sync_live_room(root, room_id, room)
        alive_members, _ = _filter_alive_bots(root, room_id, members_now)
        if not alive_members:
            alive_members = [cap]

        # ---- PHASE 2A: COLLAB OR PHASE 2B: DEBATE (EACH TOPIC/SUBTASK IN DEDICATED sub_* SUBROOM) ----
        if mode == "collab":
            plan = [(alive_members[i % len(alive_members)], txt) for i, txt in enumerate(finalized_items)]
            if not resumed_items:
                assign_msg = append_message(
                    root, room_id, cap,
                    "@all 🛠 **定稿派工清单**（每项子任务将自动开设独立子群执行与审核，共享同 Project 压缩记忆）：\n" + "\n".join(f"- {w}：{t}" for w, t in plan),
                    at_targets=["all"], msg_kind="collab_assign", root_seq=task_root_seq,
                )
                if all_hear and len(alive_members) > 1:
                    _, p_assign = await _run_peer_hearing_wave(
                        root, room, source_msgs=[assign_msg], root_seq=task_root_seq,
                        topic_idx=0, round_no=1, phase_label="分工派工确认 · 听后异议/补充", msg_kind="peer_hearing",
                    )
                    if p_assign:
                        await _run_target_closings(
                            root, room, event_ids=p_assign, root_seq=task_root_seq, topic_idx=0, round_no=1, msg_kind="speaker_closing",
                        )

            for idx, (owner, sub_task) in enumerate(plan, 1):
                if idx in completed_collab:
                    continue
                cap, members_now, _ = _sync_live_room(root, room_id, room)
                alive_members, _ = _filter_alive_bots(root, room_id, members_now)
                if not alive_members:
                    alive_members = [cap]
                if owner not in alive_members:
                    owner = alive_members[idx % len(alive_members)] if alive_members else cap
                sub_room = _ensure_topic_subroom(
                    root, room,
                    tidx=idx, item_text=sub_task, mode="collab",
                    alive_members=alive_members, cap=cap, vice=str(room.get("vice_captain") or ""), ckpt=ckpt,
                )
                sub_rid = sub_room["room_id"]
                ckpt["topic_subrooms"][str(idx)] = sub_rid
                sub_root_seq = task_root_seq
                last_percent = 25 + int(50 * idx / max(1, len(plan)))
                ckpt["phase"] = "collab"
                _update_progress(root, room_id, phase="collab", topic=idx, total_topics=len(plan), note=f"子群 `{sub_rid}` 分工 {idx}/{len(plan)}: {owner}", percent=last_percent, checkpoint=ckpt)
                _update_progress(root, sub_rid, phase="collab", topic=idx, total_topics=len(plan), note=f"执行子任务 {idx}: {owner}", percent=30)

                collab_targets = [b for b in alive_members if b != owner] or [cap]
                collab_hint = " ".join(f"@{t}" for t in collab_targets if t != owner) or "@all"
                ok_do, res_msg, err_do = await _invoke_member(
                    root, sub_room, owner,
                    f"【团队分工 · 子任务 {idx}（当前位于专属子群 `{sub_rid}`）】请先在第一行 `{collab_hint}`，再输出 `成果：<交付与结论>`（附文件:行号或实测命令输出）：\n{sub_task}",
                    msg_kind="collab_result", topic_idx=idx, speaker_bot=owner,
                    at_targets=collab_targets,
                    require_at=True, at_hint=collab_hint,
                    require_tools=True,
                )
                cap, members_now, _ = _sync_live_room(root, sub_rid, sub_room)
                _sync_live_room(root, room_id, room)
                alive_members, _ = _filter_alive_bots(root, sub_rid, members_now)
                if not ok_do and len(alive_members) > 1:
                    _spawn_repair_subroom(root, sub_room, owner, err_do)
                    delegate = next((b for b in alive_members if b != owner), cap)
                    append_message(root, sub_rid, cap, f"🔄 改派委托（Delegate）：`{owner}` 失效，改由 `{delegate}` 接棒执行子任务 {idx}。", at_targets=[delegate], msg_kind="collab_assign", topic_idx=idx)
                    ok_do, res_msg, _ = await _invoke_member(
                        root, sub_room, delegate, f"【委托接棒 · 子任务 {idx}】{sub_task}",
                        msg_kind="collab_result", topic_idx=idx, speaker_bot=delegate, at_targets=[cap],
                    )
                    owner = delegate

                work_txt = res_msg["text"] if res_msg else ""
                res_seq = int(res_msg["seq"]) if res_msg else 0
                auditors = [b for b in alive_members if b != owner]
                audit_msgs: list[dict[str, Any]] = []
                audit_event_ids: list[int] = []
                if auditors and work_txt:
                    async def _audit(b: str):
                        ok_a, m_a, _ = await _invoke_member(
                            root, sub_room, b,
                            f"【议题式成果审核 · 禁止自审】完成人 `{owner}` 交付全文：\n{work_txt[:2200]}\n"
                            f"请先加载《dialectical-negation》写否定表：\n"
                            f"- 有问题：`审核 @{owner}：「原话」；有问题，因为…；证据：…`\n"
                            f"- 建议改进：`建议 @{owner}：<改进建议>`\n"
                            f"- 无异议：`肯定 @{owner}：<核验理由>` 或 `没问题（附否定穷尽说明）`。",
                            msg_kind="collab_audit", topic_idx=idx, speaker_bot=owner,
                            reply_to_seq=res_seq, root_seq=res_seq,
                            at_targets=[owner], pin_focus_seqs=[res_seq] if res_seq else None,
                            require_at=True, at_hint=f"@{owner}",
                        )
                        if ok_a and m_a:
                            hits, has_ex, is_rub = _validate_rebuttal_or_audit(m_a["text"], owner, work_txt, root)
                            info = _record_interaction_events(
                                root, sub_room, m_a, default_to_bot=owner,
                                source_texts={owner: work_txt}, source_seqs={owner: res_seq},
                            )
                            _update_message_meta(root, m_a["seq"], evidence_valid=bool(hits or has_ex or info["stance"] in ("affirm", "suggest")), rubber_stamp=is_rub)
                            audit_msgs.append(m_a)
                            audit_event_ids.extend(info["pending_ids"])

                    await asyncio.gather(*(_audit(b) for b in auditors))

                if all_hear and audit_msgs and len(alive_members) >= 2:
                    _, extra_pend = await _run_peer_hearing_wave(
                        root, sub_room, source_msgs=audit_msgs, root_seq=res_seq,
                        topic_idx=idx, round_no=1, phase_label=f"子任务 {idx} 审核意见全群互听", msg_kind="peer_hearing",
                    )
                    audit_event_ids.extend(extra_pend)

                if audit_event_ids:
                    await _run_target_closings(
                        root, sub_room, event_ids=audit_event_ids, root_seq=res_seq,
                        topic_idx=idx, round_no=1, msg_kind="collab_closing",
                    )

                cap, _, _ = _sync_live_room(root, sub_rid, sub_room)
                ok_cv, cv_msg, _ = await _invoke_member(
                    root, sub_room, cap,
                    f"【👑 队长子任务裁决 · 子任务 {idx} · {owner}】第一行请写 `@all`（或 `@{owner}` 等），总结该子任务交付及审核采纳/拒绝结果（不超过 5 句），明确是否过关。",
                    msg_kind="captain_verdict", topic_idx=idx, speaker_bot=owner, at_targets=["all"], root_seq=res_seq,
                    require_at=True, at_hint="@all",
                )
                cv_summary = cv_msg["text"][:500] if (ok_cv and cv_msg) else (work_txt[:300] or "已完成审核")
                with _db(root) as con:
                    con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (time.time(), sub_rid))
                _update_progress(root, sub_rid, phase="done", topic=idx, total_topics=len(plan), note="子任务已完成裁决归档", percent=100)
                _sync_project_context(
                    root, room["project_id"],
                    topic_outcome=(idx, {"title": sub_task[:140], "subroom_id": sub_rid, "verdict": cv_summary[:420], "owner": owner, "impl_status": "已分工交付（待验收）", "status": "done"}),
                    subroom_entry=(sub_rid, {"title": sub_room["title"], "kind": "sub", "slot_name": sub_room["slot_name"], "captain": cap, "topic_idx": idx, "status": "done"}),
                    artifacts=_extract_artifact_paths(f"{work_txt}\n{cv_summary}"),
                )
                append_message(
                    root, room_id, cap,
                    f"🌿 **子任务 {idx} 已在子群 `{sub_rid}` 完结**：{cv_summary[:260]}",
                    at_targets=["human"], msg_kind="topic_digest", topic_idx=idx, root_seq=sub_root_seq,
                    extra_visual={"kind": "subroom_link", "subroom_id": sub_rid, "topic_idx": idx, "title": sub_room["title"], "mode": "collab", "status": "done"},
                )
                ledger_lines.append(f"\n### 子任务 {idx} ({owner} · 子群 {sub_rid})：{sub_task}\n- 交付：{work_txt[:400]}\n- 队长裁决：{cv_summary}")
                completed_collab.add(idx)
                ckpt["completed_collab"] = sorted(completed_collab)
        else:
            total_t = len(finalized_items)
            for tidx, topic in enumerate(finalized_items, 1):
                if tidx in completed_topics:
                    continue
                cap, members_now, _ = _sync_live_room(root, room_id, room)
                alive_members, _ = _filter_alive_bots(root, room_id, members_now)
                if not alive_members:
                    alive_members = [cap]
                sub_room = _ensure_topic_subroom(
                    root, room,
                    tidx=tidx, item_text=topic, mode="debate",
                    alive_members=alive_members, cap=cap, vice=str(room.get("vice_captain") or ""), ckpt=ckpt,
                )
                sub_rid = sub_room["room_id"]
                ckpt["topic_subrooms"][str(tidx)] = sub_rid
                ledger_lines.append(f"\n## 议题 {tidx}/{total_t}（独立子群 `{sub_rid}`）：{topic}\n")
                last_percent = 20 + int(55 * (tidx - 1) / max(1, total_t))
                ckpt["phase"] = "debate_private"
                _update_progress(root, room_id, phase="debate_private", topic=tidx, total_topics=total_t, note=f"子群 `{sub_rid}` 议题 {tidx}/{total_t} 私下独立理解", percent=last_percent, checkpoint=ckpt)
                _update_progress(root, sub_rid, phase="debate_private", topic=tidx, total_topics=total_t, note="全员独立理解（防覆盖锚点）", percent=20)
                private_map: dict[str, str] = {}
                topic_verdicts: list[str] = []
                done_verdicts_by_speaker: dict[str, dict[str, Any]] = {}
                topic_verdict_entries: list[dict[str, Any]] = []
                existing_posts_by_speaker: dict[str, dict[str, Any]] = {}
                with _db(root) as con_r:
                    for pr_row in con_r.execute(
                        "SELECT sender_bot, text FROM messages WHERE room_id = ? AND msg_kind = 'private_understanding' AND topic_idx = ? ORDER BY seq ASC",
                        (sub_rid, tidx),
                    ).fetchall():
                        ptxt = str(pr_row["text"] or "").strip()
                        if ptxt and not _is_failed_msg_text(ptxt):
                            private_map[str(pr_row["sender_bot"])] = ptxt
                    for cv_row in con_r.execute(
                        "SELECT seq, sender_bot, speaker_bot, text FROM messages WHERE room_id = ? AND msg_kind = 'captain_verdict' AND topic_idx = ? ORDER BY seq ASC",
                        (sub_rid, tidx),
                    ).fetchall():
                        sp_b = str(cv_row["speaker_bot"] or "").strip()
                        cv_b_txt = str(cv_row["text"] or "").strip()
                        if sp_b and cv_b_txt and not _is_failed_msg_text(cv_b_txt):
                            done_verdicts_by_speaker[sp_b] = {
                                "seq": int(cv_row["seq"] or 0),
                                "sender_bot": str(cv_row["sender_bot"] or ""),
                                "text": cv_b_txt[:700],
                            }
                    for sp_row in con_r.execute(
                        "SELECT * FROM messages WHERE room_id = ? AND msg_kind = 'speaker_post' AND topic_idx = ? ORDER BY seq ASC",
                        (sub_rid, tidx),
                    ).fetchall():
                        sp_d = _row_to_msg(sp_row)
                        if sp_d["sender_bot"] and not _is_failed_msg_text(sp_d["text"]):
                            existing_posts_by_speaker[sp_d["sender_bot"]] = sp_d

                async def _ask_priv(b: str):
                    if b in private_map:
                        return
                    sub_cap = str(sub_room.get("captain") or cap)
                    sub_vice = str(sub_room.get("vice_captain") or "")
                    priv_tgt = sub_cap if b != sub_cap else (sub_vice if sub_vice and sub_vice != b else next((m for m in alive_members if m != b), "all"))
                    ok_p, mp, _ = await _invoke_member(
                        root, sub_room, b,
                        f"【私下独立理解 · 议题 {tidx}（当前位于专属子群 `{sub_rid}`）】{topic}\n第一行先写 `@{priv_tgt}`（禁止 `@{b}` 自艾特），再写 5 句以内个人独立理解，格式：`理解：<内容>`（发言前隔离对队友保密，并作为你的防覆盖思考锚点）。",
                        msg_kind="private_understanding", topic_idx=tidx, at_targets=[priv_tgt],
                        require_at=True, at_hint=f"@{priv_tgt}",
                    )
                    if ok_p and mp:
                        private_map[b] = mp["text"]
                        _save_thought_anchor(
                            root, sub_rid, topic_idx=tidx, root_seq=0,
                            bot=b, anchor_text=mp["text"], anchor_seq=mp["seq"],
                        )

                missing_priv = [b for b in alive_members if b not in private_map]
                if missing_priv:
                    await asyncio.gather(*(_ask_priv(b) for b in missing_priv))

                for s_ord, speaker in enumerate(list(alive_members), 1):
                    cap, members_now, _ = _sync_live_room(root, sub_rid, sub_room)
                    _sync_live_room(root, room_id, room)
                    alive_members, _ = _filter_alive_bots(root, sub_rid, members_now)
                    if speaker not in alive_members:
                        continue
                    if speaker in done_verdicts_by_speaker:
                        rec_dv = done_verdicts_by_speaker[speaker]
                        topic_verdicts.append(str(rec_dv.get("text") or ""))
                        topic_verdict_entries.append({
                            "seq": int(rec_dv.get("seq") or 0),
                            "sender_bot": str(rec_dv.get("sender_bot") or ""),
                            "is_cap": str(rec_dv.get("sender_bot") or "") == cap,
                            "speaker": speaker,
                            "text": str(rec_dv.get("text") or ""),
                        })
                        ledger_lines.append(f"- 发言人 `{speaker}` 在断点前已完成裁决，跳过重跑。")
                        continue
                    last_percent = 22 + int(55 * (tidx - 0.5) / max(1, total_t))
                    ckpt["phase"] = "debate_speaker"
                    _update_progress(root, room_id, phase="debate_speaker", topic=tidx, total_topics=total_t, round_no=0, note=f"子群 `{sub_rid}` · 议题{tidx} 第{s_ord}位 {speaker}", percent=last_percent, checkpoint=ckpt)
                    _update_progress(root, sub_rid, phase="debate_speaker", topic=tidx, total_topics=total_t, round_no=0, note=f"队长 {cap} 点名第{s_ord}位 {speaker}", percent=45)
                    if speaker in existing_posts_by_speaker:
                        ok_sp, sp_msg, err_sp = True, existing_posts_by_speaker[speaker], ""
                    else:
                        sp_peers = [m for m in alive_members if m != speaker]
                        sp_at_hint = " ".join(f"@{m}" for m in sp_peers) or "@all"
                        ok_sp, sp_msg, err_sp = await _invoke_member(
                            root, sub_room, speaker,
                            f"【队长点名第 {s_ord} 位发言 · 议题 {tidx}】{topic}\n你先前的私下理解：{private_map.get(speaker, '')[:400]}\n第一行必须写 `{sp_at_hint}`（或 `@all`）面向存活队友发帖，禁止 `@{speaker}` 自艾特；随后亮出你的完整方案/观点（`观点：<核心观点>` + 实证引用）。",
                            msg_kind="speaker_post", topic_idx=tidx, speaker_bot=speaker, at_targets=["all"] + sp_peers,
                            require_at=True, at_hint=sp_at_hint,
                        )
                    if not ok_sp or not sp_msg:
                        if len(alive_members) > 1:
                            _spawn_repair_subroom(root, sub_room, speaker, err_sp or "no_speech")
                        ledger_lines.append(f"- 发言人 `{speaker}` 未形成发言，已跳过并记录。")
                        continue

                    speech = sp_msg["text"]
                    sp_seq = int(sp_msg["seq"])
                    ledger_lines.append(f"### 发言人 {speaker}\n{speech}\n")
                    others = [b for b in alive_members if b != speaker]
                    open_rebuttals: list[tuple[str, str, str, int]] = []
                    accepted_fixes: list[tuple[str, str, str]] = []
                    denied_process: list[tuple[str, str, str]] = []

                    if others:
                        for round_no in range(1, max_depth + 1):
                            cap, _, _ = _sync_live_room(root, sub_rid, sub_room)
                            last_percent = 25 + int(55 * tidx / max(1, total_t))
                            ckpt["phase"] = "debate_rebut"
                            _update_progress(root, room_id, phase="debate_rebut", topic=tidx, total_topics=total_t, round_no=round_no, note=f"子群 `{sub_rid}` · {speaker} 第{round_no}/{max_depth}轮跟贴", percent=last_percent, checkpoint=ckpt)
                            _update_progress(root, sub_rid, phase="debate_rebut", topic=tidx, total_topics=total_t, round_no=round_no, note=f"{speaker} 第{round_no}/{max_depth}轮听后跟贴", percent=65)
                            fresh_hits: list[tuple[str, str, str, int]] = []
                            rebut_msgs: list[dict[str, Any]] = []
                            round_pending_eids: list[int] = []
                            round_replied_bots: list[str] = []

                            async def _peer_rebut(b: str):
                                ok_r, rm_msg, _ = await _invoke_member(
                                    root, sub_room, b,
                                    f"【全群看帖跟贴 · 第 {round_no}/{max_depth} 轮】议题：{topic}\n当前发言人 `{speaker}` 全文：\n{speech[:2400]}\n"
                                    f"请结合置顶的「你自己的初始独立思考锚点」与《dialectical-negation》拆点表态并主动 `@{speaker}`：\n"
                                    f"- 不同意：`反驳 @{speaker}：「发言里的原话」；不赞同，因为…；证据：<文件:行号或命令/手册/图片>`\n"
                                    f"- 补充建议：`建议 @{speaker}：<具体补充建议>`\n"
                                    f"- 肯定/全部否定不成立：`肯定 @{speaker}：…` 或 `没问题` + `否定穷尽说明：<为什么打不穿>`（严禁空手称赞！）",
                                    msg_kind="peer_rebuttal", topic_idx=tidx, speaker_bot=speaker, round_no=round_no,
                                    reply_to_seq=sp_seq, root_seq=sp_seq, at_targets=[speaker],
                                    pin_focus_seqs=[sp_seq],
                                    require_at=True, at_hint=f"@{speaker}",
                                )
                                if ok_r and rm_msg:
                                    rebut_msgs.append(rm_msg)
                                    round_replied_bots.append(b)
                                    hits, has_ex, is_rub = _validate_rebuttal_or_audit(rm_msg["text"], speaker, speech, root)
                                    info = _record_interaction_events(
                                        root, sub_room, rm_msg, default_to_bot=speaker,
                                        source_texts={speaker: speech}, source_seqs={speaker: sp_seq},
                                    )
                                    round_pending_eids.extend(info["pending_ids"])
                                    _update_message_meta(
                                        root, rm_msg["seq"],
                                        evidence_valid=bool(hits or has_ex or info["stance"] in ("affirm", "suggest")),
                                        rubber_stamp=is_rub,
                                    )
                                    for q, reason in hits:
                                        fresh_hits.append((b, q, reason, info["pending_ids"][0] if info["pending_ids"] else 0))

                            await asyncio.gather(*(_peer_rebut(b) for b in others))

                            hearing_msgs: list[dict[str, Any]] = []
                            if all_hear and rebut_msgs and len(alive_members) >= 2:
                                hearing_msgs, h_pending = await _run_peer_hearing_wave(
                                    root, sub_room,
                                    source_msgs=rebut_msgs,
                                    root_seq=sp_seq,
                                    topic_idx=tidx,
                                    round_no=round_no,
                                    phase_label=f"议题{tidx} 听审（全群已听到所有反驳/建言，请思考表态并@对方）",
                                    msg_kind="peer_hearing",
                                )
                                round_pending_eids.extend(h_pending)

                            if not fresh_hits and not open_rebuttals and not round_pending_eids:
                                break
                            open_rebuttals.extend(fresh_hits)

                            peer_eids = [eid for eid in round_pending_eids]
                            if open_rebuttals or peer_eids:
                                cap, _, _ = _sync_live_room(root, sub_rid, sub_room)
                                if open_rebuttals:
                                    rows_txt = "\n".join(f"- {src} 反驳「{q}」：{why}" for src, q, why, _eid in open_rebuttals)
                                    proposers = list(dict.fromkeys(src for src, _q, _w, _eid in open_rebuttals))
                                    ok_cl, cl_msg, _ = await _invoke_member(
                                        root, sub_room, speaker,
                                        f"【仅发言人可关闭反驳】全群已听到针对你的实证反驳：\n{rows_txt}\n请逐条回复 `接受 @反驳者：<修正说明>` 或 `不接受 @反驳者：<理由>`。",
                                        msg_kind="speaker_closing", topic_idx=tidx, speaker_bot=speaker, round_no=round_no,
                                        reply_to_seq=sp_seq, root_seq=sp_seq, stance="closing",
                                        at_targets=list(dict.fromkeys(proposers + ([cap] if cap != speaker else []))),
                                        pin_focus_seqs=[m["seq"] for m in rebut_msgs],
                                        require_at=True, at_hint=" ".join(f"@{p}" for p in proposers) or f"@{cap}",
                                    )
                                    still_open = []
                                    cl_txt = cl_msg["text"] if (ok_cl and cl_msg) else ""
                                    cl_decisions: dict[str, bool] = {}
                                    for cl_line in cl_txt.splitlines():
                                        for dm in CLOSE_RE.finditer(cl_line.replace("**", "")):
                                            act_word, tgt_raw = dm.group(1), dm.group(2)
                                            tgt_c = _canon_bot(root, tgt_raw)
                                            if tgt_c:
                                                cl_decisions[tgt_c] = act_word in ("接受", "采纳", "同意修正")
                                    acc_eids: list[int] = []
                                    for src, q, why, eid in open_rebuttals:
                                        if cl_decisions.get(src) is True or (src not in cl_decisions and ("接受" in cl_txt and "不接受" not in cl_txt)):
                                            accepted_fixes.append((src, q, why))
                                            if eid:
                                                acc_eids.append(eid)
                                        else:
                                            still_open.append((src, q, why, eid))
                                    if ok_cl and cl_msg:
                                        _apply_closing_resolutions(root, sub_rid, speaker, cl_txt, cl_msg["seq"], [eid for _, _, _, eid in open_rebuttals if eid] + peer_eids)
                                    open_rebuttals = still_open
                                elif peer_eids:
                                    await _run_target_closings(
                                        root, sub_room, event_ids=peer_eids, root_seq=sp_seq,
                                        topic_idx=tidx, round_no=round_no, msg_kind="speaker_closing",
                                    )

                                if open_rebuttals and hearing_msgs and round_replied_bots:
                                    remaining_open = []
                                    for src, q, why, eid in open_rebuttals:
                                        supporters = {src}
                                        for hm in hearing_msgs:
                                            ht = str(hm.get("text") or "")
                                            if any(k in ht for k in ("肯定", "赞同", "支持")) and (q[:10] in ht or src in ht):
                                                supporters.add(hm["sender_bot"])
                                        if len(supporters) > len(round_replied_bots) / 2 and round_no >= 2:
                                            denied_process.append((src, q, why))
                                            if eid:
                                                with _db(root) as con:
                                                    con.execute(
                                                        "UPDATE interaction_events SET resolution = 'denied_process', resolved_by = 'majority', resolved_at = ? WHERE id = ?",
                                                        (time.time(), eid),
                                                    )
                                        else:
                                            remaining_open.append((src, q, why, eid))
                                    open_rebuttals = remaining_open

                            if not open_rebuttals:
                                break
                        for src, q, why, eid in open_rebuttals:
                            denied_process.append((src, q, why))
                            if eid:
                                with _db(root) as con:
                                    con.execute(
                                        "UPDATE interaction_events SET resolution = 'denied_process', resolved_by = 'depth_cap', resolved_at = ? WHERE id = ?",
                                        (time.time(), eid),
                                    )

                    cap, _, _ = _sync_live_room(root, sub_rid, sub_room)
                    acc_txt = "; ".join(f"{s}纠偏「{q}」" for s, q, _ in accepted_fixes) or "无推翻修正"
                    proc_txt = "; ".join(f"{s}未闭合异议「{q}」" for s, q, _ in denied_process) or "无"
                    cv_peers = [m for m in alive_members if m != cap]
                    cv_at_hint = " ".join(f"@{m}" for m in cv_peers) or "@all"
                    ok_cv, cv_msg, _ = await _invoke_member(
                        root, sub_room, cap,
                        f"【👑 队长裁决 · 议题 {tidx} · {speaker}】已接受：{acc_txt}；只留过程未入结论：{proc_txt}。\n第一行必须写 `{cv_at_hint}`（或 `@all`，禁止 `@{cap}` 自艾特），再用不超过 5 句给出 `{speaker}` 在本议题的采纳/否定最终定案，并点名准备下一位/下一议题。",
                        msg_kind="captain_verdict", topic_idx=tidx, speaker_bot=speaker, at_targets=["all"] + cv_peers, root_seq=sp_seq,
                        require_at=True, at_hint=cv_at_hint,
                    )
                    if ok_cv and cv_msg and not _is_placeholder_verdict(str(cv_msg.get("text") or "")):
                        cv_txt = str(cv_msg["text"])[:500]
                    else:
                        cv_txt = ""
                        if topic_verdicts:
                            cv_txt = _clean_snippet_for_fallback_report(topic_verdicts[-1], 450)
                        if not cv_txt:
                            with _db(root) as con_v:
                                last_sub_p = con_v.execute(
                                    "SELECT text FROM messages WHERE room_id = ? AND msg_kind IN ('speaker_closing','collab_closing','speaker_post','collab_result') ORDER BY seq DESC LIMIT 3",
                                    (sub_rid,),
                                ).fetchall()
                            for rp in last_sub_p:
                                raw_rp = str(rp["text"] or "")
                                if raw_rp and not _is_failed_msg_text(raw_rp):
                                    cand_cv = _clean_snippet_for_fallback_report(raw_rp, 450)
                                    if cand_cv and not _is_placeholder_verdict(cand_cv):
                                        cv_txt = cand_cv
                                        break
                        cv_txt = cv_txt or f"议题「{topic[:60]}」已完成组内研判"
                    topic_verdicts.append(cv_txt)
                    topic_verdict_entries.append({
                        "seq": int((cv_msg or {}).get("seq") or 0),
                        "sender_bot": cap,
                        "is_cap": True,
                        "speaker": speaker,
                        "text": cv_txt,
                    })
                    ledger_lines.append(f"- 裁决与过程留存：采纳 [{acc_txt}] · 过程留存 [{proc_txt}]\n- 队长裁决：{cv_txt}")

                best_tv_entry = None
                if topic_verdict_entries:
                    subst_entries = [e for e in topic_verdict_entries if str(e.get("text") or "").strip() and not _is_placeholder_verdict(str(e.get("text") or ""))] or topic_verdict_entries
                    cap_entries = [e for e in subst_entries if e.get("is_cap") or str(e.get("sender_bot") or "") == cap]
                    pool_entries = cap_entries or subst_entries
                    best_tv_entry = max(pool_entries, key=lambda e: int(e.get("seq") or 0))
                raw_best_tv = str((best_tv_entry or {}).get("text") or (topic_verdicts[-1] if topic_verdicts else ""))
                distinct_snippets: list[str] = []
                for e_v in sorted(topic_verdict_entries, key=lambda x: int(x.get("seq") or 0), reverse=True):
                    sn = _summarize_topic_one_liner(str(e_v.get("text") or ""), "", "")
                    if sn and not _is_placeholder_verdict(sn) and sn[:28] not in "".join(distinct_snippets):
                        distinct_snippets.append(sn)
                    if len(distinct_snippets) >= 2:
                        break
                topic_digest_txt = ("；".join(distinct_snippets) if distinct_snippets else _summarize_topic_one_liner(raw_best_tv, "", f"议题「{topic[:60]}」已完成组内研判"))[:480]
                with _db(root) as con:
                    con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (time.time(), sub_rid))
                _update_progress(root, sub_rid, phase="done", topic=tidx, total_topics=total_t, note="本议题已完成裁决归档", percent=100)
                _sync_project_context(
                    root, room["project_id"],
                    topic_outcome=(tidx, {"title": topic[:140], "subroom_id": sub_rid, "verdict": topic_digest_txt, "owner": cap, "impl_status": "已定案（已交付汇报群）", "status": "done"}),
                    subroom_entry=(sub_rid, {"title": sub_room["title"], "kind": "sub", "slot_name": sub_room["slot_name"], "captain": cap, "topic_idx": tidx, "status": "done"}),
                    artifacts=_extract_artifact_paths("\n".join(topic_verdicts)),
                )
                append_message(
                    root, room_id, cap,
                    f"🌿 **议题 {tidx} 已在独立子群 `{sub_rid}` 裁决完结**：{topic_digest_txt}",
                    at_targets=["human"], msg_kind="topic_digest", topic_idx=tidx, root_seq=task_root_seq,
                    extra_visual={"kind": "subroom_link", "subroom_id": sub_rid, "topic_idx": tidx, "title": sub_room["title"], "mode": "debate", "status": "done"},
                )
                completed_topics.add(tidx)
                ckpt["completed_topics"] = sorted(completed_topics)

        # ---- PHASE 3: HONESTY GATE + VERIFIED SIGN-OFF + ZERO-ZOMBIE CHECK ----
        cap, members_now, _ = _sync_live_room(root, room_id, room)
        alive_members, _ = _filter_alive_bots(root, room_id, members_now)
        last_percent = 85
        ckpt["phase"] = "signing"
        _update_progress(root, room_id, phase="signing", topic=len(finalized_items), total_topics=len(finalized_items), note="诚实门禁 & 带核验行 ✅ 签字", percent=85, checkpoint=ckpt)
        scope_ids = _topic_scope_room_ids(root, room_id)
        ph_s = ",".join("?" for _ in scope_ids)
        with _db(root) as con:
            stats_rows = con.execute(
                f"SELECT sender_bot, COUNT(*) as n, SUM(rubber_stamp) as rs, SUM(CASE WHEN evidence_valid=1 AND msg_kind IN ('peer_rebuttal','collab_audit','peer_hearing') THEN 1 ELSE 0 END) as ev FROM messages WHERE room_id IN ({ph_s}) AND sender_bot NOT IN ('human','system') GROUP BY sender_bot",
                tuple(scope_ids),
            ).fetchall()
        substantive_bots = [r["sender_bot"] for r in stats_rows if int(r["n"] or 0) > 0]
        honesty_ok = len(substantive_bots) >= 2 or len(alive_members) <= 1
        append_message(
            root, room_id, "system",
            f"🛡 **诚实协作门禁 (`report_honesty_check`)**：有效实质参与 Bot {len(substantive_bots)} 位 ({', '.join(substantive_bots)}) -> {'🟢 PASS (可发团队结论)' if honesty_ok else '🟡 单人兜底核验模式'}。",
            msg_kind="honesty_gate",
        )

        stall_sign = _open_wait_stall(root, room_id, cap, alive_members)
        sign_acks: dict[str, Any] = {}

        async def _ask_sign(b: str):
            bt0 = time.time()
            cur_cap = room["captain"]
            sign_tgt = cur_cap if b != cur_cap else (str(room.get("vice_captain") or "") or next((m for m in alive_members if m != b), "human"))
            sign_brief = _format_compact_project_context(root, room)
            ok_s, ms, err_s = await _invoke_member(
                root, room, b,
                f"【✅ 结案签字门禁】全部定稿项已在各自独立子群完成。\n{sign_brief}\n请重新核验最终方案与源码/命令结果后回复：\n第一行：`@{sign_tgt} ✅ 签字`\n第二行：`核验：<文件路径:行号 或 命令及支撑输出>`（无核验行无效）",
                msg_kind="signoff", at_targets=[sign_tgt], root_seq=task_root_seq,
                require_at=True, at_hint=f"@{sign_tgt}",
            )
            has_verif = bool(ok_s and ms and "签字" in ms["text"] and "核验" in ms["text"])
            sign_acks[b] = {"state": "signed" if has_verif else "unsigned", "latency_s": round(time.time() - bt0, 2), "msg_seq": ms["seq"] if ms else 0}

        await asyncio.gather(*(_ask_sign(b) for b in alive_members))
        _finish_wait_stall(root, stall_sign, sign_acks)

        # ---- PHASE 3.5: DEDICATED REPORT SUB-ROOM (rpt_*) + EXECUTIVE FINAL CONCLUSION ----
        cap, _, _ = _sync_live_room(root, room_id, room)
        last_percent = 92
        ckpt["phase"] = "final_report"
        _update_progress(root, room_id, phase="final_report", topic=len(finalized_items), total_topics=len(finalized_items), note=f"队长 {cap} 正在汇报子群交付最终汇总汇报", percent=92, checkpoint=ckpt)
        rep_res = await create_or_update_report_subroom(
            root, room_id,
            task_text=task_text,
            finalized_items=finalized_items,
            sign_acks=sign_acks,
            ledger_lines=ledger_lines,
            synthesize_with_captain=True,
        )
        final_report_text = str(rep_res.get("final_report") or "")
        rpt_rid = str(rep_res.get("report_room_id") or "")

        # ---- PHASE 4: CAPTAIN-HOSTED RETROSPECTIVE SUB-ROOM + SELF-REFLECTION + STATS REPORT ----
        last_percent = 95
        _update_progress(root, room_id, phase="retrospective", topic=len(finalized_items), total_topics=len(finalized_items), note=f"队长 {cap} 在复盘子群主持自省认可与统计报表归档", percent=95, checkpoint=ckpt)
        retro_res = await run_retrospective_conference(
            root, room_id,
            finalized_items=finalized_items,
            sign_acks=sign_acks,
            ledger_lines=ledger_lines,
            emit_message=True,
            mark_done=True,
            create_subroom=True,
        )
        retro_res["final_report"] = final_report_text
        retro_res["final_report_seq"] = int(rep_res.get("final_report_seq") or 0)
        retro_res["report_room_id"] = rpt_rid
        retro_res["topic_subrooms"] = dict(ckpt.get("topic_subrooms") or {})
        _update_progress(root, room_id, phase="done", topic=len(finalized_items), total_topics=len(finalized_items), note="议题子群、汇报子群与复盘子群已全部完成", percent=100, checkpoint={})
        stop_room_health_timers(root, [x for x in (room_id, rpt_rid) if x], include_descendants=True)
        return retro_res
    except asyncio.CancelledError:
        now_ts = time.time()
        with _db(root) as con:
            child_running = [
                str(r["room_id"])
                for r in con.execute("SELECT room_id FROM rooms WHERE parent_id = ? AND status = 'running'", (room_id,)).fetchall()
            ]
            con.execute(
                "UPDATE rooms SET status = 'idle', updated_at = ? WHERE room_id = ? OR (parent_id = ? AND status = 'running')",
                (now_ts, room_id, room_id),
            )
        for crid in child_running:
            _update_progress(root, crid, phase=ckpt.get("phase") or "handover_paused", note="服务中断已暂停，等待自动续跑", percent=last_percent)
        _update_progress(root, room_id, phase=ckpt.get("phase") or "handover_paused", note="已中断当前轮次，等待续跑", percent=last_percent, checkpoint=ckpt)
        raise
    except Exception:
        now_ts = time.time()
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'error', updated_at = ? WHERE room_id = ?", (now_ts, room_id))
            con.execute("UPDATE rooms SET status = 'idle', updated_at = ? WHERE parent_id = ? AND status = 'running'", (now_ts, room_id))
        raise


def recover_interrupted_rooms(root: Path, *, max_age_sec: float = 21600.0) -> dict[str, Any]:
    """Reset stale 'running' rooms on process startup and identify recent checkpointed root rooms to auto-resume."""
    now = time.time()
    cleared_running: list[str] = []
    resume_room_ids: list[str] = []
    with _db(root) as con:
        stale_rows = con.execute("SELECT room_id FROM rooms WHERE status = 'running'").fetchall()
        for sr in stale_rows:
            srid = str(sr["room_id"])
            cleared_running.append(srid)
            con.execute("UPDATE rooms SET status = 'idle', updated_at = ? WHERE room_id = ?", (now, srid))

        root_rows = con.execute(
            "SELECT room_id, progress_json FROM rooms WHERE kind = 'root' ORDER BY updated_at DESC"
        ).fetchall()
        for rr in root_rows:
            rid = str(rr["room_id"])
            try:
                prog = json.loads(rr["progress_json"] or "{}")
            except (TypeError, ValueError):
                prog = {}
            ckpt = prog.get("checkpoint") if isinstance(prog.get("checkpoint"), dict) else {}
            ckpt_phase = str(ckpt.get("phase") or "")
            if not (ckpt and ckpt.get("task_text") and ckpt_phase not in ("", "idle", "done")):
                continue
            attempts = int(prog.get("auto_resume_attempts") or 0)
            if attempts >= 3:
                continue
            prog_ts = float(prog.get("updated_at") or ckpt.get("updated_at") or 0)
            m_row = con.execute(
                "SELECT MAX(created_at) as mx FROM messages WHERE (room_id = ? OR room_id IN (SELECT room_id FROM rooms WHERE parent_id = ?)) AND sender_bot != 'system'",
                (rid, rid),
            ).fetchone()
            msg_ts = float(m_row["mx"] or 0) if m_row else 0.0
            last_work_ts = max(prog_ts, msg_ts)
            if last_work_ts <= 0 or (now - last_work_ts) > max_age_sec:
                continue
            last_auto = float(prog.get("last_auto_resume_at") or 0)
            if last_auto > 0 and (now - last_auto) < 20.0:
                continue
            prog["auto_resume_attempts"] = attempts + 1
            prog["last_auto_resume_at"] = now
            con.execute(
                "UPDATE rooms SET progress_json = ? WHERE room_id = ?",
                (json.dumps(prog, ensure_ascii=False), rid),
            )
            resume_room_ids.append(rid)
    return {"ok": True, "cleared_running": cleared_running, "resume_room_ids": resume_room_ids}


async def resume_after_captain_switch(root: Path, room_id: str, handover_info: dict[str, Any]) -> dict[str, Any]:
    """Wake the new captain to seamlessly resume an interrupted orchestration or unanswered human task."""
    detail = get_room_detail(root, room_id)
    room = detail["room"]
    new_cap = room["captain"]
    old_cap = str(handover_info.get("old_captain") or "")
    is_auto_restart = bool(handover_info.get("auto_resume"))
    prog = room.get("progress") or {}
    ckpt = prog.get("checkpoint") if isinstance(prog.get("checkpoint"), dict) else {}

    if ckpt and ckpt.get("task_text") and ckpt.get("phase") not in ("", "idle", "done"):
        resume_note = (
            f"🔄 **服务重启自动断点续跑**：队长 `{new_cap}` 已从断点阶段 `{ckpt.get('phase')}` 自动恢复多议题闭环。"
            if is_auto_restart else
            f"▶️ **无缝续跑**：新队长 `{new_cap}` 已从断点阶段 `{ckpt.get('phase')}` 接管多议题闭环。"
        )
        append_message(
            root, room_id, "system",
            resume_note,
            at_targets=[new_cap], msg_kind="handover_resume",
        )
        res = await run_orchestrated_workflow(
            root, room_id, str(ckpt["task_text"]),
            mode=str(ckpt.get("mode") or room.get("mode") or "debate"),
            topics=ckpt.get("finalized_items") or None,
            resume_checkpoint=ckpt,
        )
        return {"ok": True, "resumed": True, "kind": "orchestrate_resume", "result": res}

    msgs = detail.get("messages") or []
    latest_human = None
    for m in reversed(msgs):
        if m.get("msg_kind") == "human" and (m.get("text") or "").strip():
            _cmd_cap, _rest, is_pure = parse_captain_command(root, m["text"])
            if not is_pure:
                latest_human = m
                break
    if not latest_human:
        return {"ok": True, "resumed": False, "kind": "no_pending_task"}

    after_msgs = [m for m in msgs if int(m.get("seq") or 0) > int(latest_human.get("seq") or 0)]
    had_failure = any(m.get("msg_kind") == "health_alert" or "unauthorized" in (m.get("text") or "").lower() or "turn.failed" in (m.get("text") or "").lower() for m in after_msgs)

    alive_members, dead_members = _filter_alive_bots(root, room_id, room["members"])
    if is_team_collab_request(latest_human["text"]):
        mode_pick = "collab" if ("分工" in latest_human["text"] and "辩论" not in latest_human["text"]) else str(room.get("mode") or "debate")
        append_message(
            root, room_id, "system",
            f"▶️ **团队协同接管启动**：新队长 `{new_cap}` 承接人类第 #{latest_human['seq']} 条团队请求，直接进入 `{mode_pick}` 闭环（已屏蔽 dead 成员：`{', '.join(dead_members) or '无'}`）。",
            at_targets=alive_members or [new_cap], msg_kind="handover_resume",
        )
        res = await run_orchestrated_workflow(root, room_id, str(latest_human["text"]), mode=mode_pick)
        return {"ok": True, "resumed": True, "kind": "orchestrate_takeover", "result": res}

    stall_id = _open_wait_stall(root, room_id, "system", [new_cap])
    bt0 = time.time()
    dead_clause = f"注意：`{', '.join(dead_members)}` 已标记 `dead`，**严禁 `@` 呼叫或分配任务给它**！\n" if dead_members else ""
    takeover_prompt = (
        f"【👑 新队长无缝接管续跑】人类刚刚将本群队长从 `{old_cap or '上一任'}` 切换为你（`{new_cap}`）。\n"
        f"人类最近一条未闭环请求（seq=#{latest_human['seq']}）：\n{latest_human['text']}\n\n"
        + ("（说明：上一任队长执行该任务时发生异常/中断，请由你立即接手推进。）\n" if had_failure else "")
        + dead_clause
        + "请立刻以本群唯一队长身份正面回应并执行该任务；如需存活成员协同，请明确拆分并用纯文本 `@成员名` 点名，禁止使用 Slack 语法或 `<@U...>`。"
    )
    ok, msg, err = await _invoke_member(
        root, room, new_cap, takeover_prompt,
        msg_kind="captain_takeover", at_targets=["human", *(alive_members or [new_cap])], root_seq=int(latest_human["seq"]),
    )
    acks = {
        new_cap: {
            "state": "replied" if ok else "dropped",
            "latency_s": round(time.time() - bt0, 2),
            "msg_seq": msg["seq"] if msg else 0,
            "error": err,
        }
    }
    _finish_wait_stall(root, stall_id, acks)
    cascade = None
    if ok and msg:
        cascade = await _dispatch_mentioned_members(root, room, new_cap, msg["text"], depth=0, max_hops=2, root_seq=int(latest_human["seq"]))
    _maybe_auto_retrospective(root, room_id)
    return {"ok": ok, "resumed": True, "kind": "casual_takeover", "stall_id": stall_id, "acks": acks, "cascade": cascade, "error": err}


_REPAIR_SERVICE_MAP: dict[str, tuple[str, int]] = {
    "chatgpt-web": ("chatgpt-mcp-bridge.service", 8795),
    "gemini-web": ("gemini-mcp-bridge.service", 8796),
    "deepseek-web": ("deepseek-mcp-bridge.service", 8797),
    "google-web": ("google-mcp-bridge.service", 8798),
    "workbuddy": ("wb-gateway.service", 8046),
    "chatgpt": ("codex-gateway.service", 8047),
}

_HEALTH_CHECK_PROVIDER: dict[str, str] = {
    "chatgpt-web": "chatgpt",
    "gemini-web": "gemini",
    "deepseek-web": "deepseek",
    "google-web": "google",
}


def _tcp_port_open(port: int, timeout: float = 1.5) -> bool:
    import socket as _sock
    if not port:
        return True
    try:
        with _sock.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _cleanup_stale_singleton_locks(base_dir: Path) -> int:
    cleaned = 0
    if not base_dir.is_dir():
        return 0
    live_dirs: set[Path] = set()
    # First pass: inspect SingletonLock only (SingletonCookie holds a 64-bit uint ID, not a PID)
    for lp in base_dir.rglob("SingletonLock"):
        try:
            if lp.is_symlink():
                target = os.readlink(lp)
                pid_s = target.rsplit("-", 1)[-1] if "-" in target else ""
                if pid_s.isdigit() and 1 <= len(pid_s) <= 10:
                    pid = int(pid_s)
                    if 0 < pid <= 0x7FFFFFFF:
                        try:
                            os.kill(pid, 0)
                            live_dirs.add(lp.parent)
                            continue  # alive Chrome holder; keep all Singleton* in this dir
                        except ProcessLookupError:
                            pass
                        except PermissionError:
                            live_dirs.add(lp.parent)
                            continue
                        except (OSError, OverflowError, ValueError):
                            pass
            lp.unlink(missing_ok=True)
            cleaned += 1
        except (OSError, OverflowError, ValueError):
            continue
    # Second pass: unlink orphaned SingletonSocket / SingletonCookie only in non-live profile dirs
    for lock_name in ("SingletonSocket", "SingletonCookie"):
        for lp in base_dir.rglob(lock_name):
            if lp.parent in live_dirs:
                continue
            try:
                lp.unlink(missing_ok=True)
                cleaned += 1
            except OSError:
                continue
    return cleaned


def _collect_repair_diag_snapshot(root: Path, target_bot: str) -> str:
    import subprocess as _sp
    import tempfile as _tmp
    lines: list[str] = []
    if str(root).startswith(("/tmp", _tmp.gettempdir())):
        return "测试沙盒环境（跳过本机 systemd 检测）"
    try:
        model = solo_helper._model_entry(root, target_bot)
        pool_name = str(model.get("pool") or target_bot)
    except Exception:
        pool_name = target_bot
    svc_info = _REPAIR_SERVICE_MAP.get(pool_name)
    if svc_info:
        unit, port = svc_info
        p_ok = _tcp_port_open(port)
        try:
            u_res = _sp.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=4)
            u_st = (u_res.stdout or u_res.stderr or "").strip()
        except Exception:
            u_st = "unknown"
        lines.append(f"服务 `{unit}`={u_st}, 端口 `:{port}`={'通' if p_ok else '不通'}")
    try:
        cands = _sync_pick_candidate_accounts(root, target_bot)
        lines.append(f"可用候选号={cands[:5]} (共{len(cands)})")
    except Exception as exc:
        lines.append(f"候选号读取异常={exc}")
    if svc_info:
        try:
            j = _sp.run(["journalctl", "--user", "-u", svc_info[0], "-n", "12", "--no-pager"], capture_output=True, text=True, timeout=5)
            tail = (j.stdout or "").strip()[-600:]
            if tail:
                lines.append(f"最近日志摘要:\n{tail}")
        except Exception:
            pass
    return "\n".join(lines)


def _programmatic_web_self_heal(root: Path, parent_room_id: str, target_bot: str) -> tuple[bool, str]:
    """Layer A deterministic recovery for ALL pools: restart dead services/gateways, clear stale locks & cooldowns, run real pool health check & fallback auto_login."""
    import subprocess as _sp
    import tempfile as _tmp
    if not target_bot or not parent_room_id or str(root).startswith(("/tmp", _tmp.gettempdir())):
        return False, ""
    try:
        model = solo_helper._model_entry(root, target_bot)
        pool_name = str(model.get("pool") or "")
    except Exception:
        return False, ""
    if not pool_name:
        return False, ""

    notes: list[str] = []

    # 1. Check and auto-restart dead local bridge/gateway systemd unit
    svc_info = _REPAIR_SERVICE_MAP.get(pool_name)
    if svc_info:
        unit, port = svc_info
        port_up = _tcp_port_open(port)
        unit_active = False
        try:
            chk = _sp.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=4)
            unit_active = (chk.stdout or "").strip() == "active"
        except Exception:
            unit_active = port_up
        if not unit_active or not port_up:
            try:
                rst = _sp.run(["systemctl", "--user", "restart", unit], capture_output=True, text=True, timeout=15)
                time.sleep(1.5)
                port_after = _tcp_port_open(port)
                notes.append(f"重启服务 {unit} (rc={rst.returncode}, 端口:{port}={'通' if port_after else '未通'})")
            except Exception as exc:
                notes.append(f"重启服务 {unit} 异常:{exc}")

    # 2. Web bridge pool recovery: clear false cooldowns + stale Chrome locks + run web_pool_health_check
    if pool_name in pools.WEB_BRIDGE_META:
        meta = pools.WEB_BRIDGE_META[pool_name]
        state_dir = root / "mcp-bridge" / str(meta.get("state_dir") or "state")
        cd_path = state_dir / "cooldowns.json"
        bot_dir = root / "bots" / pool_name

        stale_locks = _cleanup_stale_singleton_locks(bot_dir / "profiles")
        if stale_locks:
            notes.append(f"清理死锁({stale_locks}个Singleton文件)")

        try:
            if cd_path.is_file():
                cds = json.loads(cd_path.read_text(encoding="utf-8"))
                if isinstance(cds, dict) and cds:
                    cleared = list(cds.keys())
                    tmp_cd = cd_path.with_suffix(".tmp")
                    tmp_cd.write_text("{}", encoding="utf-8")
                    tmp_cd.replace(cd_path)
                    notes.append(f"清理桥接冷却({','.join(cleared[:5])})")
        except Exception as exc:
            notes.append(f"清冷却异常:{exc}")

        hc_prov = _HEALTH_CHECK_PROVIDER.get(pool_name)
        hc_script = root / "bin" / "web_pool_health_check.py"
        if hc_prov and hc_script.is_file():
            try:
                hc = _sp.run(
                    [sys.executable, str(hc_script), "--provider", hc_prov, "--limit", "4"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                ok_found = 0
                for ln in (hc.stdout or "").splitlines():
                    if '"status": "ok"' in ln or '"status":"ok"' in ln:
                        ok_found += 1
                notes.append(f"真值探活({hc_prov}: ok={ok_found}, rc={hc.returncode})")
            except Exception as exc:
                notes.append(f"真值探活异常:{type(exc).__name__}")

        # Check remaining healthy accounts
        ok_accts = _sync_pick_candidate_accounts(root, target_bot)
        if not ok_accts:
            bad_accts: list[str] = []
            try:
                for a in solo_helper.list_solo_accounts(root, target_bot):
                    nm = str(a.get("name") or "").strip()
                    if nm and nm not in ok_accts:
                        bad_accts.append(nm)
            except Exception:
                pass
            login_script = bot_dir / ("auto_login_google.py" if (bot_dir / "auto_login_google.py").is_file() else "auto_login.py")
            if login_script.is_file() and bad_accts:
                for cand in bad_accts[:2]:
                    cmd = [sys.executable, str(login_script)]
                    if login_script.name == "auto_login_google.py":
                        cmd.extend(["login", cand])
                    else:
                        cmd.extend(["--acct", cand])
                    try:
                        proc = _sp.run(cmd, cwd=str(bot_dir), capture_output=True, text=True, timeout=85)
                        notes.append(f"auto_login({cand})=rc{proc.returncode}")
                        if proc.returncode == 0:
                            break
                    except Exception as exc:
                        notes.append(f"auto_login({cand})={type(exc).__name__}")
    else:
        # 3. CLI pool recovery (antigravity/workbuddy/claude/cursor/chatgpt)
        bot_dir = root / "bots" / ("chatgpt-codex" if pool_name == "chatgpt" else pool_name)
        stale_locks = _cleanup_stale_singleton_locks(bot_dir)
        if stale_locks:
            notes.append(f"清理CLI死锁({stale_locks})")
        try:
            probe_res = pools.probe_pool_live(root, pool_name) if hasattr(pools, "probe_pool_live") else {}
            if isinstance(probe_res, dict) and probe_res.get("ok"):
                ok_cnt = len([a for a in (probe_res.get("accounts") or []) if str(a.get("status") or "").lower() in _VALID_ACCT_STATUSES])
                notes.append(f"池探活({pool_name}: ok={ok_cnt})")
        except Exception as exc:
            notes.append(f"池探活异常:{type(exc).__name__}")

    return bool(notes), "；".join(notes)


async def run_repair_subroom_workflow(
    root: Path,
    repair_room_id: str,
    *,
    parent_room_id: str = "",
    failed_bot: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Execute deterministic Layer-A self-heal + multi-CLI shell repairman failover (capped <=5m, zero bloated retrospective)."""
    t0 = time.monotonic()
    budget = max(15.0, float(REPAIR_TOTAL_BUDGET_SEC))

    def _rem() -> float:
        return max(0.0, budget - (time.monotonic() - t0))

    detail = get_room_detail(root, repair_room_id)
    rep_room = detail["room"]
    p_rid = parent_room_id or str(rep_room.get("parent_id") or "")
    anchor = str(rep_room.get("topic_anchor") or rep_room.get("title") or "")
    target_bot = failed_bot
    if not target_bot:
        m_bot = re.search(r"修复\s*([A-Za-z0-9_.\-]+)", str(rep_room.get("title") or "") + " " + anchor)
        target_bot = m_bot.group(1) if m_bot else ""
    fail_reason = reason or anchor or "成员连续失败被熔断"

    parent_room: dict[str, Any] | None = None
    if p_rid:
        try:
            parent_room = get_room_detail(root, p_rid)["room"]
        except Exception:
            parent_room = None

    cands_repair = _pick_repairman_candidates(root, parent_room or rep_room, target_bot)
    cap = cands_repair[0] if cands_repair else str(rep_room["captain"])
    if cap != rep_room["captain"]:
        with _db(root) as con:
            con.execute(
                "UPDATE rooms SET captain = ?, members_json = ?, updated_at = ? WHERE room_id = ?",
                (cap, json.dumps([cap], ensure_ascii=False), time.time(), repair_room_id),
            )
            con.execute(
                "INSERT OR REPLACE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) "
                "VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                (repair_room_id, cap),
            )
        rep_room["captain"] = cap
        rep_room["members"] = [cap]
    members = list(rep_room.get("members") or [cap])

    with _db(root) as con:
        con.execute("UPDATE rooms SET status = 'running', mode = 'fast_repair', updated_at = ? WHERE room_id = ?", (time.time(), repair_room_id))
    rep_room["mode"] = "fast_repair"
    _update_progress(root, repair_room_id, phase="executing", topic=1, total_topics=2, note=f"Layer A 自愈检查中 -> {target_bot}（≤{int(budget)}s）", percent=20)

    try:
        recovered = False
        recovered_acct = ""
        probe_detail = ""
        work_text = ""

        # Step 0 (Layer A): Deterministic programmatic recovery before burning any LLM call
        did_heal, heal_note = await asyncio.to_thread(_programmatic_web_self_heal, root, p_rid, target_bot)
        if did_heal:
            append_message(root, repair_room_id, "system", f"[Layer A 程序化自愈动作] {heal_note}", msg_kind="repair_step", topic_idx=1)
        if p_rid and target_bot and (did_heal or _sync_pick_candidate_accounts(root, target_bot)):
            _update_progress(root, repair_room_id, phase="probing", topic=1, total_topics=2, note=f"自愈后真实保活复测 {target_bot}", percent=50)
            try:
                pf0 = await asyncio.wait_for(
                    preflight_room_members(root, p_rid, bots=[target_bot], emit_report=False),
                    timeout=min(75.0, max(20.0, _rem() - 25.0)),
                )
                r0 = (pf0.get("results") or {}).get(target_bot) or {}
                if r0.get("ok"):
                    recovered = True
                    recovered_acct = str(r0.get("account") or "")
                    probe_detail = str(r0.get("detail") or "程序化自愈复测通过")
                    work_text = f"成果：Layer A 程序化自愈直接恢复（{heal_note or '健康账号切号'}），已绑定账号 `{recovered_acct or '-'}` 并通过保活检测。"
                    append_message(root, repair_room_id, cap, work_text, msg_kind="collab_work", topic_idx=1)
            except Exception as exc0:
                heal_note = f"{heal_note}；初测异常:{exc0}".strip("；")

        # Step 1 (Layer B): Real shell-capable CLI repairman execution with failover to backup CLI repairman
        if not recovered:
            diag_snap = await asyncio.to_thread(_collect_repair_diag_snapshot, root, target_bot)
            fast_prompt = (
                f"【[修理] 极速真 Shell 单兵修复（hard budget ≤{int(budget)}s · 严禁空喊口号或只输出不执行）】\n"
                f"故障对象：`{target_bot}`；报错摘要：`{fail_reason}`；项目根目录：`{root}`；原群：`{p_rid}`。\n"
                + (f"前置自愈动作：{heal_note}\n" if did_heal else "")
                + f"系统现场快照：\n{diag_snap}\n"
                "你具备本地 Shell 工具权限，必须真实执行检查与恢复命令（严禁编造或仅建议人工运行）：\n"
                "1) 读取相关日志与账号状态，确认精确根因（端口/进程/账号无效/Chrome锁/配置）；\n"
                "2) 执行可回滚的最小恢复动作（如重启对应用户级 systemd 服务、清理僵死锁、触发探活或重登脚本）；\n"
                "3) 第一行写 `成果：...` 并附实测命令退出码/状态；若全部账号均已失效需人类扫码/2FA，必须明确写出「需人工在账号池中心处理的原因」。"
            )
            tried_rep: list[str] = []
            last_rep_err = ""
            for rep_cand in (cands_repair or [cap])[:2]:
                if _rem() < 15.0:
                    break
                tried_rep.append(rep_cand)
                if rep_cand != cap:
                    cap = rep_cand
                    with _db(root) as con:
                        con.execute(
                            "UPDATE rooms SET captain = ?, members_json = ?, updated_at = ? WHERE room_id = ?",
                            (cap, json.dumps([cap], ensure_ascii=False), time.time(), repair_room_id),
                        )
                        con.execute(
                            "INSERT OR REPLACE INTO member_cursors (room_id, bot, last_seen_seq, fail_strikes, refusal_strikes, status, last_error, conversation_id) "
                            "VALUES (?, ?, 0, 0, 0, 'ok', '', '')",
                            (repair_room_id, cap),
                        )
                    rep_room["captain"] = cap
                    rep_room["members"] = [cap]
                    append_message(root, repair_room_id, "system", f"主修理工未完成，自动热切换备用 CLI 修理工 `{cap}` 继续排查。", msg_kind="repair_step", topic_idx=1)
                _update_progress(root, repair_room_id, phase="executing", topic=1, total_topics=2, note=f"CLI 修理工 `{cap}` 实机排查中", percent=65)
                fix_budget = max(12.0, min(140.0, _rem() - 50.0)) if _rem() > 70.0 else max(8.0, _rem() * 0.65)
                try:
                    ok_w, work_msg, err_w = await asyncio.wait_for(
                        _invoke_member(
                            root, rep_room, cap, fast_prompt,
                            msg_kind="collab_work", topic_idx=1, at_targets=["human"],
                            timeout_override=fix_budget,
                        ),
                        timeout=fix_budget + 8.0,
                    )
                    if ok_w and work_msg and not _is_failed_msg_text(str(work_msg.get("text") or "")):
                        work_text = str(work_msg["text"])
                        break
                    last_rep_err = err_w or (work_msg["text"] if work_msg else "无有效执行结果")
                except asyncio.TimeoutError:
                    last_rep_err = f"{cap} 单轮耗时达上限 ({round(fix_budget, 1)}s)"
                    append_message(root, repair_room_id, cap, f"成果：排查超时边界熔断（{last_rep_err}），转入复测。", msg_kind="collab_work", topic_idx=1)
            if not work_text:
                work_text = f"诊断与处置（已试 {', '.join(tried_rep)}）：{last_rep_err or heal_note or '无可用 CLI 执行结果'}"

            # Step 2: Live single-target verification probe within remaining time budget
            _update_progress(root, repair_room_id, phase="probing", topic=2, total_topics=2, note=f"真实保活复测 {target_bot}", percent=85)
            probe_detail = "预算耗尽，跳过复测"
            if p_rid and target_bot and _rem() > 10.0:
                probe_budget = max(8.0, min(70.0, _rem() - 6.0))
                try:
                    pf = await asyncio.wait_for(
                        preflight_room_members(root, p_rid, bots=[target_bot], emit_report=False),
                        timeout=probe_budget,
                    )
                    r_probe = (pf.get("results") or {}).get(target_bot) or {}
                    recovered = bool(r_probe.get("ok"))
                    recovered_acct = str(r_probe.get("account") or "")
                    probe_detail = str(r_probe.get("detail") or ("保活恢复通过" if recovered else "仍不可用"))
                except asyncio.TimeoutError:
                    probe_detail = f"复测超时 ({round(probe_budget, 1)}s)"
                except Exception as exc:
                    probe_detail = f"复测异常: {exc}"

        # Propagate revived cursor across the parent Project when recovered
        if recovered and p_rid and target_bot and parent_room:
            try:
                _sync_project_member_ok(
                    root,
                    parent_room["project_id"],
                    p_rid,
                    target_bot,
                    active_account=recovered_acct,
                    probe_detail=probe_detail,
                )
            except Exception:
                pass

        elapsed_s = round(time.monotonic() - t0, 2)
        manual_hint = ""
        if not recovered:
            if "无可用健康账号" in (probe_detail + " " + work_text) or "logged_out" in (probe_detail + " " + work_text).lower():
                manual_hint = "\n- **人工处理入口**：该池有效健康号已归零，请前往「账号池中心」对应标签页执行扫码/密码恢复或切换账号。"
        report_text = (
            f"@human **旁路修理终报（修理队长：`{cap}` · 模式：`fast_repair` · 耗时 `{elapsed_s}s` / 上限 `{int(budget)}s`）**\n"
            f"- **故障对象**：`{target_bot}`\n"
            f"- **真实复测结论**：{'[已恢复可用]' if recovered else '[仍需人工介入]'}（{probe_detail}）"
            f"{manual_hint}\n"
            f"- **根因与处置结果**：{work_text[:1100]}"
        )
        append_message(
            root, repair_room_id, cap, report_text,
            at_targets=["human"], msg_kind="final_report", stance="final_report",
        )
        if p_rid:
            append_message(
                root, p_rid, cap,
                (
                    f"**修理子群 `{repair_room_id}` 已完结**（修理队长 `{cap}` · 对象 `{target_bot}` · `{elapsed_s}s`）："
                    f"{'[已恢复可用]' if recovered else '[仍需人工介入]'} · {probe_detail[:120]}"
                ),
                at_targets=["human"],
                msg_kind="repair_notice",
                extra_visual={
                    "kind": "repair_link",
                    "repair_room_id": repair_room_id,
                    "repair_captain": cap,
                    "members": members,
                    "mode": "fast_repair",
                    "elapsed_s": elapsed_s,
                    "budget_sec": int(budget),
                    "failed_bot": target_bot,
                    "reason": probe_detail,
                    "recovered": recovered,
                },
            )

        append_message(
            root,
            repair_room_id,
            cap,
            (
                f"修理归档摘要（队长 `{cap}` · 对象 `{target_bot}` · `{elapsed_s}s`）："
                f"{'[已恢复可用]' if recovered else '[仍需人工介入]'} · {probe_detail[:180]}"
            ),
            msg_kind="retrospective",
            stance="retrospective",
        )
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'done', phase = 'done', updated_at = ? WHERE room_id = ?", (time.time(), repair_room_id))
        _update_progress(
            root, repair_room_id, phase="done", topic=2, total_topics=2,
            note=f"修理闭环完成 ({elapsed_s}s · {'已恢复' if recovered else '待人工'})", percent=100,
        )
        return {
            "ok": True,
            "repair_room_id": repair_room_id,
            "parent_room_id": p_rid,
            "repair_captain": cap,
            "members": members,
            "mode": "fast_repair",
            "elapsed_s": elapsed_s,
            "budget_sec": int(budget),
            "failed_bot": target_bot,
            "recovered": recovered,
            "probe_detail": probe_detail,
        }
    except asyncio.CancelledError:
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'idle', updated_at = ? WHERE room_id = ?", (time.time(), repair_room_id))
        raise
    except Exception as exc:
        with _db(root) as con:
            con.execute("UPDATE rooms SET status = 'error', updated_at = ? WHERE room_id = ?", (time.time(), repair_room_id))
        append_message(root, repair_room_id, "system", f"旁路修理子群执行异常：{exc}", msg_kind="health_alert")
        raise

#!/usr/bin/env python3
"""ACP Web Project 与主路/旁路多会话隔离引擎.

严格遵循 ACP 规范（管理员 2026-11-20 指令）：
1. 同一个 Slack 消息串 (thread_ts) 对应 Web 端一个独立的 Project；
2. 消息串中的主路对应 Project 中的 Session_Main；
3. 消息串中的每个旁路/子任务对应 Project 中的独立 Session_Bypass_<caller>；
4. 物理级上下文隔离，主路与旁路互不干扰、互不串音；
5. 持久化记录于 state/web_project_sessions.json。
"""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_STORE = ROOT / "state" / "web_project_sessions.json"


@dataclass
class SessionRecord:
    session_key: str
    session_id: str
    session_type: str  # "main" | "bypass" | "subtask"
    caller: str
    created_at: float
    last_active: float
    web_url: str = ""
    status: str = "active"


@dataclass
class ProjectRecord:
    thread_ts: str
    project_id: str
    name: str
    created_at: float
    updated_at: float
    sessions: Dict[str, Dict[str, Any]] = field(default_factory=dict)


class WebSessionRouter:
    """ACP Project & Session 路由管理器."""

    def __init__(self, store_path: Optional[pathlib.Path] = None):
        self.store = (store_path or DEFAULT_STORE).resolve()
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._cache: Dict[str, ProjectRecord] = {}
        self._load()

    def _load(self) -> None:
        if not self.store.exists():
            return
        try:
            raw = json.loads(self.store.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict):
                        self._cache[k] = ProjectRecord(
                            thread_ts=v.get("thread_ts", k),
                            project_id=v.get("project_id", f"proj_{k}"),
                            name=v.get("name", f"thread_{k}"),
                            created_at=v.get("created_at", time.time()),
                            updated_at=v.get("updated_at", time.time()),
                            sessions=v.get("sessions", {}),
                        )
        except Exception as e:
            # 文件损坏时防御性备份
            bak = self.store.with_suffix(f".bak-{int(time.time())}")
            try:
                self.store.rename(bak)
            except Exception:
                pass

    def _save(self) -> None:
        data = {}
        for k, v in self._cache.items():
            data[k] = asdict(v)
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store)

    @staticmethod
    def normalize_ts(thread_ts: str) -> str:
        s = str(thread_ts).strip()
        if not s:
            raise ValueError("thread_ts cannot be empty")
        return s

    def get_or_create_project(self, thread_ts: str, name: str = "") -> ProjectRecord:
        ts = self.normalize_ts(thread_ts)
        with self.lock:
            if ts in self._cache:
                return self._cache[ts]
            now = time.time()
            clean_ts = ts.replace(".", "_")
            proj = ProjectRecord(
                thread_ts=ts,
                project_id=f"proj_{clean_ts}_{uuid.uuid4().hex[:6]}",
                name=name or f"thread_{clean_ts}",
                created_at=now,
                updated_at=now,
                sessions={},
            )
            self._cache[ts] = proj
            self._save()
            return proj

    def get_or_create_session(
        self,
        thread_ts: str,
        session_type: str = "main",
        caller: str = "",
        name: str = "",
    ) -> SessionRecord:
        """主路分配 Session_Main，旁路分配 Session_Bypass_<caller>."""
        proj = self.get_or_create_project(thread_ts, name=name)
        ts = proj.thread_ts
        stype = session_type.lower()
        if stype == "main":
            skey = "main"
        elif stype == "bypass":
            c = (caller or "agent").lower().replace(" ", "_")
            skey = f"bypass:{c}"
        elif stype == "subtask":
            c = (caller or "task").lower().replace(" ", "_")
            skey = f"subtask:{c}"
        else:
            skey = f"custom:{stype}:{caller or 'default'}"

        with self.lock:
            cached_proj = self._cache[ts]
            now = time.time()
            if skey in cached_proj.sessions:
                sdata = cached_proj.sessions[skey]
                sdata["last_active"] = now
                cached_proj.updated_at = now
                self._save()
                return SessionRecord(**sdata)

            # 新建独立会话
            sid = f"sess_{skey.replace(':', '_')}_{uuid.uuid4().hex[:8]}"
            rec = SessionRecord(
                session_key=skey,
                session_id=sid,
                session_type=stype,
                caller=caller or "human",
                created_at=now,
                last_active=now,
                web_url="",
                status="active",
            )
            cached_proj.sessions[skey] = asdict(rec)
            cached_proj.updated_at = now
            self._save()
            return rec

    def route_turn(
        self,
        thread_ts: str,
        is_bypass: bool = False,
        caller: str = "",
    ) -> Tuple[str, str, str]:
        """为当前 turn 路由到专属 Project 与 Session.

        Returns: (project_id, session_id, session_key)
        """
        stype = "bypass" if is_bypass else "main"
        sess = self.get_or_create_session(thread_ts, session_type=stype, caller=caller)
        proj = self.get_or_create_project(thread_ts)
        return proj.project_id, sess.session_id, sess.session_key

    def bind_web_url(self, thread_ts: str, session_key: str, web_url: str) -> bool:
        ts = self.normalize_ts(thread_ts)
        with self.lock:
            if ts not in self._cache:
                return False
            proj = self._cache[ts]
            if session_key not in proj.sessions:
                return False
            proj.sessions[session_key]["web_url"] = web_url
            proj.updated_at = time.time()
            self._save()
            return True

    def list_sessions(self, thread_ts: str) -> List[SessionRecord]:
        ts = self.normalize_ts(thread_ts)
        with self.lock:
            if ts not in self._cache:
                return []
            proj = self._cache[ts]
            return [SessionRecord(**s) for s in proj.sessions.values()]


# 模块级全局单例
_GLOBAL_ROUTER: Optional[WebSessionRouter] = None


def get_session_router() -> WebSessionRouter:
    global _GLOBAL_ROUTER
    if _GLOBAL_ROUTER is None:
        _GLOBAL_ROUTER = WebSessionRouter()
    return _GLOBAL_ROUTER

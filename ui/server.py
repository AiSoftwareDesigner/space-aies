#!/usr/bin/env python3
"""AI Group Chat Management Web UI & Control Plane API (:8090)."""
from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import ops_helper as ops  # noqa: E402
import pools_helper as pools  # noqa: E402
import antigravity_plus as agy_plus  # noqa: E402
import solo_helper as solo  # noqa: E402
import email_directory as email_dir  # noqa: E402
import gmail_account_ops as gmail_ops  # noqa: E402
import host_bridge_helper as host_bridge  # noqa: E402
import video_bases_helper as video_bases  # noqa: E402
import creative_studio_helper as creative_studio  # noqa: E402
import desktop_login_flow as login_flow  # noqa: E402
import free_platform_plugins as fpp  # noqa: E402
import platform_plugins as platform_plug  # noqa: E402
import plugin_security as plugin_sec  # noqa: E402
import plugin_marketplace as plugin_mkt  # noqa: E402
import remote_device_plugins as remote_plug  # noqa: E402
import network_helper as net_helper  # noqa: E402
import scrcpy_bridge  # noqa: E402
import bot_desktop_engine  # noqa: E402
import seal_targets  # noqa: E402
import x_account_pool as x_pool  # noqa: E402

BIN_DIR = Path(__file__).resolve().parents[1] / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))
import web_group_bus as group_bus  # noqa: E402

COOKIE_NAME = "agui_session"
SESSION_TTL_SEC = 7 * 86400
DEFAULT_ROOT = Path(os.environ.get("OPENAB_HOME") or Path(__file__).resolve().parents[1])
STATIC_DIST = UI_DIR / "frontend" / "dist"
_TRUSTED_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale CGNAT / SSH jump peers
)


def _is_trusted_peer(remote: str | None) -> bool:
    raw = str(remote or "").strip()
    if not raw:
        return False
    if "%" in raw:
        raw = raw.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _TRUSTED_NETS)


def ensure_ui_auth(root: Path, override_token: str = "") -> tuple[Path, dict[str, Any]]:
    auth_path = root / "state" / "ui_auth.json"
    data = pools.load_json(auth_path, {})
    changed = False
    if override_token:
        data["token"] = override_token
        changed = True
    if not data.get("token"):
        data["token"] = "agui-" + secrets.token_hex(16)
        changed = True
    if not data.get("cookie_secret"):
        data["cookie_secret"] = secrets.token_hex(24)
        changed = True
    if changed or not auth_path.exists():
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = auth_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, auth_path)
    return auth_path, data


def make_session_cookie(cookie_secret: str, exp: int) -> str:
    msg = str(exp).encode("ascii")
    sig = hmac.new(cookie_secret.encode("ascii"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_session_cookie(val: str, cookie_secret: str) -> bool:
    if not val or "." not in val:
        return False
    exp_str, sig = val.split(".", 1)
    if not exp_str.isdigit():
        return False
    exp = int(exp_str)
    if exp < int(time.time()):
        return False
    expected = hmac.new(cookie_secret.encode("ascii"), exp_str.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


class AiGroupChatUiApp:
    def __init__(
        self,
        root: Path,
        static_dir: Path = STATIC_DIST,
        override_token: str = "",
        *,
        require_auth: bool = True,
        trust_local: bool = False,
    ):
        self.root = root
        self.static_dir = static_dir
        self.require_auth = bool(require_auth)
        self.trust_local = bool(trust_local)
        self.auth_path, self.auth = ensure_ui_auth(root, override_token=override_token)
        self._group_tasks: dict[str, asyncio.Task[Any]] = {}
        self._preflight_tasks: dict[str, asyncio.Task[Any]] = {}
        self._bg_task: asyncio.Task[Any] | None = None
        self._group_health_task: asyncio.Task[Any] | None = None
        self._gmail_keepalive_task: asyncio.Task[Any] | None = None
        self._recover_task: asyncio.Task[Any] | None = None
        self._overview_inflight: asyncio.Task[dict[str, Any]] | None = None
        self._static_gz_cache: dict[str, tuple[int, int, bytes, str]] = {}
        self._emails_resp_cache: dict[str, tuple[int, Any, bytes, bytes]] = {}
        self._read_cache: dict[str, tuple[float, Any]] = {}
        self._read_inflight: dict[str, asyncio.Task[Any]] = {}
        self._overview_warmer_task: asyncio.Task[Any] | None = None
        self._cache_epoch: int = 0
        self._key_epochs: dict[str, int] = {}
        import concurrent.futures, functools
        self._functools = functools
        self._desktop_executor = concurrent.futures.ThreadPoolExecutor(max_workers=12, thread_name_prefix="agui-desk")
        self._stream_frame_executor = concurrent.futures.ThreadPoolExecutor(max_workers=10, thread_name_prefix="agui-frame")
        self._stream_input_executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="agui-input")
        self._active_remote_ws: set[Any] = set()
        self._read_executor = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="agui-read")
        self._agy_quota_jobs: dict[str, dict[str, Any]] = {}
        self._agy_quota_tasks: dict[str, asyncio.Task[Any]] = {}
        self._agy_auto_switch_lock: asyncio.Lock = asyncio.Lock()
        self._solo_jobs: dict[str, dict[str, Any]] = {}
        self._solo_tasks: dict[str, asyncio.Task[Any]] = {}

    async def _run_desktop(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._desktop_executor, self._functools.partial(fn, *args, **kwargs))

    async def _run_stream_frame(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._stream_frame_executor, self._functools.partial(fn, *args, **kwargs))

    async def _run_stream_input(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._stream_input_executor, self._functools.partial(fn, *args, **kwargs))

    async def _run_read(self, fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._read_executor, self._functools.partial(fn, *args, **kwargs))

    def mark_cache_stale(self, prefix: str) -> None:
        """Mark matching cache entries stale so next read serves SWR immediately and refreshes asynchronously."""
        stale_ts = max(0.0, time.monotonic() - 35.0)
        for k in list(self._read_cache):
            if k == prefix or k.startswith(prefix):
                _, val = self._read_cache[k]
                self._read_cache[k] = (stale_ts, val)

    def invalidate_read_cache(self, prefix: str = "") -> None:
        if not prefix:
            self._cache_epoch += 1
            for k in [k for k in self._read_cache if not k.startswith("solo:extensions:")]:
                self._read_cache.pop(k, None)
            for k in [k for k in self._read_inflight if not k.startswith("solo:extensions:")]:
                self._read_inflight.pop(k, None)
            for k in [k for k in self._key_epochs if not k.startswith("solo:extensions:")]:
                self._key_epochs[k] = self._key_epochs.get(k, 0) + 1
        else:
            matched = {
                k for k in (set(self._read_cache) | set(self._read_inflight) | set(self._key_epochs))
                if k.startswith(prefix)
            }
            matched.add(prefix)
            for k in matched:
                self._read_cache.pop(k, None)
                self._read_inflight.pop(k, None)
                self._key_epochs[k] = self._key_epochs.get(k, 0) + 1

    def _schedule_refresh(self, key: str, compute_coro_fn, *, force_new: bool = False) -> asyncio.Task[Any]:
        if force_new:
            self._read_inflight.pop(key, None)
            self._key_epochs[key] = self._key_epochs.get(key, 0) + 1
        task = self._read_inflight.get(key)
        if task is None or task.done():
            global_epoch = self._cache_epoch
            key_epoch = self._key_epochs.get(key, 0)
            async def _run():
                try:
                    val = await compute_coro_fn()
                    if self._cache_epoch == global_epoch and self._key_epochs.get(key, 0) == key_epoch:
                        self._read_cache[key] = (time.monotonic(), val)
                    return val
                finally:
                    cur = self._read_inflight.get(key)
                    if cur is asyncio.current_task():
                        self._read_inflight.pop(key, None)
            task = asyncio.create_task(_run())
            self._read_inflight[key] = task
        return task

    async def _cached_fetch(self, key: str, ttl: float, compute_coro_fn, *, force: bool = False, stale_ttl: float = 0.0) -> Any:
        now = time.monotonic()
        if not force:
            ent = self._read_cache.get(key)
            if ent:
                age = now - ent[0]
                if age < ttl:
                    return ent[1]
                if stale_ttl > ttl and age < stale_ttl:
                    # Stale-While-Revalidate: return fast snapshot now and refresh silently in background
                    self._schedule_refresh(key, compute_coro_fn)
                    return ent[1]
        task = self._schedule_refresh(key, compute_coro_fn, force_new=force)
        return await asyncio.shield(task)

    async def _wb_daily_scheduler_loop(self) -> None:
        cst = timezone(timedelta(hours=8))
        try:
            await asyncio.sleep(8.0)
            cache = pools.load_wb_credits_cache(self.root)
            if not cache.get("updated_at") or (time.time() - float(cache.get("updated_at") or 0)) > 1800:
                try:
                    await asyncio.to_thread(pools.refresh_workbuddy_credits, self.root)
                except Exception as exc:
                    print(f"[agui] initial workbuddy credits refresh failed: {exc}", flush=True)
            while True:
                try:
                    cfg = pools.load_wb_checkin_config(self.root)
                    hist = pools.load_wb_checkin_history(self.root)
                    now_cst = datetime.now(cst)
                    today_str = now_cst.strftime("%Y-%m-%d")
                    if cfg.get("enabled") and (now_cst.hour, now_cst.minute) >= (int(cfg["hour"]), int(cfg["minute"])) and hist.get("last_auto_date") != today_str:
                        res = await asyncio.to_thread(pools.run_workbuddy_checkin, self.root, trigger="auto")
                        print(f"[agui] workbuddy daily auto check-in ({today_str}): {res.get('checked_in')} claimed, {res.get('activity_inactive')} inactive, delta={res.get('rewards_delta')}", flush=True)
                    else:
                        cache = pools.load_wb_credits_cache(self.root)
                        if (time.time() - float(cache.get("updated_at") or 0)) > 3600:
                            await asyncio.to_thread(pools.refresh_workbuddy_credits, self.root)
                except Exception as exc:
                    print(f"[agui] workbuddy scheduler tick error: {exc}", flush=True)
                await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            raise

    async def _group_health_scheduler_loop(self) -> None:
        try:
            await asyncio.sleep(15.0)
            while True:
                try:
                    await group_bus.tick_scheduled_room_health(self.root)
                except Exception as exc:
                    print(f"[agui] group scheduled health check error: {exc}", flush=True)
                await asyncio.sleep(20.0)
        except asyncio.CancelledError:
            raise

    async def _gmail_keepalive_scheduler_loop(self) -> None:
        try:
            await asyncio.sleep(25.0)
            while True:
                try:
                    tick_res = await asyncio.to_thread(email_dir.tick_gmail_keepalive, self.root, force=False)
                    if isinstance(tick_res, dict) and not tick_res.get("skipped"):
                        if any(tick_res.get(k) for k in ("synced", "harvest_imported", "harvest_local_imported", "http_promoted", "logged_in", "onboard_scheduled")):
                            self.invalidate_read_cache("overview")
                            self.invalidate_read_cache("emails:")
                            self.invalidate_read_cache("pool:")
                except Exception as exc:
                    print(f"[agui] gmail keepalive tick error: {exc}", flush=True)
                await asyncio.sleep(180.0)
        except asyncio.CancelledError:
            raise

    async def _recover_interrupted_group_rooms(self) -> None:
        try:
            await asyncio.sleep(2.0)
            rec = await asyncio.to_thread(group_bus.recover_interrupted_rooms, self.root)
            cleared = rec.get("cleared_running") or []
            resumed = rec.get("resume_room_ids") or []
            if cleared or resumed:
                print(f"[agui] group recovery: cleared_running={cleared}, auto_resuming={resumed}", flush=True)
            for rid in resumed:
                cur_t = self._group_tasks.get(rid)
                if not cur_t or cur_t.done():
                    self._group_tasks[rid] = asyncio.create_task(
                        group_bus.resume_after_captain_switch(
                            self.root, rid, {"old_captain": "", "reason": "service_restart_auto_resume", "auto_resume": True}
                        )
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[agui] group recovery error: {exc}", flush=True)

    async def _on_startup(self, _app: web.Application) -> None:
        if str(self.root).startswith(tempfile.gettempdir()) and os.environ.get("AGUI_ENABLE_BG_SCHEDULER") != "1":
            return
        inline_schedulers = os.environ.get("AGUI_DISABLE_INLINE_SCHEDULERS", "0") != "1"
        if inline_schedulers:
            if self._bg_task is None or self._bg_task.done():
                self._bg_task = asyncio.create_task(self._wb_daily_scheduler_loop())
            if self._group_health_task is None or self._group_health_task.done():
                self._group_health_task = asyncio.create_task(self._group_health_scheduler_loop())
            if self._gmail_keepalive_task is None or self._gmail_keepalive_task.done():
                self._gmail_keepalive_task = asyncio.create_task(self._gmail_keepalive_scheduler_loop())
            if getattr(self, "_agy_auto_task", None) is None or self._agy_auto_task.done():
                self._agy_auto_task = asyncio.create_task(self._antigravity_automation_scheduler_loop())
        else:
            print("[agui] inline schedulers disabled (delegated to aigroupchat-worker.service)", flush=True)
        if self._recover_task is None or self._recover_task.done():
            self._recover_task = asyncio.create_task(self._recover_interrupted_group_rooms())
        if getattr(self, "_overview_warmer_task", None) is None or self._overview_warmer_task.done():
            self._overview_warmer_task = asyncio.create_task(self._overview_warmer_loop())
        async def _warmup() -> None:
            await asyncio.sleep(0.3)
            try:
                await asyncio.gather(
                    self._cached_fetch("overview", 2.0, self._compute_overview_payload),
                    self._cached_fetch("emails:all", 12.0, lambda: asyncio.to_thread(email_dir.list_email_directory, self.root, scope="all")),
                    self._cached_fetch("solo:models", 20.0, lambda: asyncio.to_thread(pools.list_agent_models, self.root), stale_ttl=120.0),
                    return_exceptions=True,
                )
                for _warm_bot in ("antigravity", "geminiweb", "chatgpt", "workbuddy"):
                    await self._cached_fetch(
                        f"solo:accounts:{_warm_bot}:c",
                        12.0,
                        lambda b=_warm_bot: asyncio.to_thread(solo.list_solo_accounts, self.root, b, compact=True),
                        stale_ttl=60.0,
                    )
            except Exception:
                pass
        asyncio.create_task(_warmup())

    async def _on_cleanup(self, _app: web.Application) -> None:
        try:
            pools.cancel_all_active_jobs()
        except Exception:
            pass
        try:
            email_dir.cancel_all_seal_jobs()
        except Exception:
            pass
        try:
            scrcpy_bridge.close_all_sessions()
        except Exception:
            pass
        pending_tasks: list[asyncio.Task[Any]] = []
        for task_map in (self._group_tasks, self._preflight_tasks, self._solo_tasks, getattr(self, "_agy_quota_tasks", {}), getattr(self, "_read_inflight", {})):
            for _rid, t in list(task_map.items()):
                if t and not t.done():
                    t.cancel()
                    pending_tasks.append(t)
            task_map.clear()
        if pending_tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*pending_tasks, return_exceptions=True), timeout=3.0)
            except (asyncio.TimeoutError, Exception):
                pass
        bg_tasks: list[asyncio.Task[Any]] = []
        for _t_attr in ("_bg_task", "_group_health_task", "_gmail_keepalive_task", "_recover_task", "_agy_auto_task", "_overview_warmer_task"):
            _t = getattr(self, _t_attr, None)
            if _t is not None and not _t.done():
                _t.cancel()
                bg_tasks.append(_t)
            setattr(self, _t_attr, None)
        if bg_tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*bg_tasks, return_exceptions=True), timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pass
        for _ws in list(getattr(self, "_active_remote_ws", ())):
            if not _ws.closed:
                try:
                    await _ws.close()
                except Exception:
                    pass
        self._active_remote_ws.clear()
        for _ex_attr in ("_read_executor", "_desktop_executor", "_stream_frame_executor", "_stream_input_executor"):
            _ex = getattr(self, _ex_attr, None)
            if _ex is not None:
                try:
                    _ex.shutdown(wait=(_ex_attr == "_read_executor"), cancel_futures=True)
                except Exception:
                    pass

    def _want_preflight(self, body: dict[str, Any] | None) -> bool:
        b = body or {}
        if "preflight" in b:
            return bool(b["preflight"])
        if "auto_preflight" in b:
            return bool(b["auto_preflight"])
        return (not str(self.root).startswith(tempfile.gettempdir())) or (os.environ.get("AGUI_ENABLE_AUTO_PREFLIGHT") == "1")

    async def _await_room_preflight(self, rid: str, timeout: float = 48.0) -> None:
        pf = self._preflight_tasks.get(rid)
        if pf and not pf.done():
            try:
                await asyncio.wait_for(asyncio.shield(pf), timeout=timeout)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass

    def _auth_required_for_request(self, request: web.Request) -> bool:
        if not self.require_auth:
            return False
        if self.trust_local and _is_trusted_peer(request.remote):
            return False
        return True

    def _is_authenticated(self, request: web.Request) -> bool:
        if not self._auth_required_for_request(request):
            return True
        expected = str(self.auth.get("token") or "")
        if not expected:
            return True
        auth_hdr = request.headers.get("Authorization") or ""
        if auth_hdr.startswith("Bearer ") and secrets.compare_digest(auth_hdr[7:].strip(), expected):
            return True
        x_tok = request.headers.get("X-UI-Token") or ""
        if x_tok and secrets.compare_digest(x_tok.strip(), expected):
            return True
        if request.path == "/api/network/join-script":
            q_tok = request.query.get("token") or ""
            if q_tok and secrets.compare_digest(q_tok.strip(), expected):
                return True
        cookie_val = request.cookies.get(COOKIE_NAME) or ""
        if verify_session_cookie(cookie_val, str(self.auth.get("cookie_secret") or "")):
            return True
        return False

    @web.middleware
    async def gzip_middleware(self, request: web.Request, handler):
        resp = await handler(request)
        if isinstance(resp, web.WebSocketResponse) or resp.status < 200 or resp.status in (204, 304):
            return resp
        if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
            return resp
        if resp.headers.get("Content-Encoding"):
            return resp

        if isinstance(resp, web.FileResponse):
            fpath = getattr(resp, "_path", None)
            if fpath is None:
                return resp
            p = Path(fpath)
            ext = p.suffix.lower()
            if ext not in (".js", ".mjs", ".css", ".html", ".svg", ".json"):
                return resp
            try:
                st = p.stat()
            except OSError:
                return resp
            if st.st_size < 1024 or st.st_size > 8 * 1024 * 1024:
                return resp
            cache_key = str(p)
            cached = self._static_gz_cache.get(cache_key)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                gz_bytes, ctype = cached[2], cached[3]
            else:
                raw_bytes = await self._run_read(p.read_bytes)
                gz_bytes = await self._run_read(gzip.compress, raw_bytes, 4)
                ctype = {
                    ".js": "application/javascript",
                    ".mjs": "application/javascript",
                    ".css": "text/css",
                    ".html": "text/html",
                    ".svg": "image/svg+xml",
                    ".json": "application/json",
                }.get(ext, "application/octet-stream")
                if len(self._static_gz_cache) > 128:
                    self._static_gz_cache.clear()
                self._static_gz_cache[cache_key] = (st.st_mtime_ns, st.st_size, gz_bytes, ctype)
            hdrs = {
                "Content-Encoding": "gzip",
                "Vary": "Accept-Encoding",
                "Content-Type": f"{ctype}; charset=utf-8",
            }
            if "/assets/" in request.path:
                hdrs["Cache-Control"] = "public, max-age=31536000, immutable"
            elif ext == ".html" or request.path == "/":
                hdrs["Cache-Control"] = "no-store"
            return web.Response(status=resp.status, body=gz_bytes, headers=hdrs)

        body = getattr(resp, "body", None)
        if not isinstance(body, (bytes, bytearray)) or len(body) < 1024:
            return resp
        ctype = (resp.content_type or "").lower()
        if not (ctype.startswith("application/json") or ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml")):
            return resp
        gz_bytes = gzip.compress(bytes(body), compresslevel=3) if len(body) < 65536 else await self._run_read(gzip.compress, bytes(body), 3)
        if len(gz_bytes) >= len(body):
            return resp
        resp.body = gz_bytes
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
        return resp

    @web.middleware
    async def auth_middleware(self, request: web.Request, handler):
        if request.method == "OPTIONS":
            return web.Response(status=204)
        path = request.path
        if path == "/health" or not path.startswith("/api/") or path.startswith("/api/auth/"):
            return await handler(request)
        if not self._is_authenticated(request):
            return web.json_response({"error": "Unauthorized", "auth_required": True}, status=401)
        try:
            resp = await handler(request)
            if (
                request.method not in ("GET", "HEAD", "OPTIONS")
                and not path.startswith("/api/emails/fetch-code")
                and not path.startswith("/api/emails/inbox/")
                and not path.startswith("/api/emails/reveal")
                and not path.startswith("/api/emails/open-desktop")
                and not path.startswith("/api/solo/chat")
                and not path.startswith("/api/solo/upload")
                and path != "/api/pools/remote-desktop/input"
                and path != "/api/internal/cache-stale"
            ):
                _is_bg_email_job = path.startswith((
                    "/api/emails/gmail/seal-job",
                    "/api/emails/gmail/keepalive",
                    "/api/emails/gmail/interactive-login",
                    "/api/emails/gmail/account-ops",
                    "/api/emails/steward/",
                ))
                _is_non_email_route = path.startswith((
                    "/api/rooms",
                    "/api/group",
                    "/api/remote",
                    "/api/desktop",
                    "/api/solo",
                    "/api/marketplace",
                    "/api/platform-plugins",
                    "/api/creative",
                    "/api/video",
                    "/api/network",
                ))
                if _is_bg_email_job or _is_non_email_route:
                    self.mark_cache_stale("emails:")
                    if not _is_bg_email_job:
                        for _k in [k for k in list(self._read_cache) if not k.startswith(("emails:", "solo:extensions:"))]:
                            self._read_cache.pop(_k, None)
                        for _k in [k for k in list(self._read_inflight) if not k.startswith(("emails:", "solo:extensions:"))]:
                            self._read_inflight.pop(_k, None)
                        for _k in [k for k in list(self._key_epochs) if not k.startswith(("emails:", "solo:extensions:"))]:
                            self._key_epochs[_k] = self._key_epochs.get(_k, 0) + 1
                else:
                    self.invalidate_read_cache()
            return resp
        except web.HTTPException:
            raise
        except pools.ReloginConflictError as exc:
            return web.json_response({"error": str(exc), "active_job_id": exc.active_job_id}, status=409)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except KeyError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except PermissionError as exc:
            return web.json_response({"error": str(exc)}, status=403)
        except FileNotFoundError as exc:
            return web.json_response({"error": f"Not found: {exc}"}, status=404)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "aigroupchat-ui", "root": str(self.root)})

    async def handle_session(self, request: web.Request) -> web.Response:
        return web.json_response({
            "authenticated": self._is_authenticated(request),
            "auth_required": self._auth_required_for_request(request),
        })

    async def handle_login(self, request: web.Request) -> web.Response:
        body = await request.json()
        supplied = str(body.get("token") or "").strip()
        expected = str(self.auth.get("token") or "")
        if not supplied or not secrets.compare_digest(supplied, expected):
            return web.json_response({"ok": False, "error": "访问口令不正确"}, status=401)
        exp = int(time.time()) + SESSION_TTL_SEC
        cookie_val = make_session_cookie(str(self.auth["cookie_secret"]), exp)
        resp = web.json_response({"ok": True, "authenticated": True, "expires_at": exp})
        resp.set_cookie(COOKIE_NAME, cookie_val, max_age=SESSION_TTL_SEC, httponly=True, samesite="Lax", path="/")
        return resp

    async def handle_logout(self, _request: web.Request) -> web.Response:
        resp = web.json_response({"ok": True, "authenticated": False})
        resp.del_cookie(COOKIE_NAME, path="/")
        return resp

    async def _overview_warmer_loop(self) -> None:
        try:
            await asyncio.sleep(20.0)
            while True:
                try:
                    await asyncio.gather(
                        self._cached_fetch("overview", 20.0, self._compute_overview_payload, stale_ttl=120.0),
                        self._cached_fetch(
                            "emails:all",
                            30.0,
                            lambda: asyncio.to_thread(email_dir.list_email_directory, self.root, scope="all"),
                            stale_ttl=300.0,
                        ),
                        return_exceptions=True,
                    )
                except Exception:
                    pass
                await asyncio.sleep(25.0)
        except asyncio.CancelledError:
            raise

    async def _compute_overview_payload(self, include_bridges: bool = False) -> dict[str, Any]:
        tasks = [
            self._run_read(ops.read_host_metrics, self.root),
            self._run_read(ops.list_services, self.root),
            self._run_read(pools.list_all_pools, self.root, True),
            self._cached_fetch("orch:summary", 30.0, lambda: self._run_read(ops.read_orchestration, self.root), stale_ttl=180.0),
            self._run_read(email_dir.get_steward_overview_summary, self.root),
        ]
        if include_bridges:
            tasks.append(self._cached_fetch("bridges", 12.0, lambda: self._run_read(ops.read_bridges_overview, self.root), stale_ttl=120.0))
        results = await asyncio.gather(*tasks)
        host, services, pool_list, orch, email_steward = results[:5]
        bridges = results[5] if include_bridges else None

        total_accts = sum(p["summary"]["total"] for p in pool_list)
        ok_accts = sum(p["summary"]["ok"] for p in pool_list)
        cd_accts = sum(p["summary"]["cooldown"] for p in pool_list)
        inv_accts = sum(p["summary"]["invalid"] for p in pool_list)
        dis_accts = sum(p["summary"]["disabled"] for p in pool_list)

        return {
            "ts": int(time.time()),
            "host": host,
            "services_summary": {
                "total": len(services),
                "active": sum(1 for s in services if s["active"]),
                "bots_total": sum(1 for s in services if s["group"] == "bots"),
                "bots_active": sum(1 for s in services if s["group"] == "bots" and s["active"]),
            },
            "pools_summary": {
                "pools_count": len(pool_list),
                "accounts_total": total_accts,
                "ok": ok_accts,
                "cooldown": cd_accts,
                "invalid": inv_accts,
                "disabled": dis_accts,
            },
            "services": services,
            "pools": pool_list,
            "orchestration_summary": {
                "default_captain": orch["default_captain"],
                "vice_captain": orch["vice_captain"],
                "threads_total": orch["threads_total"],
                "debates_total": orch["debates_total"],
                "collabs_total": orch["collabs_total"],
                "memories_total": orch["memories_total"],
                "busy_active": len(orch["concurrency"]["busy"]["active"]),
                "busy_zombie": len(orch["concurrency"]["busy"]["zombie"]),
                "busy_stale": orch["concurrency"]["busy"]["stale_count"],
                "side_active": len(orch["concurrency"]["side"]["active"]),
                "side_zombie": len(orch["concurrency"]["side"]["zombie"]),
                "repairman": orch["repairman"].get("repairman", ""),
                "limits": orch["limits"],
            },
            "bridges": bridges,
            "email_steward": email_steward,
            "remote_plugins": remote_plug.list_remote_plugins(self.root, include_verification=False),
        }

    async def handle_video_bases(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(video_bases.build_video_bases_payload, self.root))

    async def handle_video_bases_probe_nodes(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        ids = body.get("ids") if isinstance(body.get("ids"), list) else None
        return web.json_response(await asyncio.to_thread(video_bases.probe_hardware_nodes, self.root, ids=ids))

    async def handle_video_bases_probe_accounts(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        slugs = body.get("slugs") if isinstance(body.get("slugs"), list) else None
        return web.json_response(await asyncio.to_thread(video_bases.start_account_probe_job, self.root, slugs=slugs))

    async def handle_video_bases_probe_account_status(self, request: web.Request) -> web.Response:
        jid = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(video_bases.get_account_probe_job, jid))

    async def handle_video_bases_free_instance_upsert(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            result = await asyncio.to_thread(video_bases.upsert_free_instance, self.root, body if isinstance(body, dict) else {})
            return web.json_response({"ok": True, **result})
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=500)

    async def handle_video_bases_platform_switch(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            result = await asyncio.to_thread(
                video_bases.switch_platform_account,
                self.root,
                str(body.get("platform_id") or "").strip(),
                str(body.get("account") or "").strip(),
            )
            return web.json_response({"ok": True, **result})
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=500)

    async def handle_video_bases_account_update(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(
                video_bases.update_account_record,
                self.root,
                str(body.get("email") or ""),
                body.get("patch") if isinstance(body.get("patch"), dict) else {},
            )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_sessions_list(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(creative_studio.list_sessions, self.root))

    async def handle_creative_session_create(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        return web.json_response(await asyncio.to_thread(creative_studio.create_session, self.root, body if isinstance(body, dict) else {}))

    async def handle_creative_session_detail(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        try:
            return web.json_response(await asyncio.to_thread(creative_studio.get_session_detail, self.root, sid))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_session_patch(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        body = await request.json() if request.can_read_body else {}
        try:
            return web.json_response(await asyncio.to_thread(creative_studio.update_session, self.root, sid, body if isinstance(body, dict) else {}))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_session_delete(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        try:
            return web.json_response(await asyncio.to_thread(creative_studio.delete_session, self.root, sid))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_upload(self, request: web.Request) -> web.Response:
        ctype = (request.content_type or "").lower()
        try:
            if ctype.startswith("multipart/"):
                reader = await request.multipart()
                session_id = ""
                role_tag = "reference"
                kind = ""
                filename = "upload.bin"
                mime = ""
                raw_bytes = b""
                async for part in reader:
                    if part.name == "session_id":
                        session_id = (await part.text()).strip()
                    elif part.name == "role_tag":
                        role_tag = (await part.text()).strip() or "reference"
                    elif part.name == "kind":
                        kind = (await part.text()).strip()
                    elif part.name == "file":
                        filename = part.filename or filename
                        mime = part.headers.get("Content-Type", "")
                        chunks = []
                        total = 0
                        while True:
                            chunk = await part.read_chunk(65536)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > creative_studio.MAX_UPLOAD_BYTES:
                                raise ValueError("Uploaded file exceeds limit")
                            chunks.append(chunk)
                        raw_bytes = b"".join(chunks)
                asset = await asyncio.to_thread(
                    creative_studio.save_asset_bytes,
                    self.root,
                    session_id,
                    filename=filename,
                    mime=mime,
                    raw_bytes=raw_bytes,
                    role_tag=role_tag,
                    kind=kind,
                )
            else:
                body = await request.json() if request.can_read_body else {}
                body = body if isinstance(body, dict) else {}
                asset = await asyncio.to_thread(
                    creative_studio.save_uploaded_asset,
                    self.root,
                    str(body.get("session_id") or ""),
                    filename=str(body.get("filename") or "upload.png"),
                    mime=str(body.get("mime") or ""),
                    data_b64=str(body.get("data_b64") or ""),
                    role_tag=str(body.get("role_tag") or "reference"),
                    kind=str(body.get("kind") or ""),
                )
            return web.json_response({"ok": True, "asset": asset})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_asset_serve(self, request: web.Request) -> web.Response:
        aid = request.match_info["asset_id"]
        try:
            fpath, mime, filename = await asyncio.to_thread(creative_studio.resolve_asset_file, self.root, aid)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except FileNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        headers = {"Cache-Control": "private, max-age=3600"}
        if str(request.query.get("download") or "") in ("1", "true"):
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return web.FileResponse(fpath, headers=headers)

    async def handle_creative_chat(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await creative_studio.submit_creative_turn(self.root, body)
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_job_status(self, request: web.Request) -> web.Response:
        jid = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(creative_studio.get_job_status, self.root, jid))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_job_cancel(self, request: web.Request) -> web.Response:
        jid = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(creative_studio.cancel_job, self.root, jid))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_job_retry(self, request: web.Request) -> web.Response:
        jid = request.match_info["job_id"]
        body = await request.json() if request.can_read_body else {}
        try:
            return web.json_response(await creative_studio.retry_job(self.root, jid, body if isinstance(body, dict) else {}))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_creative_compose(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        body = await request.json() if request.can_read_body else {}
        try:
            res = await asyncio.to_thread(creative_studio.compose_assets_ffmpeg, self.root, sid, body if isinstance(body, dict) else {})
            return web.json_response(res)
        except FileNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_overview(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        include_bridges = str((request.query.get("include_bridges") if request is not None else "") or "") in ("1", "true")
        if include_bridges:
            payload = await self._cached_fetch("overview:full", 12.0, lambda: self._compute_overview_payload(include_bridges=True), force=force, stale_ttl=120.0)
        else:
            payload = await self._cached_fetch("overview", 12.0, self._compute_overview_payload, force=force, stale_ttl=120.0)
        return web.json_response(payload)

    async def handle_network_overview(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        include_nc = str((request.query.get("netcheck") if request is not None else "") or "") in ("1", "true")
        if include_nc:
            payload = await asyncio.to_thread(net_helper.build_network_payload, self.root, include_netcheck=True)
            self._read_cache["network_overview"] = (time.monotonic(), payload)
            return web.json_response(payload)
        payload = await self._cached_fetch(
            "network_overview",
            4.0,
            lambda: asyncio.to_thread(net_helper.build_network_payload, self.root, include_netcheck=False),
            force=force,
            stale_ttl=30.0,
        )
        return web.json_response(payload)

    async def handle_network_netcheck(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(net_helper.run_tailscale_netcheck)
        self._read_cache.pop("network_overview", None)
        return web.json_response(res)

    async def handle_network_ping(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            st = await asyncio.to_thread(net_helper.load_network_state, self.root)
            prov = str(body.get("provider_id") or st.get("active_provider") or "tailscale")
            res = await asyncio.to_thread(
                net_helper.ping_mesh_peer,
                str(body.get("target") or ""),
                int(body.get("count") or 2),
                prov,
                self.root,
            )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_provider_select(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            res = await asyncio.to_thread(
                net_helper.switch_or_configure_provider,
                self.root,
                body if isinstance(body, dict) else {},
            )
            self._read_cache.pop("network_overview", None)
            self._read_cache.pop("overview", None)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_provider_daemon(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(
                net_helper.control_provider_daemon,
                self.root,
                str(body.get("provider_id") or ""),
                str(body.get("action") or "restart"),
            )
            self._read_cache.pop("network_overview", None)
            self._read_cache.pop("overview", None)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_easytier_deploy_peer(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            job = await asyncio.to_thread(
                net_helper.start_peer_deploy_job,
                self.root,
                body if isinstance(body, dict) else {},
            )
            self._read_cache.pop("network_overview", None)
            return web.json_response({"ok": True, **job})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_peer_profile(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            res = await asyncio.to_thread(
                net_helper.upsert_peer_profile,
                self.root,
                body if isinstance(body, dict) else {},
            )
            self._read_cache.pop("network_overview", None)
            self._read_cache.pop("overview", None)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_join_script(self, request: web.Request) -> web.Response:
        enable_ui = str(request.query.get("ui_proxy") or "").strip().lower() in ("1", "true", "yes")
        script_txt = await asyncio.to_thread(
            net_helper.render_standalone_join_shell_script,
            self.root,
            enable_ui_proxy=enable_ui,
        )
        return web.Response(text=script_txt, content_type="text/x-shellscript", charset="utf-8")

    async def handle_network_plugin_install(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            job = await asyncio.to_thread(
                net_helper.start_plugin_install_job,
                self.root,
                str(body.get("provider_id") or ""),
                body.get("config") if isinstance(body.get("config"), dict) else None,
            )
            self._read_cache.pop("network_overview", None)
            return web.json_response({"ok": True, **job})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_plugin_job_status(self, request: web.Request) -> web.Response:
        jid = request.match_info["job_id"]
        try:
            job = await asyncio.to_thread(net_helper.get_plugin_install_job, jid)
            return web.json_response({"ok": True, **job})
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_network_plugin_register(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            entry = await asyncio.to_thread(
                net_helper.register_custom_plugin,
                self.root,
                body if isinstance(body, dict) else {},
            )
            self._read_cache.pop("network_overview", None)
            return web.json_response({"ok": True, "plugin": entry})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_network_plugin_uninstall(self, request: web.Request) -> web.Response:
        pid = request.match_info["provider_id"]
        try:
            res = await asyncio.to_thread(net_helper.uninstall_plugin, self.root, pid)
            self._read_cache.pop("network_overview", None)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_services(self, _request: web.Request) -> web.Response:
        return web.json_response({"services": await asyncio.to_thread(ops.list_services, self.root)})

    async def handle_gateway(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(pools.build_gateway_payload, self.root))

    async def handle_gateway_quotas_refresh(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        pool = str(body.get("pool") or "all")
        acct = str(body.get("account") or "")
        return web.json_response(await asyncio.to_thread(pools.refresh_gateway_quotas, self.root, pool, account=acct))

    async def handle_gateway_routes_update(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        try:
            res = await asyncio.to_thread(pools.update_gateway_routes, self.root, body or {})
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_gateway_clients_discover(self, request: web.Request) -> web.Response:
        body: dict[str, Any] = {}
        if request.method == "POST" and request.can_read_body:
            raw = await request.json()
            if isinstance(raw, dict):
                body = raw
        q = request.query
        inc_tb_raw = body.get("include_thinkbook", q.get("include_thinkbook", True))
        inc_dis_raw = body.get("include_disabled", q.get("include_disabled", False))
        inc_tb = inc_tb_raw if isinstance(inc_tb_raw, bool) else str(inc_tb_raw).strip().lower() not in ("0", "false", "no")
        inc_dis = inc_dis_raw if isinstance(inc_dis_raw, bool) else str(inc_dis_raw).strip().lower() in ("1", "true", "yes")
        res = await asyncio.to_thread(
            pools.discover_gateway_clients,
            self.root,
            include_thinkbook=inc_tb,
            include_disabled=inc_dis,
        )
        return web.json_response(res)

    async def handle_gateway_clients_sync(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        inc_tb = bool(body.get("include_thinkbook", True))
        inc_dis = bool(body.get("include_disabled", False))
        targets = body.get("targets") if isinstance(body.get("targets"), list) else None
        res = await asyncio.to_thread(
            pools.sync_gateway_clients,
            self.root,
            include_thinkbook=inc_tb,
            targets=targets,
            include_disabled=inc_dis,
        )
        return web.json_response(res)

    async def handle_service_action(self, request: web.Request) -> web.Response:
        unit = request.match_info["unit"]
        body = await request.json()
        action = str(body.get("action") or "").strip()
        return web.json_response(await ops.control_service(unit, action))

    async def handle_service_logs(self, request: web.Request) -> web.Response:
        unit = request.match_info["unit"]
        lines = int(request.query.get("lines") or 120)
        q = request.query.get("q") or ""
        return web.json_response(await ops.read_logs(self.root, f"unit:{unit}", lines=lines, query=q))

    async def handle_bot_probe(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        ts = str((body or {}).get("thread_ts") or "")
        return web.json_response(await ops.run_bot_health_probe(self.root, thread_ts=ts))

    async def handle_pools(self, request: web.Request) -> web.Response:
        full = str((request.query.get("full") if request is not None else "") or "") in ("1", "true")
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        cache_key = "pools:full" if full else "pools:summary"
        payload = await self._cached_fetch(
            cache_key,
            10.0,
            lambda: self._run_read(pools.list_all_pools, self.root, not full),
            force=force,
            stale_ttl=120.0,
        )
        return web.json_response({"pools": payload, "summary_only": not full})

    async def handle_platform_plugins_list(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        ov = await self._cached_fetch("overview", 12.0, self._compute_overview_payload, force=False, stale_ttl=120.0)
        pools_summary = ov.get("pools") if isinstance(ov, dict) else []
        cache_key = "platform_plugins"
        if force:
            self.invalidate_read_cache(cache_key)
        items = await self._run_read(platform_plug.list_platform_plugins_with_runtime, self.root, pools_summary)
        return web.json_response({
            "ok": True,
            "installed_count": sum(1 for x in items if x.get("installed")),
            "total_count": len(items),
            "categories": platform_plug.CATEGORY_META,
            "plugins": items,
        })

    async def handle_platform_plugin_install(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(platform_plug.set_platform_plugin_installed, self.root, pid, True, reload_gateways=True)
            self._invalidate_pool_caches()
            self.invalidate_read_cache("pools:")
            self.invalidate_read_cache("free_plugins")
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_platform_plugin_uninstall(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(platform_plug.set_platform_plugin_installed, self.root, pid, False, reload_gateways=True)
            self._invalidate_pool_caches()
            self.invalidate_read_cache("pools:")
            self.invalidate_read_cache("free_plugins")
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_internal_cache_stale(self, request: web.Request) -> web.Response:
        remote = str(request.remote or "").strip()
        if remote not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        prefixes = body.get("prefixes") if isinstance(body, dict) and isinstance(body.get("prefixes"), list) else []
        marked = []
        for pref in prefixes:
            ps = str(pref or "").strip()
            if ps:
                self.mark_cache_stale(ps)
                marked.append(ps)
        return web.json_response({"ok": True, "marked": marked})

    async def handle_remote_plugins_list(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        items = await self._cached_fetch(
            "remote_plugins",
            8.0,
            lambda: self._run_read(remote_plug.list_remote_plugins, self.root, include_verification=True),
            force=force,
            stale_ttl=120.0,
        )
        return web.json_response({
            "ok": True,
            "installed_count": sum(1 for x in items if x.get("installed")),
            "total_count": len(items),
            "plugins": items,
        })

    async def handle_remote_plugin_install(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(remote_plug.set_remote_plugin_installed, self.root, pid, True)
            self.invalidate_read_cache("remote_plugins")
            self.mark_cache_stale("overview")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_remote_plugin_uninstall(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(remote_plug.set_remote_plugin_installed, self.root, pid, False)
            self.invalidate_read_cache("remote_plugins")
            self.mark_cache_stale("overview")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_platform_plugins_trust_info(self, _request: web.Request) -> web.Response:
        info = await asyncio.to_thread(plugin_sec.get_trust_info, self.root)
        hb_path = self.root / "runtime" / "state" / "worker_heartbeat.json"
        hb = pools.load_json(hb_path, None) if hb_path.is_file() else None
        inline = os.environ.get("AGUI_DISABLE_INLINE_SCHEDULERS", "0") != "1"
        hb_age = None
        if isinstance(hb, dict) and hb.get("updated_at"):
            hb_age = max(0, int(time.time() - float(hb["updated_at"])))
        return web.json_response({
            "ok": True,
            **info,
            "worker": {
                "inline_schedulers": inline,
                "isolated": not inline,
                "heartbeat": hb,
                "heartbeat_age_sec": hb_age,
                "alive": bool(hb_age is not None and hb_age < 120),
            },
        })

    async def _read_package_zip_bytes(self, request: web.Request) -> tuple[str, bytes]:
        ctype = (request.content_type or "").lower()
        if "json" in ctype:
            import base64 as _b64
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("invalid json body")
            fname = str(body.get("filename") or "plugin.agplugin")
            raw_b64 = str(body.get("content_base64") or "").strip()
            if "," in raw_b64 and raw_b64.startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            if not raw_b64:
                raise ValueError("content_base64 is required")
            return fname, _b64.b64decode(raw_b64)
        raw = await request.read()
        return str(request.headers.get("X-Plugin-Filename") or "plugin.agplugin"), raw

    async def handle_platform_plugin_verify_package(self, request: web.Request) -> web.Response:
        try:
            fname, zip_bytes = await self._read_package_zip_bytes(request)
            report = await asyncio.to_thread(plugin_sec.verify_agplugin_bytes, self.root, zip_bytes)
            return web.json_response({"filename": fname, **report})
        except Exception as exc:
            return web.json_response({"ok": False, "verified": False, "sandbox_safe": False, "error": str(exc)}, status=400)

    async def handle_platform_plugin_install_package(self, request: web.Request) -> web.Response:
        try:
            fname, zip_bytes = await self._read_package_zip_bytes(request)
            res = await asyncio.to_thread(plugin_sec.install_verified_agplugin_bytes, self.root, zip_bytes)
            await asyncio.to_thread(platform_plug.register_third_party_installed, self.root, res["plugin_id"], True)
            self.invalidate_read_cache("platform_plugins")
            self._invalidate_pool_caches()
            return web.json_response({"filename": fname, **res})
        except PermissionError as exc:
            return web.json_response({"ok": False, "verified": False, "error": str(exc)}, status=403)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    # --- Phase 3: Third-Party Plugin Marketplace, Review/Signing, License JWT & Split Ledger ---
    async def handle_mkt_catalog(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(plugin_mkt.get_marketplace_catalog, self.root))

    async def handle_mkt_submissions_list(self, _request: web.Request) -> web.Response:
        items = await asyncio.to_thread(plugin_mkt.list_submissions, self.root)
        return web.json_response({"ok": True, "submissions": items})

    async def handle_mkt_submission_create(self, request: web.Request) -> web.Response:
        try:
            import base64 as _b64
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("invalid json body")
            raw_b64 = str(body.get("content_base64") or "").strip()
            if "," in raw_b64 and raw_b64.startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            if not raw_b64:
                raise ValueError("content_base64 is required")
            zip_bytes = _b64.b64decode(raw_b64)
            res = await asyncio.to_thread(
                plugin_mkt.submit_plugin_package,
                self.root,
                zip_bytes,
                author=str(body.get("author") or ""),
                pricing_model=str(body.get("pricing_model") or "free"),
                price_cents=int(body.get("price_cents") or 0),
                platform_fee_bps=int(body.get("platform_fee_bps") or plugin_mkt.DEFAULT_PLATFORM_FEE_BPS),
            )
            return web.json_response(res)
        except PermissionError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=403)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_submission_demo(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        kind = str((body or {}).get("kind") or "paid_safe")
        try:
            res = await asyncio.to_thread(plugin_mkt.create_demo_submission, self.root, kind=kind)
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_submission_review(self, request: web.Request) -> web.Response:
        sub_id = str(request.match_info.get("submission_id") or "").strip()
        body = (await request.json()) if request.can_read_body else {}
        decision = str((body or {}).get("decision") or "").strip().lower()
        review_note = str((body or {}).get("review_note") or "").strip()
        try:
            res = await asyncio.to_thread(
                plugin_mkt.review_submission,
                self.root,
                sub_id,
                decision=decision,
                review_note=review_note,
            )
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except PermissionError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=403)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_order_create(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        pid = str((body or {}).get("plugin_id") or "").strip().lower()
        channel = str((body or {}).get("payment_channel") or "sandbox").strip().lower()
        buyer_id = str((body or {}).get("buyer_id") or "local-admin").strip()
        try:
            res = await asyncio.to_thread(
                plugin_mkt.create_order,
                self.root,
                pid,
                buyer_id=buyer_id,
                payment_channel=channel,
            )
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_order_confirm(self, request: web.Request) -> web.Response:
        order_id = str(request.match_info.get("order_id") or "").strip()
        body = (await request.json()) if request.can_read_body else {}
        tx_id = str((body or {}).get("external_tx_id") or "").strip()
        try:
            res = await asyncio.to_thread(
                plugin_mkt.confirm_order_payment,
                self.root,
                order_id,
                external_tx_id=tx_id,
            )
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_plugin_install(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(plugin_mkt.install_from_marketplace, self.root, pid)
            await asyncio.to_thread(platform_plug.register_third_party_installed, self.root, pid, True)
            self.invalidate_read_cache("platform_plugins")
            self._invalidate_pool_caches()
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except PermissionError as exc:
            msg = str(exc)
            code = 402 if "PAYMENT_REQUIRED" in msg else 403
            return web.json_response({"ok": False, "error": msg}, status=code)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_plugin_download(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            fname, data = await asyncio.to_thread(plugin_mkt.get_signed_package_bytes, self.root, pid)
            return web.Response(
                body=data,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": f'attachment; filename="{fname}"',
                },
            )
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except PermissionError as exc:
            msg = str(exc)
            code = 402 if "PAYMENT_REQUIRED" in msg else 403
            return web.json_response({"ok": False, "error": msg}, status=code)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_mkt_ledger(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(plugin_mkt.get_revenue_ledger, self.root))

    async def handle_mkt_licenses(self, _request: web.Request) -> web.Response:
        items = await asyncio.to_thread(plugin_mkt.list_local_licenses, self.root)
        return web.json_response({
            "ok": True,
            "device_fp": plugin_mkt.get_instance_fingerprint(self.root),
            "licenses": items,
        })

    async def handle_free_plugins_list(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")

        async def _compute_fp() -> dict[str, Any]:
            items = await self._run_read(fpp.list_plugins_with_runtime, self.root)
            sealed_gmails: list[dict[str, Any]] = []
            cached_em = self._read_cache.get("emails:all")
            ed_res = cached_em[1] if cached_em else None
            if not isinstance(ed_res, dict):
                # Trigger warm in background without stalling UI for 8-10s
                self._schedule_refresh("emails:all", lambda: self._run_read(email_dir.list_email_directory, self.root, scope="all"))
            else:
                for row in (ed_res.get("emails") or []):
                    if not isinstance(row, dict) or row.get("provider") != "gmail":
                        continue
                    ce = str(row.get("canonical_email") or "").strip().lower()
                    gs = row.get("gmail_session") if isinstance(row.get("gmail_session"), dict) else {}
                    if ce:
                        sealed_gmails.append({
                            "email": ce,
                            "display_email": str(row.get("display_email") or ce),
                            "sealed": str(gs.get("seal_level") or "") == "sealed",
                            "proxy_port": int(gs.get("pinned_proxy_port") or 0),
                        })
            return {
                "ok": True,
                "installed_count": sum(1 for x in items if x.get("installed")),
                "total_count": len(items),
                "sealed_gmails_count": sum(1 for x in sealed_gmails if x.get("sealed")),
                "gmails": sealed_gmails,
                "gmails_warming": ed_res is None,
                "plugins": items,
            }

        payload = await self._cached_fetch("free_plugins", 8.0, _compute_fp, force=force, stale_ttl=90.0)
        return web.json_response(payload)

    async def handle_free_plugin_install(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(fpp.set_plugin_installed, self.root, pid, True, reload_gateways=True)
            await asyncio.to_thread(platform_plug.set_platform_plugin_installed, self.root, pid, True, reload_gateways=False)
            self._invalidate_pool_caches()
            self.invalidate_read_cache("pools:")
            self.invalidate_read_cache("free_plugins")
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_free_plugin_uninstall(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        try:
            res = await asyncio.to_thread(fpp.set_plugin_installed, self.root, pid, False, reload_gateways=False)
            await asyncio.to_thread(platform_plug.set_platform_plugin_installed, self.root, pid, False, reload_gateways=True)
            self._invalidate_pool_caches()
            self.invalidate_read_cache("pools:")
            self.invalidate_read_cache("free_plugins")
            self.invalidate_read_cache("platform_plugins")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_free_plugin_open_web(self, request: web.Request) -> web.Response:
        pid = str(request.match_info.get("plugin_id") or "").strip().lower()
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            raw_only = bool(body.get("raw_only"))
            req_acct = str(body.get("account") or "").strip()
            req_email = str(body.get("email") or "").strip()
            resolved_acct = req_acct
            if not resolved_acct and req_email and "@" in req_email:
                try:
                    resolved_acct, _ = pools._find_existing_pool_slot(self.root, pid, pools._canonical_email(req_email)[0])
                except Exception:
                    resolved_acct = ""
            if not raw_only and resolved_acct and resolved_acct != "_preview" and pid in login_flow.PLATFORM_ADAPTERS:
                reused = await asyncio.to_thread(pools.find_verified_open_desktop_session, self.root, pid, resolved_acct)
                if reused is not None:
                    fid = str((reused.get("session") or {}).get("login_flow_id") or "")
                    if fid:
                        try:
                            reused["flow"] = (login_flow.get_login_flow(fid) or {}).get("flow")
                        except Exception:
                            pass
                    return web.json_response(reused)
                meta = pools.fpp.PLUGIN_CATALOG.get(pid) or {}
                urls = meta.get("urls") or {}
                url_kind = str(body.get("url_kind") or "home_url").strip()
                tgt_url = str(body.get("url") or urls.get(url_kind) or urls.get("home_url") or "").strip()
                flow_payload = {
                    "target": str(body.get("target") or "recovery"),
                    "pool": pid,
                    "account": resolved_acct,
                    "platform": pid,
                    "email": req_email,
                    "keep_open": True,
                }
                if tgt_url and url_kind != "home_url":
                    flow_payload["url"] = tgt_url
                res = await asyncio.to_thread(
                    login_flow.start_login_flow,
                    self.root,
                    flow_payload,
                    pools_mod=pools,
                    on_state_change=self._invalidate_pool_caches,
                )
            else:
                res = await asyncio.to_thread(pools.open_free_plugin_web_on_desktop, self.root, pid, body)
            self._invalidate_pool_caches()
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_pools_active_targets(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(pools.get_server_active_targets, self.root))

    async def _antigravity_automation_scheduler_loop(self) -> None:
        await asyncio.sleep(15.0)
        while True:
            try:
                cfg = await asyncio.to_thread(agy_plus.load_automation_config, self.root)
                now = int(time.time())
                # 1. Periodic incremental quota patrol (defer while interactive refresh jobs are running)
                has_manual_job = any(j.get("status") == "running" for j in self._agy_quota_jobs.values())
                auto_st = await asyncio.to_thread(agy_plus.load_auto_switch_status, self.root)
                in_none_avail = str((auto_st or {}).get("daemon_state") or "") == "none_available"
                if in_none_avail and not has_manual_job and bool((cfg.get("auto_switch_policy") or {}).get("enabled", False)):
                    reset_info = await asyncio.to_thread(agy_plus.compute_next_pool_reset_info, self.root)
                    due_accts = list(reset_info.get("due_now_accounts") or [])
                    last_rec_ref = int(getattr(self, "_last_agy_recovery_refresh_at", 0) or 0)
                    if (due_accts and (now - last_rec_ref) >= 20) or ((now - last_rec_ref) >= 90):
                        self._last_agy_recovery_refresh_at = now
                        rec_targets = due_accts if due_accts else await asyncio.to_thread(
                            agy_plus.select_smart_refresh_accounts,
                            self.root,
                            skip_fresh_unreset_zero=True,
                        )
                        if rec_targets:
                            await asyncio.to_thread(
                                pools.refresh_antigravity_quotas,
                                self.root,
                                accounts=rec_targets,
                                concurrency=6,
                                background=True,
                            )
                            self.invalidate_read_cache("pool:antigravity")
                            self.invalidate_read_cache("overview")
                elif cfg.get("auto_refresh_enabled") and not has_manual_job:
                    interval_sec = max(300, int(cfg.get("auto_refresh_minutes") or 30) * 60)
                    last_ref = int(cfg.get("last_auto_refresh_at") or 0)
                    if now - last_ref >= interval_sec:
                        await asyncio.to_thread(
                            agy_plus.save_automation_config,
                            self.root,
                            {"last_auto_refresh_at": now},
                        )
                        scope = str(cfg.get("auto_refresh_scope") or "ok_and_cooldown")
                        await asyncio.to_thread(
                            pools.refresh_antigravity_quotas,
                            self.root,
                            scope=scope,
                            concurrency=6,
                            background=True,
                        )
                        self.invalidate_read_cache("pool:antigravity")
                        self.invalidate_read_cache("overview")

                # 2. Scheduled daily 5h wakeup pre-warm
                wpol = cfg.get("wakeup_policy") if isinstance(cfg.get("wakeup_policy"), dict) else {}
                if wpol.get("enabled"):
                    now_dt = datetime.now()
                    hhmm = now_dt.strftime("%H:%M")
                    slot_key = now_dt.strftime("%Y-%m-%d %H:%M")
                    times = {str(t).strip() for t in (wpol.get("times") or []) if str(t).strip()}
                    if hhmm in times and str(wpol.get("last_slot_fired") or "") != slot_key:
                        await asyncio.to_thread(
                            agy_plus.save_automation_config,
                            self.root,
                            {"wakeup_policy": {"last_slot_fired": slot_key}},
                        )
                        await asyncio.to_thread(
                            agy_plus.run_wakeup,
                            self.root,
                            trigger=f"cron:{hhmm}",
                            ensure_fresh_fn=pools._ensure_antigravity_ecs_fresh_token,
                            refresh_quota_fn=pools.refresh_antigravity_quotas,
                        )
                        self.invalidate_read_cache("pool:antigravity")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[agui] antigravity automation scheduler error: {exc}", flush=True)
            await asyncio.sleep(45.0)

    async def handle_pool_account_switch(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target = str(body.get("target") or "server").strip()
        surface = str(body.get("surface") or "both").strip()
        restart = bool(body.get("restart", False))
        prefer_reload = bool(body.get("prefer_reload", True))
        reload_mode = str(body.get("reload_mode") or "").strip()
        trigger = str(body.get("trigger") or "manual").strip()
        desktop_exclusive = bool(body.get("desktop_exclusive", False))
        model = str(body.get("model") or "").strip()
        desktop_host = str(body.get("desktop_host") or "").strip()
        open_tab = bool(body.get("open_tab", True))
        clear_existing = bool(body.get("clear_existing", True))
        auto_resume_raw = body.get("auto_resume_interrupted")
        auto_resume_interrupted = None if auto_resume_raw is None else bool(auto_resume_raw)
        res = await asyncio.to_thread(
            pools.switch_pool_account,
            self.root,
            pool,
            acct,
            target=target,
            surface=surface,
            restart=restart,
            prefer_reload=prefer_reload,
            reload_mode=reload_mode,
            trigger=trigger,
            desktop_exclusive=desktop_exclusive,
            model=model,
            desktop_host=desktop_host,
            open_tab=open_tab,
            clear_existing=clear_existing,
            auto_resume_interrupted=auto_resume_interrupted,
        )
        if res.get("needs_oauth_login"):
            return web.json_response(res)
        if target == "thinkbook_dsh":
            dsh_res = await asyncio.to_thread(host_bridge.dsh_thinkbook_apply_switch, res["bundle"])
            return web.json_response({
                "ok": bool(dsh_res.get("ok", True)),
                "target": "thinkbook_dsh",
                "pool": pool,
                "account": acct,
                "desktop_exclusive": bool(res.get("desktop_exclusive")),
                "result": dsh_res,
            })
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_antigravity_quotas_refresh(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        acct = str(body.get("account") or "").strip()
        raw_accts = body.get("accounts")
        accounts_list = [str(x).strip() for x in raw_accts if str(x).strip()] if isinstance(raw_accts, list) else []
        force_all = bool(body.get("force_all", False))
        scope = str(body.get("scope") or "").strip()
        try:
            concurrency = max(1, min(20, int(body.get("concurrency") or 12)))
        except (TypeError, ValueError):
            concurrency = 12
        async_mode = bool(body.get("async", False))
        force_new = bool(body.get("force_new", False))

        if async_mode and not acct:
            dedup_key = f"all:{force_all}:{scope}" if not accounts_list else f"sel:{force_all}:{','.join(sorted(accounts_list))}"
            now_check = time.time()
            for existing_id, existing_job in list(self._agy_quota_jobs.items()):
                if existing_job.get("status") == "running" and existing_job.get("_dedup_key") == dedup_key:
                    age = now_check - float(existing_job.get("started_at") or now_check)
                    prog_age = now_check - float(existing_job.get("_last_progress_at") or existing_job.get("started_at") or now_check)
                    tot_est = max(1, int(existing_job.get("total") or len(accounts_list) or 1))
                    max_job_sec = max(60.0, min(260.0, tot_est * 24.0))
                    is_stalled = (
                        force_new
                        or age > max_job_sec
                        or (tot_est <= 3 and int(existing_job.get("completed") or 0) == 0 and prog_age > 48.0)
                        or prog_age > 85.0
                    )
                    if is_stalled:
                        existing_job["status"] = "error"
                        existing_job["error"] = "已被新刷新任务接管" if force_new else f"刷新任务长时间无进展 ({int(age)}s)"
                        existing_job["finished_at"] = now_check
                        old_task = self._agy_quota_tasks.get(existing_id)
                        if old_task and not old_task.done():
                            old_task.cancel()
                        continue
                    snap = {k: v for k, v in existing_job.items() if not k.startswith("_")}
                    snap["elapsed_sec"] = round(max(0.0, age), 2)
                    return web.json_response({"ok": True, "async": True, "reused": True, **snap})

            job_id = "agyq_" + secrets.token_hex(6)
            now_ts = time.time()
            runner_timeout = max(55.0, min(260.0, (len(accounts_list) if accounts_list else 45) * 24.0))
            job_rec: dict[str, Any] = {
                "job_id": job_id,
                "status": "running",
                "started_at": now_ts,
                "total": len(accounts_list) if accounts_list else 0,
                "completed": 0,
                "updated": 0,
                "ok_count": 0,
                "failed": 0,
                "skipped": 0,
                "concurrency": concurrency,
                "last_account": "",
                "result": None,
                "error": "",
                "_dedup_key": dedup_key,
                "_last_progress_at": now_ts,
                "_max_runtime_sec": runner_timeout,
            }
            # Prune old completed jobs beyond 20
            finished_ids = [jid for jid, j in self._agy_quota_jobs.items() if j.get("status") != "running"]
            if len(finished_ids) > 20:
                finished_ids.sort(key=lambda jid: float(self._agy_quota_jobs[jid].get("started_at") or 0))
                for old_id in finished_ids[:-20]:
                    self._agy_quota_jobs.pop(old_id, None)
                    self._agy_quota_tasks.pop(old_id, None)
            self._agy_quota_jobs[job_id] = job_rec

            def _on_progress(prog: dict[str, Any]) -> None:
                job_rec["_last_progress_at"] = time.time()
                job_rec.update({
                    "total": int(prog.get("total", job_rec["total"])),
                    "completed": int(prog.get("completed", job_rec["completed"])),
                    "updated": int(prog.get("updated", job_rec["updated"])),
                    "ok_count": int(prog.get("ok_count", job_rec["ok_count"])),
                    "failed": int(prog.get("failed", job_rec["failed"])),
                    "skipped": int(prog.get("skipped", job_rec["skipped"])),
                    "concurrency": int(prog.get("concurrency", job_rec["concurrency"])),
                    "last_account": str(prog.get("last_account") or job_rec["last_account"]),
                })

            async def _runner() -> None:
                try:
                    res = await asyncio.wait_for(
                        asyncio.to_thread(
                            pools.refresh_antigravity_quotas,
                            self.root,
                            accounts=accounts_list or None,
                            force_all=force_all,
                            scope=scope,
                            concurrency=concurrency,
                            progress_cb=_on_progress,
                            timeout_sec=max(48.0, runner_timeout - 5.0),
                        ),
                        timeout=runner_timeout,
                    )
                    self.invalidate_read_cache("overview")
                    self.invalidate_read_cache("pool:antigravity")
                    self._schedule_refresh("overview", self._compute_overview_payload)
                    job_rec["result"] = res
                    job_rec["updated"] = int(res.get("updated", job_rec["updated"]))
                    job_rec["ok_count"] = int(res.get("ok_count", job_rec["ok_count"]))
                    job_rec["failed"] = int(res.get("failed", job_rec["failed"]))
                    job_rec["skipped"] = int(res.get("skipped", job_rec["skipped"]))
                    job_rec["completed"] = int(res.get("probed", job_rec["completed"]))
                    job_rec["total"] = max(int(job_rec["total"]), int(res.get("probed", 0)))
                    job_rec["finished_at"] = time.time()
                    if job_rec["status"] == "running":
                        job_rec["status"] = "done"
                except asyncio.CancelledError:
                    if job_rec["status"] == "running":
                        job_rec["error"] = job_rec.get("error") or "刷新任务已取消"
                        job_rec["finished_at"] = time.time()
                        job_rec["status"] = "error"
                except asyncio.TimeoutError:
                    job_rec["error"] = f"刷新任务超时 ({int(runner_timeout)}s)"
                    job_rec["finished_at"] = time.time()
                    job_rec["status"] = "error"
                except Exception as exc:
                    job_rec["error"] = str(exc)
                    job_rec["finished_at"] = time.time()
                    job_rec["status"] = "error"

            self._agy_quota_tasks[job_id] = asyncio.create_task(_runner())
            snap = {k: v for k, v in job_rec.items() if not k.startswith("_")}
            snap["elapsed_sec"] = 0.0
            return web.json_response({"ok": True, "async": True, **snap})

        sync_timeout = 50.0 if acct else max(60.0, min(240.0, (len(accounts_list) if accounts_list else 45) * 20.0))
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(
                    pools.refresh_antigravity_quotas,
                    self.root,
                    account=acct,
                    accounts=accounts_list or None,
                    force_all=force_all,
                    scope=scope,
                    concurrency=concurrency,
                    timeout_sec=max(42.0, sync_timeout - 4.0),
                ),
                timeout=sync_timeout,
            )
        except asyncio.TimeoutError:
            return web.json_response({"ok": False, "error": f"刷新额度超时 ({int(sync_timeout)}s)"}, status=504)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response(res)

    async def handle_pool_antigravity_quotas_refresh_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        job_rec = self._agy_quota_jobs.get(job_id)
        if not job_rec:
            return web.json_response({"ok": False, "error": f"Unknown quota refresh job: {job_id}"}, status=404)
        now_ts = time.time()
        if job_rec.get("status") == "running":
            age = now_ts - float(job_rec.get("started_at") or now_ts)
            max_rt = float(job_rec.get("_max_runtime_sec") or 260.0)
            if age > max_rt + 5.0:
                job_rec["status"] = "error"
                job_rec["error"] = f"刷新任务看门狗超时 ({int(age)}s)"
                job_rec["finished_at"] = now_ts
                t = self._agy_quota_tasks.get(job_id)
                if t and not t.done():
                    t.cancel()
        snap = {k: v for k, v in job_rec.items() if not k.startswith("_")}
        end_ts = float(job_rec.get("finished_at") or now_ts)
        snap["elapsed_sec"] = round(max(0.0, end_ts - float(job_rec.get("started_at") or end_ts)), 2)
        return web.json_response({"ok": True, **snap})

    async def handle_pool_antigravity_quotas_refresh_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        job_rec = self._agy_quota_jobs.get(job_id)
        if not job_rec:
            return web.json_response({"ok": False, "error": f"Unknown quota refresh job: {job_id}"}, status=404)
        if job_rec.get("status") == "running":
            job_rec["status"] = "error"
            job_rec["error"] = "用户已取消刷新"
            job_rec["finished_at"] = time.time()
            t = self._agy_quota_tasks.get(job_id)
            if t and not t.done():
                t.cancel()
        snap = {k: v for k, v in job_rec.items() if not k.startswith("_")}
        end_ts = float(job_rec.get("finished_at") or time.time())
        snap["elapsed_sec"] = round(max(0.0, end_ts - float(job_rec.get("started_at") or end_ts)), 2)
        return web.json_response({"ok": True, **snap})

    async def handle_agy_groups_get(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "groups": await asyncio.to_thread(agy_plus.load_groups, self.root)})

    async def handle_agy_groups_save(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        res = await asyncio.to_thread(agy_plus.save_or_update_group, self.root, body or {})
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response(res)

    async def handle_agy_recycle_bin_list(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "items": await asyncio.to_thread(agy_plus.list_recycle_bin, self.root)})

    async def handle_agy_recycle_bin_restore(self, request: web.Request) -> web.Response:
        rid = request.match_info["recycle_id"]
        res = await asyncio.to_thread(agy_plus.restore_recycled_account, self.root, rid)
        self.invalidate_read_cache("pool:antigravity")
        self.invalidate_read_cache("overview")
        return web.json_response(res)

    async def handle_agy_recycle_bin_purge(self, request: web.Request) -> web.Response:
        rid = request.match_info["recycle_id"]
        res = await asyncio.to_thread(agy_plus.purge_recycled_account, self.root, rid)
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response(res)

    async def handle_agy_automation_get(self, _request: web.Request) -> web.Response:
        cfg = await asyncio.to_thread(agy_plus.load_automation_config, self.root)
        ranked = await asyncio.to_thread(agy_plus.rank_smart_candidates, self.root)
        as_status = await asyncio.to_thread(agy_plus.load_auto_switch_status, self.root)
        return web.json_response({"ok": True, "automation": cfg, "smart_router": ranked, "auto_switch_status": as_status})

    async def handle_agy_automation_save(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        cfg = await asyncio.to_thread(agy_plus.save_automation_config, self.root, body or {})
        ranked = await asyncio.to_thread(agy_plus.rank_smart_candidates, self.root)
        as_status = await asyncio.to_thread(agy_plus.load_auto_switch_status, self.root)
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response({"ok": True, "automation": cfg, "smart_router": ranked, "auto_switch_status": as_status})

    async def handle_agy_auto_switch_status(self, _request: web.Request) -> web.Response:
        cfg = await asyncio.to_thread(agy_plus.load_automation_config, self.root)
        status = await asyncio.to_thread(agy_plus.load_auto_switch_status, self.root)
        return web.json_response({"ok": True, "auto_switch_policy": cfg.get("auto_switch_policy"), "status": status})

    async def handle_agy_auto_switch_report(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        patch = {k: v for k, v in body.items() if k in (
            "daemon_state", "active_email", "active_account", "last_check_at",
            "last_action", "last_reason", "last_switch_at", "last_switch_to",
            "last_error", "running_count", "ls_pid", "append_event", "live_quotas",
        )}
        if patch.get("active_email") and not patch.get("active_account"):
            patch["active_account"] = await asyncio.to_thread(
                agy_plus.resolve_account_by_identity,
                self.root,
                email=str(patch["active_email"]),
            )
        st = await asyncio.to_thread(agy_plus.record_auto_switch_status, self.root, patch)
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response({"ok": True, "status": st})

    async def handle_agy_auto_switch_check(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        active_email = str(body.get("active_email") or "").strip()
        active_account = str(body.get("active_account") or "").strip()
        force_switch = bool(body.get("force_switch", False))
        dry_run = bool(body.get("dry_run", False))
        reason = str(body.get("reason") or ("quota_error" if force_switch else "periodic")).strip()
        target = str(body.get("target") or "client").strip()
        surface = str(body.get("surface") or "both").strip()
        reload_mode = str(body.get("reload_mode") or "hot").strip()
        skip_active_refresh = bool(body.get("skip_active_refresh", False))
        skip_full_refresh = bool(body.get("skip_full_refresh", False))
        excl_raw = body.get("exclude_accounts") if isinstance(body.get("exclude_accounts"), list) else []
        excl = [str(x).strip() for x in excl_raw if str(x).strip()]
        override_policy = body.get("override_policy") if isinstance(body.get("override_policy"), dict) else None
        family = str(body.get("family") or "").strip()
        live_quotas = body.get("live_quotas") if isinstance(body.get("live_quotas"), dict) else {}

        def _apply_live_quota_guard(ev: dict[str, Any], refresh_res: dict[str, Any] | None) -> None:
            refresh_failed = bool(refresh_res is not None and not int(refresh_res.get("ok_count") or 0))
            same_em = (
                not live_quotas.get("email")
                or not active_email
                or agy_plus._canonical_email(str(live_quotas.get("email") or "")) == agy_plus._canonical_email(active_email)
            )
            if (
                not force_switch
                and ev.get("ok")
                and same_em
                and live_quotas.get("reachable")
                and (live_quotas.get("exhausted") or (refresh_failed and live_quotas.get("below_threshold")))
            ):
                ev["ok"] = False
                ev["reason"] = f"live_ide_{live_quotas.get('detail') or 'below_threshold'}"

        async with self._agy_auto_switch_lock:
            cfg = await asyncio.to_thread(agy_plus.load_automation_config, self.root)
            cur_acct = await asyncio.to_thread(
                agy_plus.resolve_account_by_identity,
                self.root,
                account=active_account,
                email=active_email,
            )

            # 1. Refresh only current active account first (unless forced or unknown)
            active_refresh_res = None
            eval_res: dict[str, Any] = {"ok": False, "reason": "account_not_found_in_pool"}
            if cur_acct:
                if not force_switch and not skip_active_refresh:
                    active_refresh_res = await asyncio.to_thread(
                        pools.refresh_antigravity_quotas,
                        self.root,
                        account=cur_acct,
                    )
                    self.invalidate_read_cache("pool:antigravity")
                    self.invalidate_read_cache("overview")
                eval_res = await asyncio.to_thread(
                    agy_plus.evaluate_account_against_policy,
                    self.root,
                    account=cur_acct,
                    email=active_email,
                    family=family,
                    override_policy=override_policy,
                    ignore_allowed_groups=True,
                    active_keep_only=True,
                )
                _apply_live_quota_guard(eval_res, active_refresh_res)
                if not force_switch and eval_res.get("ok"):
                    if not dry_run:
                        await asyncio.to_thread(
                            agy_plus.record_auto_switch_status,
                            self.root,
                            {
                                "daemon_state": "monitoring",
                                "running_count": 0,
                                "last_check_at": int(time.time()),
                                "active_account": cur_acct,
                                "active_email": eval_res.get("email") or active_email,
                                "last_action": "keep",
                                "last_reason": "above_threshold",
                                **({"live_quotas": live_quotas} if live_quotas else {}),
                            },
                        )
                    return web.json_response({
                        "ok": True,
                        "action": "keep",
                        "reason": "above_threshold",
                        "current_account": cur_acct,
                        "evaluation": eval_res,
                        "refreshed_active": bool(active_refresh_res),
                        "refreshed_all": False,
                        "automation": cfg,
                    })

            # 2. Active account is below threshold, non-Pro-4line, invalid, unknown, or forced by 429:
            #    Refresh candidate-eligible enabled accounts (excluding blocked/dead/out-of-group/ineligible tiers)
            #    for fast switch turnaround (~10-20s instead of stalling >90s on dead accounts).
            all_refresh_res = None
            if not skip_full_refresh and bool((cfg.get("auto_switch_policy") or {}).get("refresh_all_on_switch", True)):
                cand_targets = await asyncio.to_thread(
                    agy_plus.select_smart_refresh_accounts,
                    self.root,
                    exclude_accounts=excl,
                    override_policy=override_policy,
                    skip_fresh_unreset_zero=str(reason or "").startswith("pool_recovery:"),
                )
                if cand_targets:
                    all_refresh_res = await asyncio.to_thread(
                        pools.refresh_antigravity_quotas,
                        self.root,
                        accounts=cand_targets,
                        concurrency=10,
                    )
                self.invalidate_read_cache("pool:antigravity")
                self.invalidate_read_cache("overview")

            if cur_acct:
                eval_res = await asyncio.to_thread(
                    agy_plus.evaluate_account_against_policy,
                    self.root,
                    account=cur_acct,
                    email=active_email,
                    family=family,
                    override_policy=override_policy,
                    ignore_allowed_groups=True,
                    active_keep_only=True,
                )
                _eff_ref = active_refresh_res if (all_refresh_res is None or not int(all_refresh_res.get("ok_count") or 0)) else all_refresh_res
                _apply_live_quota_guard(eval_res, _eff_ref)
                if not force_switch and eval_res.get("ok"):
                    if not dry_run:
                        await asyncio.to_thread(
                            agy_plus.record_auto_switch_status,
                            self.root,
                            {
                                "daemon_state": "monitoring",
                                "running_count": 0,
                                "last_check_at": int(time.time()),
                                "active_account": cur_acct,
                                "active_email": eval_res.get("email") or active_email,
                                "last_action": "keep",
                                "last_reason": "recovered_after_refresh",
                            },
                        )
                    return web.json_response({
                        "ok": True,
                        "action": "keep",
                        "reason": "recovered_after_refresh",
                        "current_account": cur_acct,
                        "evaluation": eval_res,
                        "refreshed_active": bool(active_refresh_res),
                        "refreshed_all": bool(all_refresh_res),
                        "automation": cfg,
                    })

            excl_list = list(excl)
            if cur_acct and (force_switch or not eval_res.get("ok")) and cur_acct not in excl_list:
                excl_list.append(cur_acct)

            ranked = await asyncio.to_thread(
                agy_plus.rank_smart_candidates,
                self.root,
                family=family,
                exclude_accounts=excl_list,
                override_policy=override_policy,
                reject_stale=(not skip_full_refresh),
            )
            best = ranked.get("recommended")
            if not best and not skip_full_refresh:
                reset_pre = await asyncio.to_thread(
                    agy_plus.compute_next_pool_reset_info,
                    self.root,
                    exclude_accounts=excl_list,
                    override_policy=override_policy,
                )
                cand_probed_set = set(cand_targets or [])
                stale_retry = [
                    str(s.get("account") or "")
                    for s in (ranked.get("skipped") or [])
                    if isinstance(s, dict)
                    and str(s.get("reason") or "").startswith("stale_quota:")
                    and (not cand_probed_set or str(s.get("account") or "") in cand_probed_set)
                ]
                for due_nm in (reset_pre.get("due_now_accounts") or []):
                    if due_nm and due_nm not in stale_retry and due_nm not in excl_list:
                        stale_retry.append(due_nm)
                if stale_retry:
                    await asyncio.to_thread(
                        pools.refresh_antigravity_quotas,
                        self.root,
                        accounts=stale_retry[:8],
                        concurrency=4,
                    )
                    self.invalidate_read_cache("pool:antigravity")
                    self.invalidate_read_cache("overview")
                    ranked = await asyncio.to_thread(
                        agy_plus.rank_smart_candidates,
                        self.root,
                        family=family,
                        exclude_accounts=excl_list,
                        override_policy=override_policy,
                        reject_stale=True,
                    )
                    best = ranked.get("recommended")

            if not best:
                none_reason = str(eval_res.get("reason") or reason)
                next_reset = await asyncio.to_thread(
                    agy_plus.compute_next_pool_reset_info,
                    self.root,
                    exclude_accounts=excl_list,
                    override_policy=override_policy,
                )
                await asyncio.to_thread(
                    agy_plus.record_auto_switch_status,
                    self.root,
                    {
                        "daemon_state": "none_available",
                        "last_check_at": int(time.time()),
                        "active_account": cur_acct,
                        "active_email": active_email,
                        "last_action": "none_available",
                        "last_reason": none_reason,
                        "next_reset_at": int(next_reset.get("next_reset_at") or 0),
                        "next_reset_account": str(next_reset.get("next_reset_account") or ""),
                        **({"live_quotas": live_quotas} if live_quotas else {}),
                        "append_event": {
                            "action": "none_available",
                            "from_account": cur_acct,
                            "reason": none_reason,
                        },
                    },
                )
                return web.json_response({
                    "ok": False,
                    "action": "none_available",
                    "reason": str(eval_res.get("reason") or reason),
                    "current_account": cur_acct,
                    "evaluation": eval_res,
                    "refreshed_active": bool(active_refresh_res),
                    "refreshed_all": bool(all_refresh_res),
                    "next_reset": next_reset,
                    "next_reset_at": int(next_reset.get("next_reset_at") or 0),
                    "smart_router": ranked,
                    "automation": cfg,
                })

            if dry_run:
                return web.json_response({
                    "ok": True,
                    "action": "would_switch",
                    "reason": str(eval_res.get("reason") or reason),
                    "from_account": cur_acct,
                    "current_account": cur_acct,
                    "evaluation": eval_res,
                    "recommended": best,
                    "refreshed_active": bool(active_refresh_res),
                    "refreshed_all": bool(all_refresh_res),
                    "smart_router": ranked,
                    "automation": cfg,
                })

            sw: dict[str, Any] = {"ok": False, "error": "no_usable_candidate"}
            chosen = best
            for cand in (ranked.get("candidates") or [best])[:4]:
                chosen = cand
                sw = await asyncio.to_thread(
                    pools.switch_pool_account,
                    self.root,
                    "antigravity",
                    str(cand["account"]),
                    target=target,
                    surface=surface,
                    restart=True,
                    prefer_reload=(reload_mode != "full_restart"),
                    reload_mode=reload_mode,
                    trigger=f"auto_guard:{reason}",
                )
                if sw.get("ok") and not sw.get("needs_oauth_login"):
                    break
            best = chosen
            self.invalidate_read_cache("pool:antigravity")
            self.invalidate_read_cache("overview")
            await asyncio.to_thread(
                agy_plus.record_auto_switch_status,
                self.root,
                {
                    "daemon_state": "monitoring",
                    "running_count": 0,
                    "last_check_at": int(time.time()),
                    "last_switch_at": int(time.time()),
                    "last_switch_to": str(best["account"]),
                    "active_account": str(best["account"]),
                    "active_email": str(best.get("email") or ""),
                    "last_action": "switch",
                    "last_reason": str(eval_res.get("reason") or reason),
                    "append_event": {
                        "action": "switch",
                        "from_account": cur_acct,
                        "to_account": str(best["account"]),
                        "to_email": str(best.get("email") or ""),
                        "score": best.get("score"),
                        "reason": str(eval_res.get("reason") or reason),
                    },
                },
            )
            return web.json_response({
                "ok": bool(sw.get("ok", True)),
                "action": "switch",
                "reason": str(eval_res.get("reason") or reason),
                "from_account": cur_acct,
                "current_account": str(best["account"]),
                "evaluation": eval_res,
                "recommended": best,
                "switch_result": sw,
                "refreshed_active": bool(active_refresh_res),
                "refreshed_all": bool(all_refresh_res),
                "smart_router": ranked,
                "automation": cfg,
            })

    async def handle_agy_smart_pick(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        family = str(body.get("family") or "").strip()
        excl = body.get("exclude_accounts") if isinstance(body.get("exclude_accounts"), list) else []
        override_policy = body.get("override_policy") if isinstance(body.get("override_policy"), dict) else None
        apply_switch = bool(body.get("apply_switch", False))
        skip_refresh = bool(body.get("skip_refresh", False))
        do_refresh = bool((apply_switch and not skip_refresh) or body.get("refresh_before_pick", False))

        cand_targets: list[str] = []
        refresh_res: dict[str, Any] | None = None
        if do_refresh:
            cand_targets = await asyncio.to_thread(
                agy_plus.select_smart_refresh_accounts,
                self.root,
                exclude_accounts=excl,
                override_policy=override_policy,
            )
            if cand_targets:
                refresh_res = await asyncio.to_thread(
                    pools.refresh_antigravity_quotas,
                    self.root,
                    accounts=cand_targets,
                    concurrency=12,
                )
                self.invalidate_read_cache("pool:antigravity")
                self.invalidate_read_cache("overview")

        ranked = await asyncio.to_thread(
            agy_plus.rank_smart_candidates,
            self.root,
            family=family,
            exclude_accounts=excl,
            override_policy=override_policy,
            reject_stale=do_refresh,
            max_quota_age_sec=(600.0 if do_refresh else 0.0),
        )
        best = ranked.get("recommended")
        if do_refresh and not best and cand_targets:
            sp_cand_set = set(cand_targets)
            sp_stale_retry = [
                str(s.get("account") or "")
                for s in (ranked.get("skipped") or [])
                if isinstance(s, dict)
                and str(s.get("reason") or "").startswith("stale_quota:")
                and str(s.get("account") or "") in sp_cand_set
            ]
            if sp_stale_retry:
                await asyncio.to_thread(
                    pools.refresh_antigravity_quotas,
                    self.root,
                    accounts=sp_stale_retry[:8],
                    concurrency=4,
                )
                self.invalidate_read_cache("pool:antigravity")
                self.invalidate_read_cache("overview")
                ranked = await asyncio.to_thread(
                    agy_plus.rank_smart_candidates,
                    self.root,
                    family=family,
                    exclude_accounts=excl,
                    override_policy=override_policy,
                    reject_stale=True,
                    max_quota_age_sec=600.0,
                )
                best = ranked.get("recommended")
        if apply_switch and best:
            target = str(body.get("target") or "client").strip()
            auto_resume_raw = body.get("auto_resume_interrupted")
            auto_resume_interrupted = None if auto_resume_raw is None else bool(auto_resume_raw)
            sw: dict[str, Any] = {"ok": False, "error": "no_usable_candidate"}
            chosen = best
            for cand in (ranked.get("candidates") or [best])[:4]:
                chosen = cand
                sw = await asyncio.to_thread(
                    pools.switch_pool_account,
                    self.root,
                    "antigravity",
                    str(cand["account"]),
                    target=target,
                    surface=str(body.get("surface") or "both"),
                    restart=bool(body.get("restart", True)),
                    prefer_reload=bool(body.get("prefer_reload", True)),
                    reload_mode=str(body.get("reload_mode") or ""),
                    trigger="smart_router",
                    auto_resume_interrupted=auto_resume_interrupted,
                )
                if sw.get("ok") and not sw.get("needs_oauth_login"):
                    break
            self.invalidate_read_cache("pool:antigravity")
            self.invalidate_read_cache("overview")
            return web.json_response({
                **ranked,
                "recommended": chosen,
                "refreshed_candidates": len(cand_targets),
                "refresh_summary": refresh_res,
                "switch_result": sw,
            })
        return web.json_response({
            **ranked,
            "refreshed_candidates": len(cand_targets),
            "refresh_summary": refresh_res,
        })

    async def handle_agy_wakeup_run(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        accts = body.get("accounts") if isinstance(body.get("accounts"), list) else None
        res = await asyncio.to_thread(
            agy_plus.run_wakeup,
            self.root,
            accounts=accts,
            trigger=str(body.get("trigger") or "manual"),
            prompt=str(body.get("prompt") or ""),
            ensure_fresh_fn=pools._ensure_antigravity_ecs_fresh_token,
            refresh_quota_fn=pools.refresh_antigravity_quotas,
        )
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response(res)

    async def handle_agy_wakeup_history(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "items": await asyncio.to_thread(agy_plus.load_wakeup_history, self.root, limit=50)})

    async def handle_agy_switch_history_get(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "items": await asyncio.to_thread(agy_plus.load_switch_history, self.root, limit=60)})

    async def handle_agy_switch_history_clear(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(agy_plus.clear_switch_history, self.root)
        self.invalidate_read_cache("pool:antigravity")
        return web.json_response(res)

    async def handle_agy_export(self, request: web.Request) -> web.Response:
        inc_tok = str(request.query.get("include_tokens") or "").lower() in ("1", "true", "yes")
        only_raw = str(request.query.get("accounts") or "").strip()
        only = [x.strip() for x in only_raw.split(",") if x.strip()] if only_raw else None
        doc = await asyncio.to_thread(agy_plus.export_accounts, self.root, include_tokens=inc_tok, only_accounts=only)
        return web.json_response(doc)

    async def handle_agy_import_batch(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        res = await asyncio.to_thread(
            agy_plus.import_accounts_batch,
            self.root,
            body or {},
            import_single_fn=pools.import_pool_session,
        )
        self.invalidate_read_cache("pool:antigravity")
        self.invalidate_read_cache("overview")
        return web.json_response(res)

    async def handle_pool_detail(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        force = str(request.query.get("force") or "") in ("1", "true")
        payload = await self._cached_fetch(f"pool:{pool}", 8.0, lambda: self._run_read(pools.read_pool_detail, self.root, pool), force=force, stale_ttl=120.0)
        return web.json_response(payload)

    async def handle_pool_alerts_get(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool not in pools.POOL_ORDER:
            return web.json_response({"ok": False, "error": f"unknown pool '{pool}'"}, status=400)
        alerts = await asyncio.to_thread(pools.build_pool_action_alerts, self.root, pool)
        return web.json_response({"ok": True, **alerts})

    async def handle_pool_alerts_dismiss(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool not in pools.POOL_ORDER:
            return web.json_response({"ok": False, "error": f"unknown pool '{pool}'"}, status=400)
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            pools.dismiss_pool_action_alert,
            self.root,
            pool,
            alert_key=str(body.get("alert_key") or ""),
            dismiss_all=bool(body.get("dismiss_all", False)),
        )
        self.invalidate_read_cache(f"pool:{pool}")
        return web.json_response(res)

    async def handle_pool_account_action(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json()
        action = str(body.get("action") or "").strip()
        res = await pools.mutate_pool_account(self.root, pool, acct, action)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        if action in ("ban_provider", "unban_provider", "enable", "disable"):
            self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_pool_settings(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = await request.json()
        res = await pools.update_pool_settings(self.root, pool, body)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_probe(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        res = await pools.run_pool_probe(self.root, pool)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_models_probe(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        acct = str(body.get("account") or "").strip()
        try:
            res = await asyncio.to_thread(pools.probe_pool_models, self.root, pool, account=acct)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        return web.json_response(res)

    async def handle_gateway_models_refresh(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target = str(body.get("pool") or "all").strip()
        res = await asyncio.to_thread(pools.refresh_gateway_models, self.root, target)
        return web.json_response(res)

    async def handle_pool_account_relogin(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        mode = str(body.get("mode") or "auto").strip()
        sub_p = str(body.get("sub_platform") or "").strip()
        res = await pools.start_account_relogin(self.root, pool, acct, mode=mode, sub_platform=sub_p)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)


    async def handle_social_mobile_init_base(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(pools.social_mobile.ensure_golden_base, self.root)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_freeze_all(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(pools.social_mobile.freeze_all_social_slots, self.root)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_discover_local(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(pools.social_mobile.discover_local_social_accounts, self.root)
        return web.json_response({"ok": True, "items": res.get("items", []), "count": res.get("count", 0)})

    async def handle_social_mobile_import_local(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        selections = body.get("selections") if isinstance(body.get("selections"), list) else None
        res = await asyncio.to_thread(pools.social_mobile.import_local_social_accounts, self.root, selections)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_install_app(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            pools.social_mobile.install_social_app,
            self.root,
            acct,
            apk_path=str(body.get("apk_path") or "").strip(),
            package=str(body.get("package") or "").strip(),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_rebind_proxy(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            pools.social_mobile.rebind_social_proxy,
            self.root,
            acct,
            proxy_port=int(body.get("proxy_port") or 0),
            proxy_node=str(body.get("proxy_node") or "").strip(),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_credentials_update(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(pools.social_mobile.update_social_account_credentials, self.root, acct, body)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_import_sealed_gmails(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        emails = body.get("emails") if isinstance(body.get("emails"), list) else ([body["email"]] if body.get("email") else None)
        accounts = body.get("accounts") if isinstance(body.get("accounts"), list) else ([body["account"]] if body.get("account") else None)
        res = await asyncio.to_thread(
            pools.social_mobile.import_sealed_gmails_to_social_pool,
            self.root,
            emails=emails,
            accounts=accounts,
            platform=str(body.get("platform") or "youtube").strip(),
            device_template=str(body.get("device_template") or "").strip(),
            custom_package=str(body.get("custom_package") or "").strip(),
            only_sealed=bool(body.get("only_sealed", True)),
            launch_and_inject=bool(body.get("launch_and_inject", False)),
            skip_existing=bool(body.get("skip_existing", True)),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_social_mobile_inject_gmail(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            pools.social_mobile.inject_social_slot_gmail,
            self.root,
            acct,
            target_url=str(body.get("target_url") or "").strip(),
            clear_others=bool(body.get("clear_others", False)),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_seal_targets_list(self, request: web.Request) -> web.Response:
        force = str(request.query.get("force") or "") in ("1", "true")
        include_offline = str(request.query.get("include_offline", "1")) not in ("0", "false")
        res = await asyncio.to_thread(seal_targets.list_seal_targets, self.root, force=force, include_offline=include_offline)
        return web.json_response(res)

    async def handle_x_seal_sessions_list(self, _request: web.Request) -> web.Response:
        items = await asyncio.to_thread(x_pool.list_x_seal_sessions, self.root)
        return web.json_response({"ok": True, "sessions": items})

    async def handle_x_seal_session_start(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        acct = str(body.get("account") or "").strip()
        target_kind = str(body.get("target_kind") or "host").strip().lower()
        target_id = str(body.get("target_id") or ("leishen" if target_kind == "host" else "cloud:isolated")).strip()
        auto_sleep_cloud = bool(body.get("auto_sleep_cloud", True))
        inject_gmail = bool(body.get("inject_gmail", True))
        res = await asyncio.to_thread(
            x_pool.start_x_seal_session,
            self.root,
            acct,
            target_kind=target_kind,
            target_id=target_id,
            auto_sleep_cloud=auto_sleep_cloud,
            inject_gmail=inject_gmail,
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        self.invalidate_read_cache("platform_plugins")
        return web.json_response(res)

    async def handle_x_seal_session_complete(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        auto_sleep_raw = body.get("auto_sleep_cloud")
        auto_sleep = None if auto_sleep_raw is None else bool(auto_sleep_raw)
        force_record = bool(body.get("force_record", False))
        res = await asyncio.to_thread(
            x_pool.complete_x_seal_session,
            self.root,
            sid,
            auto_sleep_cloud=auto_sleep,
            force_record=force_record,
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        self.invalidate_read_cache("platform_plugins")
        return web.json_response(res)

    async def handle_x_seal_session_cancel(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        res = await asyncio.to_thread(x_pool.cancel_x_seal_session, self.root, sid)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_x_seal_session_action(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        action = str(body.get("action") or "").strip()
        res = await asyncio.to_thread(x_pool.x_seal_session_action, self.root, sid, action)
        return web.json_response(res)

    async def handle_x_import_sealed_gmails(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        emails = body.get("emails") if isinstance(body.get("emails"), list) else ([body["email"]] if body.get("email") else None)
        res = await asyncio.to_thread(x_pool.import_sealed_gmails_to_x_pool, self.root, emails=emails, only_sealed=bool(body.get("only_sealed", True)))
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        self.invalidate_read_cache("platform_plugins")
        return web.json_response(res)

    async def handle_x_discover_local(self, _request: web.Request) -> web.Response:
        res = await asyncio.to_thread(x_pool.discover_local_x_profiles, self.root)
        return web.json_response(res)

    async def handle_x_import_local(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        sels = body.get("selections") if isinstance(body.get("selections"), list) else None
        res = await asyncio.to_thread(x_pool.import_local_x_profile, self.root, selections=sels)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        self.invalidate_read_cache("platform_plugins")
        return web.json_response(res)

    async def handle_x_credentials_update(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(x_pool.update_x_account_credentials, self.root, acct, body)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        self.invalidate_read_cache("platform_plugins")
        return web.json_response(res)

    async def handle_x_export_session(self, request: web.Request) -> web.Response:
        acct = request.match_info["acct"]
        res = await asyncio.to_thread(x_pool.export_x_account_session, self.root, acct)
        return web.json_response(res)

    async def handle_pool_account_add(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        extra_keys = (
            "quick_line", "password", "email_password", "cursor_password", "app_password",
            "totp_secret", "recovery_email", "recovery_sms", "imap_host", "imap_port",
            "api_key", "key", "base_url", "model", "session_token", "auth_json", "user",
            "membership_type",
            "platform", "handle", "phone", "proxy_port", "proxy_node", "device_template", "custom_package", "social_package", "source", "auth_token", "ct0", "seal_host_id",
        )
        extras = {k: body[k] for k in extra_keys if k in body and body[k] not in (None, "")}
        res = await asyncio.to_thread(
            pools.add_pool_account, self.root, pool,
            str(body.get("email") or ""), str(body.get("name") or ""), str(body.get("note") or ""),
            **extras,
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_parse_account_line(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        raw = str((body or {}).get("line") or "")
        return web.json_response({"ok": True, "parsed": pools._cred_lookup.parse_quick_account_line(raw)})

    async def handle_pool_account_delete(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        purge = bool((body or {}).get("purge"))
        res = await asyncio.to_thread(pools.delete_pool_account, self.root, pool, acct, purge)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_accounts_bulk_delete(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        accounts = body.get("accounts")
        if not isinstance(accounts, list):
            raise ValueError("accounts must be a list")
        purge = bool(body.get("purge"))
        return web.json_response(await asyncio.to_thread(
            pools.bulk_delete_pool_accounts, self.root, pool, accounts, purge,
        ))

    async def handle_pool_account_quota_get(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        quotas = await asyncio.to_thread(pools.load_ui_quotas, self.root)
        accounts = quotas.get("accounts") if isinstance(quotas, dict) else {}
        rec = accounts.get(f"{pool}/{acct}") if isinstance(accounts, dict) else None
        if not isinstance(rec, dict):
            rec = {
                "pool": pool,
                "account": acct,
                "used": None,
                "total": None,
                "remaining": None,
                "period": "monthly",
                "reset_at": None,
                "label": "",
                "tier": "",
                "source": "manual",
            }
        return web.json_response({"ok": True, "quota": rec})

    async def handle_pool_account_quota_save(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        rec = await asyncio.to_thread(pools.save_ui_quota, self.root, pool, acct, body or {})
        return web.json_response({"ok": True, "quota": rec})

    async def handle_pool_account_test_chat(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        message = str((body or {}).get("message") or "")
        res = await pools.test_pool_account_chat(self.root, pool, acct, message)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_solo_tree(self, request: web.Request) -> web.Response:
        bot = request.query.get("bot") or ""
        account = request.query.get("account") or ""
        force = (request.query.get("force") or "") in ("1", "true", "yes")
        data = await self._cached_fetch(
            f"solo:tree:{bot}",
            10.0,
            lambda: asyncio.to_thread(solo.list_solo_projects_tree, self.root, bot, account),
            force=force,
            stale_ttl=60.0,
        )
        return web.json_response(data)

    async def handle_solo_project_create(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(
                solo.create_solo_project,
                self.root,
                str(body.get("bot") or ""),
                str(body.get("name") or ""),
                str(body.get("project_path") or body.get("path") or ""),
                str(body.get("account") or ""),
            )
            self.invalidate_read_cache("solo:tree:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    def _serialize_solo_job_snapshot(self, job: dict[str, Any]) -> dict[str, Any]:
        snap = {
            k: v
            for k, v in job.items()
            if k not in ("bridge_url", "bridge_job_id", "bridge_channel")
        }
        end_ts = float(snap.get("finished_at") or time.time())
        snap["elapsed_sec"] = round(max(0.0, end_ts - float(snap.get("started_at") or end_ts)), 2)
        return snap

    def _find_active_solo_job(self, bot: str, project_id: str, session_id: str) -> dict[str, Any] | None:
        if not bot or not project_id or not session_id:
            return None
        matches: list[dict[str, Any]] = []
        for jid, j in self._solo_jobs.items():
            if j.get("status") != "running":
                continue
            if str(j.get("bot") or "") != bot or str(j.get("project_id") or "") != project_id or str(j.get("session_id") or "") != session_id:
                continue
            t = self._solo_tasks.get(jid)
            if t is not None and t.done():
                continue
            matches.append(j)
        if not matches:
            return None
        matches.sort(key=lambda x: float(x.get("started_at") or 0.0), reverse=True)
        return self._serialize_solo_job_snapshot(matches[0])

    async def handle_solo_chat_active(self, request: web.Request) -> web.Response:
        bot = str(request.query.get("bot") or "").strip()
        project_id = str(request.query.get("project_id") or "").strip()
        session_id = str(request.query.get("session_id") or "").strip()
        return web.json_response({"ok": True, "active_job": self._find_active_solo_job(bot, project_id, session_id)})

    async def handle_solo_messages(self, request: web.Request) -> web.Response:
        bot = request.query.get("bot") or ""
        account = request.query.get("account") or ""
        project_id = request.query.get("project_id") or ""
        session_id = request.query.get("session_id") or ""
        data = await asyncio.to_thread(
            solo.read_solo_session_messages, self.root, bot, account, project_id, session_id
        )
        if isinstance(data, dict):
            active = self._find_active_solo_job(str(bot), str(project_id), str(session_id))
            if active is not None:
                data["active_job"] = active
        return web.json_response(data)

    async def handle_solo_session_create(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        res = await asyncio.to_thread(
            solo.create_solo_session,
            self.root, str(body.get("bot") or ""), str(body.get("account") or ""),
            str(body.get("project_id") or ""), str(body.get("title") or ""),
        )
        self.invalidate_read_cache("solo:tree:")
        return web.json_response(res)

    async def handle_solo_delete(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        res = await asyncio.to_thread(
            solo.delete_solo_target,
            self.root, str(body.get("bot") or ""), str(body.get("project_id") or ""), str(body.get("session_id") or ""),
        )
        self.invalidate_read_cache("solo:tree:")
        return web.json_response(res)

    async def handle_solo_upload(self, request: web.Request) -> web.Response:
        ctype = (request.content_type or "").lower()
        saved: list[dict[str, Any]] = []
        if ctype.startswith("multipart/"):
            reader = await request.multipart()
            async for part in reader:
                if part.name not in ("file", "files", "attachment", "attachments"):
                    continue
                filename = part.filename or "upload.bin"
                mime = part.headers.get("Content-Type", "")
                chunks = []
                total = 0
                while True:
                    chunk = await part.read_chunk(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > solo.SOLO_UPLOAD_MAX_BYTES:
                        raise ValueError(f"Uploaded file exceeds {solo.SOLO_UPLOAD_MAX_BYTES // (1024 * 1024)}MB limit")
                    chunks.append(chunk)
                raw_bytes = b"".join(chunks)
                if not raw_bytes:
                    continue
                item = await asyncio.to_thread(
                    solo.save_solo_attachment,
                    self.root,
                    filename=filename,
                    raw_bytes=raw_bytes,
                    mime=mime,
                )
                saved.append(item)
        else:
            body = (await request.json()) if request.can_read_body else {}
            body = body if isinstance(body, dict) else {}
            data_b64 = str(body.get("data_b64") or "").strip()
            if "," in data_b64 and data_b64.startswith("data:"):
                data_b64 = data_b64.split(",", 1)[1]
            import base64 as _b64
            raw_bytes = _b64.b64decode(data_b64) if data_b64 else b""
            item = await asyncio.to_thread(
                solo.save_solo_attachment,
                self.root,
                filename=str(body.get("filename") or "upload.bin"),
                raw_bytes=raw_bytes,
                mime=str(body.get("mime") or ""),
            )
            saved.append(item)
        if not saved:
            raise ValueError("No valid files uploaded")
        return web.json_response({"ok": True, "attachments": saved, "attachment": saved[0]})

    async def handle_solo_upload_get(self, request: web.Request) -> web.StreamResponse:
        rel_path = request.match_info.get("rel_path", "")
        target = await asyncio.to_thread(solo.resolve_solo_attachment_path, self.root, rel_path)
        return web.FileResponse(path=target)

    async def handle_solo_chat(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
        res = await solo.execute_solo_chat(
            self.root,
            str(body.get("bot") or ""),
            str(body.get("account") or ""),
            str(body.get("message") or ""),
            project_id=str(body.get("project_id") or ""),
            session_id=str(body.get("session_id") or ""),
            model_override=str(body.get("model") or body.get("model_override") or ""),
            auto_failover=bool(body.get("auto_failover", False)),
            attachments=attachments,
        )
        self.invalidate_read_cache("solo:tree:")
        if not res.get("ok"):
            self.invalidate_read_cache("solo:accounts:")
            self.invalidate_read_cache("solo:models")
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_solo_smart_pick(self, request: web.Request) -> web.Response:
        body = (await request.json()) if (request.method == "POST" and request.can_read_body) else {}
        body = body if isinstance(body, dict) else {}
        bot = str(body.get("bot") or request.query.get("bot") or "").strip()
        force = str(body.get("force") or request.query.get("force") or "") in ("1", "true", "yes")
        raw_excl = body.get("exclude_accounts")
        if isinstance(raw_excl, list):
            excl = [str(x).strip() for x in raw_excl if str(x).strip()]
        else:
            q_ex = str(request.query.get("exclude") or "").strip()
            excl = [x.strip() for x in q_ex.split(",") if x.strip()] if q_ex else []
        if not bot:
            models = await self._cached_fetch(
                "solo:models",
                20.0,
                lambda: asyncio.to_thread(pools.list_agent_models, self.root),
                force=force,
                stale_ttl=120.0,
            )
            best_bot = next((m for m in models if int(m.get("ok_count") or 0) > 0), models[0] if models else None)
            if not best_bot:
                raise ValueError("No solo agent models configured")
            bot = str(best_bot["id"])
        accounts = await self._cached_fetch(
            f"solo:accounts:{bot}:c",
            12.0,
            lambda: asyncio.to_thread(solo.list_solo_accounts, self.root, bot, compact=True),
            force=force,
            stale_ttl=60.0,
        )
        picked = await asyncio.to_thread(
            solo.smart_pick_solo_target,
            self.root,
            bot,
            accounts=accounts,
            exclude_accounts=excl,
            include_fallbacks=True,
        )
        return web.json_response(picked)

    async def handle_solo_bootstrap(self, request: web.Request) -> web.Response:
        force = str(request.query.get("force") or "") in ("1", "true", "yes")
        smart = str(request.query.get("smart") or "1") not in ("0", "false", "no")
        req_bot = str(request.query.get("bot") or "").strip()
        req_acct = str(request.query.get("account") or "").strip()
        req_model = str(request.query.get("model") or "").strip()
        req_pid = str(request.query.get("project_id") or "").strip()
        req_sid = str(request.query.get("session_id") or "").strip()

        models = await self._cached_fetch(
            "solo:models",
            20.0,
            lambda: asyncio.to_thread(pools.list_agent_models, self.root),
            force=force,
            stale_ttl=120.0,
        )
        known_ids = {str(m.get("id") or "") for m in (models or []) if isinstance(m, dict)}
        bot = req_bot if req_bot in known_ids else ""
        if not bot and models:
            viable_bots = [m for m in models if int(m.get("ok_count") or 0) > 0]
            if viable_bots:
                viable_bots.sort(
                    key=lambda b: (solo._BOT_CAPABILITY_RANK.get(str(b.get("id") or ""), 50), int(b.get("ok_count") or 0)),
                    reverse=True,
                )
                bot = str(viable_bots[0]["id"])
            else:
                bot = str(models[0]["id"])

        if not bot:
            return web.json_response({"ok": True, "models": [], "accounts": [], "tree": {"projects": []}, "messages": []})

        accounts = await self._cached_fetch(
            f"solo:accounts:{bot}:c",
            12.0,
            lambda: asyncio.to_thread(solo.list_solo_accounts, self.root, bot, compact=True),
            force=force,
            stale_ttl=60.0,
        )
        smart_pick = await asyncio.to_thread(
            solo.smart_pick_solo_target,
            self.root,
            bot,
            accounts=accounts,
            include_fallbacks=True,
        )

        cur_acct_obj = next((a for a in accounts if a.get("name") == req_acct), None) if req_acct else None
        if smart:
            if cur_acct_obj and cur_acct_obj.get("is_valid_for_chat"):
                resolved_acct = str(cur_acct_obj["name"])
                acct_models = cur_acct_obj.get("available_models") or []
                cur_m_obj = next((m for m in acct_models if m.get("id") == req_model), None) if req_model else None
                if cur_m_obj and cur_m_obj.get("usable_now"):
                    resolved_model = req_model
                else:
                    resolved_model = str(cur_acct_obj.get("strongest_model") or cur_acct_obj.get("recommended_model") or "")
            elif smart_pick.get("ok") and smart_pick.get("account"):
                resolved_acct = str(smart_pick["account"])
                resolved_model = str(smart_pick.get("model") or "")
            else:
                resolved_acct = str((cur_acct_obj or (accounts[0] if accounts else {})).get("name") or "")
                resolved_model = req_model
        else:
            resolved_acct = str((cur_acct_obj or (accounts[0] if accounts else {})).get("name") or "")
            resolved_model = req_model

        tree = await self._cached_fetch(
            f"solo:tree:{bot}",
            10.0,
            lambda: asyncio.to_thread(solo.list_solo_projects_tree, self.root, bot, resolved_acct),
            force=force,
            stale_ttl=60.0,
        )
        projects = tree.get("projects") or []
        resolved_pid = ""
        resolved_sid = ""
        if projects:
            has_p = any(p.get("project_id") == req_pid for p in projects)
            resolved_pid = req_pid if has_p else str(projects[0].get("project_id") or "")
            proj_obj = next((p for p in projects if p.get("project_id") == resolved_pid), projects[0])
            sids = proj_obj.get("sessions") or []
            has_s = any(s.get("session_id") == req_sid for s in sids)
            resolved_sid = req_sid if has_s else (str(sids[0].get("session_id") or "") if sids else "")

        messages: list[dict[str, Any]] = []
        if resolved_pid and resolved_sid:
            msg_doc = await asyncio.to_thread(
                solo.read_solo_session_messages, self.root, bot, resolved_acct, resolved_pid, resolved_sid
            )
            messages = list(msg_doc.get("messages") or [])

        active_job = self._find_active_solo_job(bot, resolved_pid, resolved_sid)
        return web.json_response({
            "ok": True,
            "models": models,
            "bot": bot,
            "accounts": accounts,
            "smart_pick": smart_pick,
            "resolved_account": resolved_acct,
            "resolved_model": resolved_model,
            "tree": tree,
            "resolved_project_id": resolved_pid,
            "resolved_session_id": resolved_sid,
            "messages": messages,
            "active_job": active_job,
        })

    async def handle_solo_chat_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        bot = str(body.get("bot") or "")
        account = str(body.get("account") or "")
        message = str(body.get("message") or "").strip()
        project_id = str(body.get("project_id") or "")
        session_id = str(body.get("session_id") or "")
        model_override = str(body.get("model") or body.get("model_override") or "")
        auto_failover = bool(body.get("auto_failover", False))
        attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
        if not message and not attachments:
            raise ValueError("message or attachments is required")

        active_existing = self._find_active_solo_job(bot, project_id, session_id)
        if active_existing is not None and not bool(body.get("replace_busy", False)):
            return web.json_response(
                {
                    "ok": False,
                    "state": "session_busy",
                    "error": f"当前会话已有进行中的回复任务（job_id={active_existing['job_id']}，已耗时 {active_existing['elapsed_sec']}s），已自动为您接管实时状态",
                    "active_job": active_existing,
                },
                status=409,
            )

        finished_ids = [jid for jid, j in self._solo_jobs.items() if j.get("status") != "running"]
        if len(finished_ids) > 120:
            finished_ids.sort(key=lambda jid: float(self._solo_jobs[jid].get("started_at") or 0))
            for old_id in finished_ids[:-120]:
                self._solo_jobs.pop(old_id, None)
                self._solo_tasks.pop(old_id, None)

        job_id = "solo_" + secrets.token_hex(6)
        now_ts = time.time()
        job_rec: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "bot": bot,
            "account": account,
            "model": model_override,
            "project_id": project_id,
            "session_id": session_id,
            "message": message,
            "attachments": attachments,
            "bridge_url": "",
            "bridge_job_id": "",
            "bridge_channel": "",
            "started_at": now_ts,
            "updated_at": now_ts,
            "stage": "queued",
            "detail": "正在调度执行通道...",
            "partial_text": "",
            "events": [],
            "trace_steps": [],
            "result": None,
            "error": "",
        }
        self._solo_jobs[job_id] = job_rec

        def _on_progress(ev: dict[str, Any]) -> None:
            if not isinstance(ev, dict):
                return
            job_rec["updated_at"] = time.time()
            stage = str(ev.get("stage") or job_rec.get("stage") or "running")
            detail = str(ev.get("detail") or "")
            if stage:
                job_rec["stage"] = stage
            if detail:
                job_rec["detail"] = detail
                events = job_rec["events"]
                if not events or events[-1].get("detail") != detail:
                    events.append({"ts": round(time.time() - now_ts, 1), "stage": stage, "detail": detail})
                    if len(events) > 30:
                        del events[:-30]
            if ev.get("account"):
                job_rec["account"] = str(ev["account"])
            if ev.get("bridge_url"):
                job_rec["bridge_url"] = str(ev["bridge_url"])
            if ev.get("bridge_job_id"):
                job_rec["bridge_job_id"] = str(ev["bridge_job_id"])
            if ev.get("bridge_channel"):
                job_rec["bridge_channel"] = str(ev["bridge_channel"])
            if ev.get("partial_text") is not None:
                job_rec["partial_text"] = str(ev["partial_text"])
            if isinstance(ev.get("trace_steps"), list):
                job_rec["trace_steps"] = list(ev["trace_steps"][-40:])

        async def _runner() -> None:
            try:
                res = await solo.execute_solo_chat(
                    self.root,
                    bot,
                    account,
                    message,
                    project_id=project_id,
                    session_id=session_id,
                    model_override=model_override,
                    auto_failover=auto_failover,
                    attachments=attachments,
                    progress_cb=_on_progress,
                )
                job_rec["result"] = res
                if res.get("account"):
                    job_rec["account"] = str(res["account"])
                if res.get("model"):
                    job_rec["model"] = str(res["model"])
                if isinstance(res.get("thinking_trace"), list):
                    job_rec["trace_steps"] = list(res["thinking_trace"][-40:])
                job_rec["finished_at"] = time.time()
                job_rec["status"] = "done"
                self.invalidate_read_cache("solo:tree:")
                if not res.get("ok"):
                    self.invalidate_read_cache("solo:accounts:")
                    self.invalidate_read_cache("solo:models")
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("pool:")
            except asyncio.CancelledError:
                job_rec["status"] = "cancelled"
                job_rec["error"] = "用户已取消执行"
                job_rec["finished_at"] = time.time()
                raise
            except Exception as exc:
                job_rec["status"] = "error"
                job_rec["error"] = str(exc)
                job_rec["finished_at"] = time.time()

        self._solo_tasks[job_id] = asyncio.create_task(_runner())
        return web.json_response({"ok": True, "job_id": job_id, "status": "running", "started_at": now_ts})

    async def handle_solo_chat_status(self, request: web.Request) -> web.Response:
        job_id = str(request.query.get("job_id") or "").strip()
        job = self._solo_jobs.get(job_id)
        if not job:
            return web.json_response({"ok": False, "error": "Unknown solo job_id"}, status=404)
        return web.json_response({"ok": True, **self._serialize_solo_job_snapshot(job)})

    async def handle_solo_chat_cancel(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        job_id = str((body or {}).get("job_id") or request.query.get("job_id") or "").strip()
        task = self._solo_tasks.get(job_id)
        job = self._solo_jobs.get(job_id)
        if not job:
            return web.json_response({"ok": False, "error": "Unknown solo job_id"}, status=404)
        b_url = str(job.get("bridge_url") or "").strip().rstrip("/")
        b_jid = str(job.get("bridge_job_id") or "").strip()
        b_ch = str(job.get("bridge_channel") or "").strip()
        if task and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1.2)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        if b_url and (b_jid or b_ch):
            def _post_bridge_cancel() -> None:
                import urllib.request as _ureq
                u = f"{b_url}/jobs/{urllib.parse.quote(b_jid)}/cancel" if b_jid else f"{b_url}/channels/cancel"
                payload_b = json.dumps({"job_id": b_jid, "channel": b_ch, "reason": "ui_cancel", "wait_sec": 1.0}).encode("utf-8")
                req = _ureq.Request(u, data=payload_b, method="POST")
                req.add_header("Content-Type", "application/json")
                opener = _ureq.build_opener(_ureq.ProxyHandler({}))
                with opener.open(req, timeout=3.0):
                    pass
            try:
                await asyncio.wait_for(asyncio.to_thread(_post_bridge_cancel), timeout=3.2)
            except Exception:
                pass
        if job.get("status") == "running":
            job["status"] = "cancelled"
            job["error"] = "用户已取消执行"
            job["finished_at"] = time.time()
        return web.json_response({"ok": True, "job_id": job_id, "status": job["status"]})

    async def handle_solo_extensions_list(self, request: web.Request) -> web.Response:
        bot = request.query.get("bot") or ""
        force = (request.query.get("force") or "") in ("1", "true", "yes")
        data = await self._cached_fetch(
            f"solo:extensions:{bot}",
            180.0,
            lambda: solo.list_solo_extensions(self.root, bot),
            force=force,
            stale_ttl=600.0,
        )
        return web.json_response(data)

    async def handle_solo_extensions_mutate(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        bot = str(body.get("bot") or "")
        res = await solo.mutate_solo_extension(self.root, bot, body or {})
        self.invalidate_read_cache(f"solo:extensions:{bot}")
        return web.json_response(res)

    async def handle_group_rooms(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "rooms": await asyncio.to_thread(group_bus.list_rooms, self.root)})

    async def handle_group_member_models(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(pools.list_group_member_model_options, self.root))

    async def handle_group_room_create(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body or {}
        cmd_text = str(body.get("command") or "").strip()
        if cmd_text.lower().startswith("/ngc"):
            room = await asyncio.to_thread(group_bus.parse_ngc_command, self.root, str(body.get("parent_room_id") or ""), cmd_text)
        else:
            room = await asyncio.to_thread(
                group_bus.create_room,
                self.root,
                title=str(body.get("title") or "AI 联合评审群"),
                members=body.get("members") if isinstance(body.get("members"), list) else None,
                captain=str(body.get("captain") or "antigravity"),
                vice_captain=str(body.get("vice_captain") or ""),
                mode=str(body.get("mode") or "debate"),
                depth_level=str(body.get("depth_level") or "high"),
                listen_mode=str(body.get("listen_mode") or ""),
                hear_max_rounds=int(body.get("hear_max_rounds") or 0),
                parent_room_id=str(body.get("parent_room_id") or ""),
                kind=str(body.get("kind") or ""),
                topic_anchor=str(body.get("topic_anchor") or ""),
                linked_thread_ts=str(body.get("linked_thread_ts") or ""),
                member_models=(body.get("member_models") if isinstance(body.get("member_models"), dict) else ((body.get("settings") or {}).get("member_models") if isinstance(body.get("settings"), dict) else None)),
                member_account_models=(body.get("member_account_models") if isinstance(body.get("member_account_models"), dict) else ((body.get("settings") or {}).get("member_account_models") if isinstance(body.get("settings"), dict) else None)),
            )
        want_pf = self._want_preflight(body)
        sync_pf = bool(body.get("sync_preflight", False))
        out: dict[str, Any] = {"ok": True, "room": room, "preflight_started": False}
        if want_pf:
            new_rid = room["room_id"]
            if sync_pf:
                out["preflight"] = await group_bus.preflight_room_members(self.root, new_rid, emit_report=True)
                out["room"] = await asyncio.to_thread(lambda: group_bus.get_room_detail(self.root, new_rid)["room"])
            else:
                self._preflight_tasks[new_rid] = asyncio.create_task(
                    group_bus.preflight_room_members(self.root, new_rid, emit_report=True)
                )
                out["preflight_started"] = True
        return web.json_response(out)

    async def handle_group_room_preflight(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body or {}
        bots = body.get("bots") if isinstance(body.get("bots"), list) else None
        sync_run = bool(body.get("sync", False))
        emit_report = bool(body.get("emit_report", True))
        old_pf = self._preflight_tasks.get(rid)
        if old_pf and not old_pf.done():
            if sync_run:
                return web.json_response(await old_pf)
            return web.json_response({"ok": True, "accepted": True, "already_running": True})
        if sync_run:
            res = await group_bus.preflight_room_members(self.root, rid, bots=bots, emit_report=emit_report)
            return web.json_response(res)
        self._preflight_tasks[rid] = asyncio.create_task(
            group_bus.preflight_room_members(self.root, rid, bots=bots, emit_report=emit_report)
        )
        return web.json_response({"ok": True, "accepted": True, "preflight_started": True})

    async def handle_group_room_detail(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        data = await asyncio.to_thread(group_bus.get_room_detail, self.root, rid)
        task = self._group_tasks.get(rid)
        pf = self._preflight_tasks.get(rid)
        data["running"] = bool(task and not task.done())
        data["preflight_running"] = bool(pf and not pf.done())
        return web.json_response(data)

    async def handle_group_room_delete(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        task = self._group_tasks.pop(rid, None)
        if task and not task.done():
            task.cancel()
        pf = self._preflight_tasks.pop(rid, None)
        if pf and not pf.done():
            pf.cancel()
        return web.json_response(await asyncio.to_thread(group_bus.delete_room, self.root, rid))

    async def handle_group_room_settings(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        room = await asyncio.to_thread(
            group_bus.update_room_settings,
            self.root, rid,
            settings=body.get("settings") if isinstance(body.get("settings"), dict) else None,
            title=str(body["title"]) if "title" in body and body["title"] is not None else None,
            topic_anchor=str(body["topic_anchor"]) if "topic_anchor" in body and body["topic_anchor"] is not None else None,
            members=body["members"] if "members" in body and isinstance(body.get("members"), list) else None,
            depth_level=str(body.get("depth_level") or ""),
            mode=str(body.get("mode") or ""),
            listen_mode=str(body.get("listen_mode") or ""),
            hear_max_rounds=int(body.get("hear_max_rounds") or 0),
            captain=str(body.get("captain") or ""),
            vice_captain=str(body["vice_captain"]) if "vice_captain" in body and body["vice_captain"] is not None else None,
            linked_thread_ts=str(body["linked_thread_ts"]) if "linked_thread_ts" in body and body["linked_thread_ts"] is not None else None,
        )
        return web.json_response({"ok": True, "room": room})

    async def handle_group_message_update(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        seq = int(request.match_info["seq"])
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        msg = await asyncio.to_thread(
            group_bus.update_message,
            self.root, rid, seq,
            text=str(body.get("text") or ""),
        )
        return web.json_response({"ok": True, "message": msg})

    async def handle_group_message_delete(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        seq = int(request.match_info["seq"])
        res = await asyncio.to_thread(group_bus.delete_message, self.root, rid, seq)
        return web.json_response(res)

    async def handle_group_room_captain(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        new_captain = str(body.get("captain") or body.get("bot") or "").strip()
        if not new_captain:
            raise ValueError("captain is required")
        vice_captain = str(body.get("vice_captain") or "").strip()
        reason = str(body.get("reason") or "manual_webui").strip()
        wake = bool(body.get("wake", True))
        interrupt_running = bool(body.get("interrupt_running", True))
        sync_run = bool(body.get("sync", False))
        sync_subrooms = bool(body.get("sync_subrooms", False))
        linked_thread_ts = str(body.get("linked_thread_ts") or "").strip()

        interrupted = False
        old_t = self._group_tasks.get(rid)
        if old_t and not old_t.done() and interrupt_running:
            old_t.cancel()
            try:
                await asyncio.wait_for(old_t, timeout=3.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            self._group_tasks.pop(rid, None)
            interrupted = True

        res = await asyncio.to_thread(
            group_bus.switch_captain,
            self.root, rid, new_captain,
            reason=reason,
            source="webui",
            vice_captain=vice_captain,
            auto_add_member=bool(body.get("auto_add_member", True)),
            linked_thread_ts=linked_thread_ts,
            sync_subrooms=sync_subrooms,
            wake_linked_thread=wake,
        )
        res["interrupted"] = interrupted

        should_wake = wake and (res.get("changed") or interrupted or bool(body.get("force_wake")))
        if should_wake:
            cur_t = self._group_tasks.get(rid)
            if sync_run:
                res["resume_result"] = await group_bus.resume_after_captain_switch(self.root, rid, res)
            elif not cur_t or cur_t.done():
                self._group_tasks[rid] = asyncio.create_task(group_bus.resume_after_captain_switch(self.root, rid, res))
                res["waking"] = True
        return web.json_response(res)

    async def handle_group_room_message(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        raw_text = str(body.get("message") or "").strip()
        raw_attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
        norm_attachments = await asyncio.to_thread(solo._normalize_solo_attachments, self.root, raw_attachments) if raw_attachments else []
        if not raw_text and not norm_attachments:
            raise ValueError("message or attachments is required")
        att_prompt = await asyncio.to_thread(solo.format_attachments_for_prompt, norm_attachments) if norm_attachments else ""
        if raw_text and att_prompt:
            prompt_text = f"{raw_text}\n\n{att_prompt}"
        elif att_prompt:
            prompt_text = f"请查看并分析我发送的附件：\n\n{att_prompt}"
        else:
            prompt_text = raw_text
        stored_text = raw_text or (f"[发送了 {len(norm_attachments)} 个附件]" if norm_attachments else "")
        text = raw_text
        if text.lower().startswith("/ngc"):
            new_room = await asyncio.to_thread(group_bus.parse_ngc_command, self.root, rid, text)
            if self._want_preflight(body):
                self._preflight_tasks[new_room["room_id"]] = asyncio.create_task(
                    group_bus.preflight_room_members(self.root, new_room["room_id"], emit_report=True)
                )
            return web.json_response({"ok": True, "ngc_created": new_room})

        await self._await_room_preflight(rid)
        sync_run = bool(body.get("sync", False))
        cmd_cap, _rest_text, is_pure_switch = await asyncio.to_thread(group_bus.parse_captain_command, self.root, text)
        captain_switched = None
        if cmd_cap:
            old_t = self._group_tasks.get(rid)
            if old_t and not old_t.done() and is_pure_switch:
                old_t.cancel()
                try:
                    await asyncio.wait_for(old_t, timeout=3.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass
                self._group_tasks.pop(rid, None)
            captain_switched = await asyncio.to_thread(
                group_bus.switch_captain,
                self.root, rid, cmd_cap,
                reason="chat_command",
                source="chat",
                wake_linked_thread=True,
            )

        msg = await asyncio.to_thread(group_bus.append_message, self.root, rid, "human", stored_text, account="human", msg_kind="human", extra_visual=({"attachments": norm_attachments} if norm_attachments else None))
        if captain_switched and is_pure_switch:
            if sync_run:
                res = await group_bus.resume_after_captain_switch(self.root, rid, captain_switched)
                return web.json_response({"ok": True, "human_message": msg, "captain_switched": captain_switched, "result": res})
            cur_t = self._group_tasks.get(rid)
            if not cur_t or cur_t.done():
                self._group_tasks[rid] = asyncio.create_task(group_bus.resume_after_captain_switch(self.root, rid, captain_switched))
            return web.json_response({"ok": True, "accepted": True, "human_message": msg, "captain_switched": captain_switched})

        room_meta = await asyncio.to_thread(group_bus.get_room_detail, self.root, rid)
        room_kind = str((room_meta.get("room") or {}).get("kind") or "")
        trigger_orch = bool(body.get("orchestrate", False)) or group_bus.is_team_collab_request(text)
        resume_target_rid = ""
        if not trigger_orch and room_kind != "report" and group_bus.is_resume_request(text):
            resume_target_rid = await asyncio.to_thread(group_bus.resolve_resume_root_room, self.root, rid)
        topics = body.get("topics") if isinstance(body.get("topics"), list) else None
        mode = str(body.get("mode") or ("collab" if ("分工" in text and "辩论" not in text) else "debate"))
        revise_raw = body.get("revise_report", None)
        revise_arg = bool(revise_raw) if revise_raw is not None else None
        impl_raw = body.get("implement_solution", None)
        impl_arg = bool(impl_raw) if impl_raw is not None else None

        async def _runner():
            if trigger_orch:
                return await group_bus.run_orchestrated_workflow(self.root, rid, prompt_text, mode=mode, topics=topics)
            if resume_target_rid:
                return await group_bus.resume_after_captain_switch(
                    self.root, resume_target_rid, {"old_captain": "", "reason": "human_continue", "auto_resume": True}
                )
            if room_kind == "report":
                return await group_bus.run_report_room_turn(
                    self.root, rid, prompt_text, revise_report=revise_arg, implement_solution=impl_arg
                )
            return await group_bus.run_casual_turn_with_stall(self.root, rid, prompt_text)

        if sync_run:
            res = await _runner()
            out_payload: dict[str, Any] = {"ok": True, "human_message": msg, "result": res}
            if captain_switched:
                out_payload["captain_switched"] = captain_switched
            return web.json_response(out_payload)
        task_key = resume_target_rid or rid
        old_t = self._group_tasks.get(task_key)
        if old_t and not old_t.done():
            raise ValueError("当前群聊正在执行上一轮调度，请稍候完成")
        self._group_tasks[task_key] = asyncio.create_task(_runner())
        out_payload = {"ok": True, "accepted": True, "human_message": msg}
        if captain_switched:
            out_payload["captain_switched"] = captain_switched
        return web.json_response(out_payload)

    async def handle_group_room_orchestrate(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        task_text = str(body.get("task") or "").strip()
        topics = [str(x).strip() for x in (body.get("topics") or []) if str(x).strip()]
        mode = str(body.get("mode") or "debate")
        if not task_text and not topics:
            raise ValueError("task or topics required")
        await self._await_room_preflight(rid)
        await asyncio.to_thread(
            group_bus.append_message, self.root, rid, "human",
            task_text or ("请对以下议题开展团队流程：\n" + "\n".join(f"议题：{t}" for t in topics)),
            account="human", at_targets=["all"], msg_kind="human",
        )
        sync_run = bool(body.get("sync", False))
        if sync_run:
            res = await group_bus.run_orchestrated_workflow(self.root, rid, task_text or "多议题讨论", mode=mode, topics=topics or None)
            return web.json_response({"ok": True, "result": res})
        old_t = self._group_tasks.get(rid)
        if old_t and not old_t.done():
            raise ValueError("当前群聊正在执行上一轮调度")
        self._group_tasks[rid] = asyncio.create_task(
            group_bus.run_orchestrated_workflow(self.root, rid, task_text or "多议题讨论", mode=mode, topics=topics or None)
        )
        return web.json_response({"ok": True, "accepted": True})

    async def handle_group_room_retrospective(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        emit_msg = bool(body.get("emit_message", True))
        mark_done = bool(body.get("mark_done", False))
        interactive = bool(body.get("interactive", False))
        create_sub = bool(body.get("create_subroom", interactive))
        if interactive:
            res = await group_bus.run_retrospective_conference(
                self.root,
                rid,
                emit_message=emit_msg,
                mark_done=mark_done,
                create_subroom=create_sub,
            )
            return web.json_response(res)
        res = await asyncio.to_thread(
            group_bus.generate_room_retrospective,
            self.root,
            rid,
            emit_message=emit_msg,
            mark_done=mark_done,
            create_subroom=create_sub,
        )
        return web.json_response(res)

    async def handle_group_room_repair(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        failed_bot = str(body.get("failed_bot") or "").strip()
        reason = str(body.get("reason") or "手动触发旁路修复诊断").strip()
        sync_run = bool(body.get("sync", False))
        detail = await asyncio.to_thread(group_bus.get_room_detail, self.root, rid)
        room = detail["room"]
        if room.get("kind") == "repair":
            rep_rid = rid
            parent_rid = str(room.get("parent_id") or "")
            if not failed_bot:
                import re as _re
                _mb = _re.search(r"修复\s*([A-Za-z0-9_.\-]+)", str(room.get("title") or "") + " " + str(room.get("topic_anchor") or ""))
                failed_bot = _mb.group(1) if _mb else ""
        else:
            if not failed_bot:
                raise ValueError("failed_bot is required when triggering repair from parent room")
            force_new_rep = bool(body.get("force_new", True))
            rep_rid = await asyncio.to_thread(
                group_bus._spawn_repair_subroom, self.root, room, failed_bot, reason, auto_schedule=False, force_new=force_new_rep
            )
            parent_rid = rid
        if sync_run:
            res = await group_bus.run_repair_subroom_workflow(
                self.root, rep_rid, parent_room_id=parent_rid, failed_bot=failed_bot, reason=reason
            )
            return web.json_response({"ok": True, "repair_room_id": rep_rid, "result": res})
        started = group_bus._schedule_repair_subroom(
            self.root, rep_rid, parent_room_id=parent_rid, failed_bot=failed_bot, reason=reason
        )
        return web.json_response({"ok": True, "accepted": True, "started": started, "repair_room_id": rep_rid})

    async def handle_group_room_report(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        synthesize = bool(body.get("synthesize", True))
        refresh = bool(body.get("refresh", False))
        task_text = str(body.get("task") or "").strip()
        res = await group_bus.create_or_update_report_subroom(
            self.root, rid, task_text=task_text, synthesize_with_captain=synthesize, refresh=refresh
        )
        return web.json_response(res)

    async def handle_group_room_report_file(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        detail = await asyncio.to_thread(group_bus.get_room_detail, self.root, rid)
        room = detail["room"]
        parent_rid = str(room.get("parent_id") or "") if room.get("kind") == "report" else rid
        pid = str(room.get("project_id") or "")
        sol_path = (self.root / "workspace" / "group_projects" / pid / f"FINAL_SOLUTION_{parent_rid}.md").resolve()
        allowed_root = (self.root / "workspace" / "group_projects").resolve()
        content = ""
        if sol_path.is_relative_to(allowed_root) and sol_path.is_file():
            content = await asyncio.to_thread(sol_path.read_text, "utf-8", "replace")
        else:
            msgs = detail.get("messages") or []
            latest_rep = next((m for m in reversed(msgs) if m.get("msg_kind") == "final_report" and str(m.get("text") or "").strip()), None)
            if not latest_rep and room.get("kind") != "report" and detail.get("report_room_id"):
                rpt_det = await asyncio.to_thread(group_bus.get_room_detail, self.root, str(detail["report_room_id"]))
                latest_rep = next((m for m in reversed(rpt_det.get("messages") or []) if m.get("msg_kind") == "final_report" and str(m.get("text") or "").strip()), None)
            if latest_rep:
                content = group_bus._extract_solution_document_body(str(latest_rep.get("text") or ""))
        if not content:
            return web.json_response({"ok": False, "error": "final solution report not generated yet"}, status=404)
        if str(request.query.get("download") or "") in ("1", "true", "yes"):
            fname = f"FINAL_SOLUTION_{parent_rid}.md"
            return web.Response(
                text=content,
                content_type="text/markdown",
                charset="utf-8",
                headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
        rel_path = str(sol_path.relative_to(self.root)) if sol_path.is_relative_to(self.root) else f"FINAL_SOLUTION_{parent_rid}.md"
        return web.json_response({"ok": True, "path": rel_path, "content": content})

    async def handle_group_room_artifact(self, request: web.Request) -> web.Response:
        rid = request.match_info["room_id"]
        _ = await asyncio.to_thread(group_bus.get_room_detail, self.root, rid)
        raw_path = str(request.query.get("path") or "").strip()
        if not raw_path or "\x00" in raw_path:
            return web.json_response({"ok": False, "error": "path query parameter is required"}, status=400)
        if ".." in Path(raw_path).parts:
            return web.json_response({"ok": False, "error": "forbidden artifact path"}, status=403)
        try:
            cand = Path(raw_path)
            target = (cand if cand.is_absolute() else (self.root / cand)).resolve()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid artifact path"}, status=400)

        allowed_roots = (
            (self.root / "workspace").resolve(),
            (self.root / "threads").resolve(),
            (self.root / "team").resolve(),
        )
        if not any(target.is_relative_to(ar) for ar in allowed_roots):
            return web.json_response({"ok": False, "error": "forbidden artifact path"}, status=403)
        low_name = target.name.lower()
        if (
            low_name.startswith(".")
            or target.suffix.lower() in (".sqlite", ".db", ".sqlite3", ".token", ".key", ".pem", ".env")
            or any(tok in low_name for tok in ("ui_auth", "bots.json", "secret", "credential"))
        ):
            return web.json_response({"ok": False, "error": "forbidden artifact path"}, status=403)
        if not target.is_file():
            return web.json_response({"ok": False, "error": "artifact not found"}, status=404)

        rel_path = str(target.relative_to(self.root)) if target.is_relative_to(self.root) else target.name
        mime_t, _ = mimetypes.guess_type(target.name)
        mime_t = mime_t or "application/octet-stream"
        if target.suffix.lower() in (".md", ".markdown"):
            mime_t = "text/markdown"
        elif target.suffix.lower() in (".log", ".txt", ".py", ".sh", ".yaml", ".yml", ".toml", ".ini"):
            mime_t = "text/plain"

        want_dl = str(request.query.get("download") or "") in ("1", "true", "yes")
        want_raw = str(request.query.get("raw") or "") in ("1", "true", "yes")
        if want_dl or want_raw:
            headers = {}
            if want_dl:
                headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
            data = await asyncio.to_thread(target.read_bytes)
            if mime_t.startswith(("text/", "application/json")) or target.suffix.lower() in (".svg", ".html", ".htm", ".csv"):
                ct = mime_t if mime_t != "application/octet-stream" else "text/plain"
                return web.Response(body=data, content_type=ct, charset="utf-8", headers=headers)
            return web.Response(body=data, content_type=mime_t, headers=headers)

        size_b = target.stat().st_size
        is_image = target.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")
        text_exts = {
            ".md", ".markdown", ".txt", ".py", ".js", ".jsx", ".ts", ".tsx", ".sh", ".bash",
            ".json", ".yaml", ".yml", ".sql", ".css", ".html", ".htm", ".svg", ".log", ".csv",
            ".toml", ".ini", ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".java",
        }
        is_text = (target.suffix.lower() in text_exts) or mime_t.startswith("text/")
        if is_image:
            return web.json_response({
                "ok": True,
                "path": rel_path,
                "name": target.name,
                "kind": "image",
                "mime": mime_t,
                "size": size_b,
            })
        if not is_text:
            return web.json_response({
                "ok": True,
                "path": rel_path,
                "name": target.name,
                "kind": "binary",
                "mime": mime_t,
                "size": size_b,
            })
        max_bytes = 512 * 1024
        raw_bytes = await asyncio.to_thread(target.read_bytes)
        truncated = len(raw_bytes) > max_bytes
        text_c = raw_bytes[:max_bytes].decode("utf-8", errors="replace")
        return web.json_response({
            "ok": True,
            "path": rel_path,
            "name": target.name,
            "kind": "text",
            "mime": mime_t,
            "size": size_b,
            "truncated": truncated,
            "content": text_c,
        })

    async def handle_group_project_context(self, request: web.Request) -> web.Response:
        pid = request.match_info["project_id"]
        ctx = await asyncio.to_thread(group_bus._load_project_context, self.root, pid)
        return web.json_response({"ok": True, "project_context": ctx})

    async def handle_agent_models(self, request: web.Request) -> web.Response:
        force = (request.query.get("force") or "") in ("1", "true", "yes")
        models = await self._cached_fetch(
            "solo:models",
            20.0,
            lambda: asyncio.to_thread(pools.list_agent_models, self.root),
            force=force,
            stale_ttl=120.0,
        )
        return web.json_response({"ok": True, "models": models})

    async def handle_agent_accounts(self, request: web.Request) -> web.Response:
        bot = request.query.get("bot") or ""
        force = (request.query.get("force") or "") in ("1", "true", "yes")
        compact = (request.query.get("compact") or "") in ("1", "true", "yes")
        cache_key = f"solo:accounts:{bot}:{'c' if compact else 'f'}"
        if compact:
            accounts = await self._cached_fetch(
                cache_key,
                12.0,
                lambda: asyncio.to_thread(solo.list_solo_accounts, self.root, bot, compact=True),
                force=force,
                stale_ttl=60.0,
            )
        else:
            accounts = await self._cached_fetch(
                cache_key,
                12.0,
                lambda: asyncio.to_thread(pools.list_agent_accounts, self.root, bot),
                force=force,
                stale_ttl=60.0,
            )
        smart_pick = None
        try:
            smart_pick = await asyncio.to_thread(
                solo.smart_pick_solo_target,
                self.root,
                bot,
                accounts=accounts,
                include_fallbacks=True,
            )
        except Exception:
            smart_pick = None
        return web.json_response({"ok": True, "accounts": accounts, "smart_pick": smart_pick})

    async def handle_agent_chat(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        bot = str(body.get("bot") or "")
        account = str(body.get("account") or "")
        message = str(body.get("message") or "")
        pid = str(body.get("project_id") or "")
        sid = str(body.get("session_id") or "")
        model_ov = str(body.get("model") or body.get("model_override") or "")
        return web.json_response(await pools.agent_chat(self.root, bot, account, message, project_id=pid, session_id=sid, model_override=model_ov))

    async def handle_pool_account_login(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        mode = str((body or {}).get("mode") or "auto").strip()
        return web.json_response(await pools.start_account_login_job(self.root, pool, acct, mode))

    async def handle_pool_login_methods(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        return web.json_response({"methods": pools.LOGIN_METHODS.get(pool, [])})

    async def handle_pool_local_login_script(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        scheme = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
        host = request.headers.get("X-Forwarded-Host") or request.host or "127.0.0.1:8090"
        server_url = f"{scheme}://{host}"
        script = pools.build_local_web_login_script(pool, server_url)
        fname = f"local_web_login_{pool}.py"
        return web.Response(
            text=script,
            headers={
                "Content-Type": "text/x-python; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{fname}"',
            },
        )

    async def handle_pool_account_credentials(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        return web.json_response(await asyncio.to_thread(pools.get_account_credentials, self.root, pool, acct))

    async def handle_emails_list(self, request: web.Request) -> web.Response:
        scope = str(request.query.get("scope") or "all").strip().lower()
        if scope not in ("all", "pooled", "unpooled"):
            scope = "all"
        force = str(request.query.get("force") or "") in ("1", "true")
        payload = await self._cached_fetch(
            f"emails:{scope}",
            30.0,
            lambda: asyncio.to_thread(email_dir.list_email_directory, self.root, scope=scope),
            force=force,
            stale_ttl=300.0,
        )
        pid = id(payload)
        gen_at = payload.get("generated_at") if isinstance(payload, dict) else None
        cached_resp = self._emails_resp_cache.get(scope)
        if cached_resp and cached_resp[0] == pid and cached_resp[1] == gen_at:
            raw_bytes, gz_bytes = cached_resp[2], cached_resp[3]
        else:
            raw_bytes = await asyncio.to_thread(
                lambda d: json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                payload,
            )
            gz_bytes = await asyncio.to_thread(gzip.compress, raw_bytes, 3)
            if len(self._emails_resp_cache) >= 6:
                self._emails_resp_cache.clear()
            self._emails_resp_cache[scope] = (pid, gen_at, raw_bytes, gz_bytes)
        accept_gz = "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
        if accept_gz and len(gz_bytes) < len(raw_bytes):
            return web.Response(
                body=gz_bytes,
                content_type="application/json",
                headers={
                    "Content-Encoding": "gzip",
                    "Vary": "Accept-Encoding",
                    "Cache-Control": "no-store",
                },
            )
        return web.Response(
            body=raw_bytes,
            content_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    async def handle_emails_totp(self, _request: web.Request) -> web.Response:
        payload = await asyncio.to_thread(email_dir.list_email_totps, self.root)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def handle_email_detail(self, request: web.Request) -> web.Response:
        email_addr = str(request.query.get("email") or "").strip()
        return web.json_response(await asyncio.to_thread(email_dir.get_email_detail, self.root, email_addr))

    async def handle_email_reveal(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        email_addr = str(body.get("email") or "").strip()
        fields = body.get("fields") if isinstance(body.get("fields"), list) else None
        return web.json_response(await asyncio.to_thread(email_dir.reveal_email_secrets, self.root, email_addr, fields=fields))

    async def handle_email_credentials_save(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        res = await asyncio.to_thread(email_dir.save_email_credentials, self.root, body)
        self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_email_fetch_code(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        return web.json_response(await asyncio.to_thread(email_dir.start_email_code_job, self.root, body))

    async def handle_email_fetch_code_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response({"ok": True, "job": await asyncio.to_thread(email_dir.get_email_code_job, job_id)})

    async def handle_gmail_keepalive_config_get(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "config": await asyncio.to_thread(email_dir.get_gmail_keepalive_config, self.root)})

    async def handle_gmail_keepalive_config_save(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        cfg = await asyncio.to_thread(email_dir.save_gmail_keepalive_config, self.root, body)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("emails:")
        return web.json_response({"ok": True, "config": cfg})

    async def handle_email_steward_summary(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(email_dir.get_steward_overview_summary, self.root))

    async def handle_email_steward_investigations(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(email_dir.build_drop_investigations_report, self.root))

    async def handle_email_steward_auto_heal(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        opts = {
            "force": True,
            "harvest_thinkbook": bool(body.get("harvest_thinkbook", True)),
            "harvest_local_chrome": bool(body.get("harvest_local_chrome", True)),
            "seal_staged": True,
            "auto_heal_dropped": True,
            "force_auto_heal": bool(body.get("force_auto_heal", True)),
            "max_heal_attempts": int(body.get("max_heal_attempts") or 6),
            "max_standby_promotions": int(body.get("max_standby_promotions") or 3),
            "browser_rotate_sealed": False,
            **({"emails": body["emails"]} if isinstance(body.get("emails"), list) else {}),
        }
        res = await asyncio.to_thread(email_dir.start_account_steward_job, self.root, opts)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_email_steward_decouple_sessions(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        if body.get("sync"):
            res = await asyncio.to_thread(
                email_dir.decouple_shared_google_sessions,
                self.root,
                emails=(body.get("emails") if isinstance(body.get("emails"), list) else None),
                max_accounts=int(body.get("max_accounts") or 4),
                force=bool(body.get("force", True)),
            )
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("emails:")
            return web.json_response(res)
        opts = {
            "force": True,
            "harvest_thinkbook": False,
            "harvest_local_chrome": False,
            "seal_staged": False,
            "auto_heal_dropped": False,
            "browser_rotate_sealed": False,
            "decouple_shared_sids": True,
            "force_decouple": bool(body.get("force", True)),
            "max_shadow_decouples": int(body.get("max_accounts") or 6),
            "onboard_platforms": False,
            **({"emails": body["emails"]} if isinstance(body.get("emails"), list) else {}),
        }
        res = await asyncio.to_thread(email_dir.start_account_steward_job, self.root, opts)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_email_steward_run(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(email_dir.start_account_steward_job, self.root, body)
        self.invalidate_read_cache("overview")
        return web.json_response(res)

    async def handle_email_steward_status(self, request: web.Request) -> web.Response:
        job_id = str(request.match_info.get("job_id") or "").strip()
        if not job_id:
            return web.json_response(await asyncio.to_thread(email_dir.get_steward_overview_summary, self.root))
        try:
            res = await asyncio.to_thread(email_dir.get_account_steward_job, job_id)
            if (res.get("job") or {}).get("status") != "running":
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("emails:")
                self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_sync_profiles(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        emails = body.get("emails") if isinstance(body.get("emails"), list) else None
        overwrite_stale = bool(body.get("overwrite_stale", False))
        res = await asyncio.to_thread(
            email_dir.sync_gmail_profiles_from_sources,
            self.root,
            emails=emails,
            overwrite_stale=overwrite_stale,
        )
        return web.json_response(res)

    async def handle_gmail_keepalive_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(email_dir.start_gmail_keepalive_job, self.root, body))

    async def handle_gmail_keepalive_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(email_dir.get_gmail_keepalive_job, job_id))

    async def handle_gmail_account_op_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(gmail_ops.start_gmail_account_op_job, self.root, body)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_gmail_account_op_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            res = await asyncio.to_thread(gmail_ops.get_gmail_account_op_status, job_id)
            if res.get("status") == "succeeded" or res.get("changed_fields") or res.get("totp_mismatch"):
                self.invalidate_read_cache("emails:")
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_account_op_input(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(gmail_ops.submit_gmail_account_op_input, job_id, body)
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_gmail_account_op_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            res = await asyncio.to_thread(gmail_ops.cancel_gmail_account_op_job, job_id)
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_interactive_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(email_dir.start_gmail_interactive_login, self.root, body))

    async def handle_gmail_interactive_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(email_dir.get_gmail_interactive_login_job, job_id))

    async def handle_gmail_interactive_stop(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(email_dir.stop_gmail_interactive_login, self.root, job_id))

    async def handle_gmail_import_session(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(email_dir.import_gmail_browser_session, self.root, body)
        self.invalidate_read_cache("emails:")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_gmail_seal_job_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(email_dir.start_gmail_seal_job, self.root, body))

    async def handle_gmail_seal_job_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(email_dir.get_gmail_seal_job, job_id))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_seal_job_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(email_dir.cancel_gmail_seal_job, job_id))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_seal_job_handoff_action(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            return web.json_response(await asyncio.to_thread(email_dir.execute_seal_job_handoff_action, job_id, body))
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_gmail_batch_import(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        if body.get("async_job"):
            return web.json_response(
                await asyncio.to_thread(email_dir.start_gmail_seal_job, self.root, {**body, "mode": "thinkbook_batch"})
            )
        verify_online = bool(body.get("verify_online", False))
        propagate = bool(body.get("propagate_pools", True))
        clean_shells = bool(body.get("clean_shells", True))
        return web.json_response(
            await asyncio.to_thread(
                email_dir.batch_import_local_chrome_google_accounts,
                self.root,
                body,
                verify_online=verify_online,
                propagate_pools=propagate,
                clean_shells=clean_shells,
                force_overwrite=bool(body.get("force_overwrite", False)),
                auto_onboard_platforms=bool(body.get("auto_onboard_platforms", True)),
            )
        )

    async def handle_gmail_seal_phone_start(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            email_dir.start_gmail_phone_seal,
            self.root,
            str(body.get("email") or ""),
            target_id=str(body.get("target_id") or "cloud:minimal"),
            auto_sleep_cloud=bool(body.get("auto_sleep_cloud", True)),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_gmail_seal_phone_complete(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            email_dir.complete_gmail_phone_seal,
            self.root,
            str(body.get("email") or ""),
            target_id=str(body.get("target_id") or "cloud:minimal"),
            slot_id=str(body.get("slot_id") or ""),
            auto_sleep_cloud=bool(body.get("auto_sleep_cloud", True)),
            phone_label=str(body.get("phone_label") or ""),
            job_id=str(body.get("job_id") or ""),
        )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("emails:")
        return web.json_response(res)

    async def handle_gmail_seal_phone_jobs_list(self, request: web.Request) -> web.Response:
        import mobile_gms_sealer as _gms
        jobs = await asyncio.to_thread(_gms.list_gms_phone_seal_jobs)
        return web.json_response({"ok": True, "jobs": jobs})

    async def handle_gmail_seal_phone_job_status(self, request: web.Request) -> web.Response:
        import mobile_gms_sealer as _gms
        job_id = str(request.match_info.get("job_id") or "")
        try:
            res = await asyncio.to_thread(_gms.get_gms_phone_seal_job, job_id)
            if res.get("job", {}).get("status") == "done":
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_seal_phone_job_action(self, request: web.Request) -> web.Response:
        import mobile_gms_sealer as _gms
        job_id = str(request.match_info.get("job_id") or "")
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        act = str(body.get("action") or "").strip()
        try:
            res = await asyncio.to_thread(_gms.gms_phone_seal_job_action, self.root, job_id, act, payload=body)
            if act in ("complete_now", "sleep_now"):
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_gmail_seal_phone_job_cancel(self, request: web.Request) -> web.Response:
        import mobile_gms_sealer as _gms
        job_id = str(request.match_info.get("job_id") or "")
        res = await asyncio.to_thread(_gms.cancel_gms_phone_seal_job, self.root, job_id)
        return web.json_response(res)

    async def handle_gmail_wake_phone(self, request: web.Request) -> web.Response:
        import mobile_gms_sealer as _gms
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(
                _gms.wake_gms_phone_for_verification,
                self.root,
                str(body.get("email") or ""),
                target_id=str(body.get("target_id") or "cloud:isolated"),
            )
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except (ValueError, KeyError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_gmail_seal_and_sync(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        if body.get("async_job"):
            return web.json_response(
                await asyncio.to_thread(email_dir.start_gmail_seal_job, self.root, {**body, "mode": "seal_and_sync"})
            )
        emails = body.get("emails") if isinstance(body.get("emails"), list) else (
            [str(body["email"])] if body.get("email") else None
        )
        verify_online = bool(body.get("verify_online", True))
        propagate = bool(body.get("propagate_pools", True))
        clean_shells = bool(body.get("clean_shells", True))
        return web.json_response(
            await asyncio.to_thread(
                email_dir.seal_and_sync_gmail_accounts,
                self.root,
                emails=emails,
                verify_online=verify_online,
                propagate_pools=propagate,
                clean_shells=clean_shells,
                auto_onboard_platforms=bool(body.get("auto_onboard_platforms", True)),
            )
        )

    async def handle_gmail_platform_onboard_start(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(pools.start_google_platform_onboarding_job, self.root, body))

    async def handle_gmail_platform_onboard_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            res = await asyncio.to_thread(pools.get_google_platform_onboarding_job, job_id)
            if (res.get("job") or {}).get("status") != "running":
                self.invalidate_read_cache("emails:")
                self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_platform_onboard_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            res = await asyncio.to_thread(pools.cancel_google_platform_onboarding_job, job_id)
            self.invalidate_read_cache("emails:")
            self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_gmail_platform_onboard_handoff_action(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(pools.execute_google_platform_onboarding_handoff_action, job_id, body)
            kind_s = str(body.get("kind") or "").strip().lower()
            if kind_s in ("ban_and_next", "skip_and_next", "complete") or res.get("provider_banned") or res.get("completed"):
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("pool:")
                self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_gmail_platform_onboard_summary(self, _request: web.Request) -> web.Response:
        def _build_sum():
            base = pools.load_platform_onboard_status(self.root)
            live = pools.get_live_platform_onboard_summary(self.root)
            return {"ok": True, **base, **live}
        return web.json_response(await asyncio.to_thread(_build_sum))

    async def handle_email_inbox_cached(self, request: web.Request) -> web.Response:
        email_addr = str(request.query.get("email") or "").strip()
        folder = str(request.query.get("folder") or "inbox").strip().lower()
        return web.json_response(await asyncio.to_thread(email_dir.get_cached_email_inbox, self.root, email_addr, folder=folder))

    async def handle_email_inbox_fetch(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(email_dir.start_email_inbox_job, self.root, body))

    async def handle_email_inbox_fetch_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response({"ok": True, "job": await asyncio.to_thread(email_dir.get_email_inbox_job, job_id)})

    async def handle_email_message_read(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(email_dir.read_email_message, self.root, body))

    async def handle_pool_account_credentials_reveal(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        return web.json_response(await asyncio.to_thread(pools.reveal_account_password, self.root, pool, acct))

    async def handle_pool_prepare_login_proxy(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        res = await asyncio.to_thread(
            pools.prepare_login_proxy,
            self.root,
            pool,
            email=str(body.get("email") or ""),
            account=str(body.get("account") or ""),
        )
        return web.json_response(res)

    async def handle_wb_import_session(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        if pool == "gmail":
            res = await asyncio.to_thread(email_dir.import_gmail_browser_session, self.root, body)
        elif pool == "workbuddy":
            res = await asyncio.to_thread(
                pools.import_workbuddy_session,
                self.root,
                email=str(body.get("email") or ""),
                info_json=body.get("info_json"),
                note=str(body.get("note") or ""),
                backup=bool(body.get("backup", True)),
            )
        else:
            res = await asyncio.to_thread(
                pools.import_pool_session,
                self.root,
                pool,
                email=str(body.get("email") or ""),
                info_json=body.get("info_json"),
                note=str(body.get("note") or ""),
                account=str(body.get("account") or ""),
                backup=bool(body.get("backup", True)),
                proxy_port=int(body.get("proxy_port") or 0),
                proxy_node=str(body.get("proxy_node") or ""),
                browser_meta=body.get("browser_meta") if isinstance(body.get("browser_meta"), dict) else None,
            )
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_wb_desktop_checkout(self, request: web.Request) -> web.Response:
        import inspect
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support desktop checkout")
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        host = str(body.get("desktop_host") or "")
        include_creds = bool(body.get("direct_apply"))
        if "include_credentials" in inspect.signature(pools.checkout_workbuddy_desktop).parameters:
            res = await asyncio.to_thread(
                pools.checkout_workbuddy_desktop,
                self.root,
                acct,
                host,
                include_credentials=include_creds,
            )
        else:
            res = await asyncio.to_thread(pools.checkout_workbuddy_desktop, self.root, acct, host)
        return web.json_response(res)

    def _collect_bootstrap_status(self) -> dict[str, Any]:
        import importlib.util
        py_mods = ["aiohttp", "pyotp", "cryptography", "websockets", "playwright"]
        py_status = {m: bool(importlib.util.find_spec(m)) for m in py_mods}
        bins = ["python3", "node", "npm", "google-chrome", "chromium", "cloudflared", "wb-gateway", "ai-vault"]
        bin_status = {b: bool(shutil.which(b) or (Path.home() / ".local/bin" / b).is_file()) for b in bins}
        dist_ok = (self.static_dir / "index.html").is_file()
        missing = [f"pip:{k}" for k, ok in py_status.items() if not ok] + [f"bin:{k}" for k, ok in bin_status.items() if not ok and k not in ("chromium",)]
        return {
            "ok": len(missing) == 0 and dist_ok,
            "python_modules": py_status,
            "binaries": bin_status,
            "frontend_built": dist_ok,
            "missing": missing,
            "install_script_exists": (self.root / "scripts/install_aigroupchat.sh").is_file(),
        }

    async def handle_bootstrap_status(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(self._collect_bootstrap_status))

    async def handle_bootstrap_browser_bridge_zip(self, _request: web.Request) -> web.Response:
        raw_bytes = await asyncio.to_thread(host_bridge.build_extension_zip_bytes, self.root)
        return web.Response(
            body=raw_bytes,
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": 'attachment; filename="aigroupchat-browser-bridge.zip"',
            },
        )

    async def handle_local_host_status(self, request: web.Request) -> web.Response:
        force = str(request.query.get("force") or "").lower() in ("1", "true", "yes")
        return web.json_response(await asyncio.to_thread(host_bridge.probe_thinkbook_status, force=force))

    async def handle_local_host_bootstrap_companion(self, request: web.Request) -> web.Response:
        scheme = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
        host = request.headers.get("X-Forwarded-Host") or request.host or "127.0.0.1:8090"
        return web.json_response(
            await asyncio.to_thread(host_bridge.bootstrap_thinkbook_companion, f"{scheme}://{host}")
        )

    async def handle_local_host_batch_extract_google(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        if body.get("async_job"):
            return web.json_response(
                await asyncio.to_thread(email_dir.start_gmail_seal_job, self.root, {**body, "mode": "thinkbook_batch"})
            )
        raw_skip = body.get("skip_emails")
        force_ow = bool(body.get("force_overwrite", False))
        skip_list = list(raw_skip) if isinstance(raw_skip, list) else ([] if force_ow else await asyncio.to_thread(email_dir._sealed_skip_emails, self.root))
        extract_res = await asyncio.to_thread(
            host_bridge.batch_extract_all_google_from_thinkbook,
            browser=str(body.get("browser") or ""),
            include_app_cookies=bool(body.get("include_app_cookies", True)),
            skip_emails=skip_list,
        )
        if not extract_res.get("ok") or not isinstance(extract_res.get("accounts"), list):
            return web.json_response(
                {"ok": False, "error": str(extract_res.get("error") or "ThinkBook Chrome 批量读取失败（DSH 未返回 accounts）")},
                status=400,
            )
        imp = await asyncio.to_thread(
            email_dir.batch_import_local_chrome_google_accounts,
            self.root,
            extract_res,
            verify_online=bool(body.get("verify_online", False)),
            propagate_pools=bool(body.get("propagate_pools", True)),
            clean_shells=bool(body.get("clean_shells", True)),
            force_overwrite=force_ow,
            auto_onboard_platforms=bool(body.get("auto_onboard_platforms", True)),
        )
        self.invalidate_read_cache("emails:")
        return web.json_response({
            **imp,
            "hostname": extract_res.get("hostname") or "ThinkBook",
            "total_scanned": extract_res.get("total_scanned", 0),
            "extracted_count": extract_res.get("extracted_count", 0),
            "skipped_count": extract_res.get("skipped_count", 0),
        })

    async def handle_local_host_extract_cookies(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        scheme = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
        host = request.headers.get("X-Forwarded-Host") or request.host or "127.0.0.1:8090"
        ui_token = str(self.auth.get("token") or "")
        return web.json_response(
            await asyncio.to_thread(
                host_bridge.extract_and_import_from_thinkbook,
                pool=str(body.get("pool") or ""),
                profile=str(body.get("profile") or ""),
                email=str(body.get("email") or ""),
                note=str(body.get("note") or ""),
                account=str(body.get("account") or ""),
                server_origin=f"{scheme}://{host}",
                ui_token=ui_token,
            )
        )

    async def handle_local_host_launch_web_login(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(await asyncio.to_thread(host_bridge.dsh_thinkbook_launch_login, body))

    async def handle_local_host_web_login_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(host_bridge.dsh_thinkbook_web_login_status, job_id))

    async def handle_local_host_web_login_capture(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(host_bridge.dsh_thinkbook_web_login_capture, job_id))

    async def handle_local_host_web_login_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        return web.json_response(await asyncio.to_thread(host_bridge.dsh_thinkbook_web_login_cancel, job_id))

    async def handle_local_host_exec(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                host_bridge.dsh_thinkbook_exec,
                body.get("cmd"),
                cwd=str(body.get("cwd") or "~"),
                timeout_sec=int(body.get("timeout_sec") or 30),
            )
        )

    async def handle_local_host_fs_list(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                host_bridge.dsh_thinkbook_fs_list,
                path=str(body.get("path") or "~"),
                limit=int(body.get("limit") or 200),
            )
        )

    async def handle_local_host_fs_read(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(host_bridge.dsh_thinkbook_fs_read, path=str(body.get("path") or ""))
        )

    async def handle_local_host_fs_write(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                host_bridge.dsh_thinkbook_fs_write,
                path=str(body.get("path") or ""),
                content=str(body.get("content") or ""),
                backup=bool(body.get("backup", True)),
            )
        )

    async def handle_bootstrap_companion_tar(self, _request: web.Request) -> web.Response:
        import io as _io, tarfile as _tf
        bin_dir = Path.home() / ".local/bin"
        buf = _io.BytesIO()
        with _tf.open(fileobj=buf, mode="w:gz") as tf:
            for name in ("wb_gateway.py", "host_companion.py", "wb_client_setup.py", "ai_vault.py", "proxy_pool.py"):
                cand = bin_dir / name
                if cand.is_file():
                    raw = cand.read_bytes()
                    ti = _tf.TarInfo(name=name)
                    ti.size = len(raw)
                    ti.mode = 0o755
                    tf.addfile(ti, _io.BytesIO(raw))
        return web.Response(body=buf.getvalue(), headers={"Content-Type": "application/gzip", "Content-Disposition": 'attachment; filename="wb-companion.tar.gz"'})

    async def handle_bootstrap_companion_sh(self, request: web.Request) -> web.Response:
        origin = f"{request.scheme}://{request.host}"
        host_only = request.host.split(":", 1)[0]
        script = f"""#!/usr/bin/env bash
set -euo pipefail
echo "[wb-companion] Installing AI Group Chat / WorkBuddy local desktop companion (:8046)..."
mkdir -p "$HOME/.local/bin" "$HOME/.wb-gateway" "$HOME/.config/systemd/user"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT
curl -fsSL "{origin}/api/bootstrap/companion.tar.gz" -o "$TMPD/companion.tar.gz"
tar -xzf "$TMPD/companion.tar.gz" -C "$HOME/.local/bin"
chmod +x "$HOME/.local/bin/"*.py
ln -sf "$HOME/.local/bin/wb_gateway.py" "$HOME/.local/bin/wb-gateway"
ln -sf "$HOME/.local/bin/wb_client_setup.py" "$HOME/.local/bin/wb-client-setup"
ln -sf "$HOME/.local/bin/ai_vault.py" "$HOME/.local/bin/ai-vault"
PY="$(command -v python3)"
"$PY" -m pip install --user -q aiohttp cryptography pyotp || true
if [ ! -f "$HOME/.wb-gateway/config.json" ]; then
  "$PY" "$HOME/.local/bin/wb_gateway.py" init-config --upstream "http://{host_only}:8046" || true
fi
if command -v systemctl >/dev/null 2>&1; then
  cat > "$HOME/.config/systemd/user/wb-gateway.service" <<UNIT
[Unit]
Description=WorkBuddy AI Pool Companion & Gateway (:8046)
After=network-online.target graphical-session.target
Wants=graphical-session.target

[Service]
Type=simple
ExecStart=$PY $HOME/.local/bin/wb-gateway serve
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now wb-gateway.service
  systemctl --user restart wb-gateway.service
else
  nohup "$PY" "$HOME/.local/bin/wb-gateway" serve >/tmp/wb-companion.log 2>&1 &
fi
echo "[wb-companion] Local companion :8046 is now ACTIVE! Return to browser and click again."
"""
        return web.Response(text=script, content_type="text/x-shellscript")

    async def handle_bootstrap_companion_ps1(self, request: web.Request) -> web.Response:
        origin = f"{request.scheme}://{request.host}"
        host_only = request.host.split(":", 1)[0]
        script = f"""$ErrorActionPreference = "Stop"
Write-Host "[wb-companion] Installing WorkBuddy local companion (:8046)..."
$BinDir = Join-Path $env:USERPROFILE ".local\\bin"
$GwDir = Join-Path $env:USERPROFILE ".wb-gateway"
New-Item -ItemType Directory -Force -Path $BinDir, $GwDir | Out-Null
$TarPath = Join-Path $env:TEMP "wb-companion.tar.gz"
Invoke-WebRequest -Uri "{origin}/api/bootstrap/companion.tar.gz" -OutFile $TarPath
tar -xzf $TarPath -C $BinDir
python -m pip install -q aiohttp cryptography pyotp
if (-not (Test-Path (Join-Path $GwDir "config.json"))) {{
  python (Join-Path $BinDir "wb_gateway.py") init-config --upstream "http://{host_only}:8046"
}}
Start-Process -FilePath "python" -ArgumentList @((Join-Path $BinDir "wb_gateway.py"), "serve") -WindowStyle Hidden
Write-Host "[wb-companion] Local companion :8046 started! Return to browser and click again."
"""
        return web.Response(text=script, content_type="text/plain")

    async def handle_wb_desktop_bundle(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support desktop bundle")
        fname, raw_bytes = await asyncio.to_thread(pools.build_workbuddy_desktop_tar_bytes, self.root, acct)
        return web.Response(
            body=raw_bytes,
            headers={
                "Content-Type": "application/gzip",
                "Content-Disposition": f'attachment; filename="{fname}"',
            },
        )

    async def handle_wb_desktop_release(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support desktop release")
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        return web.json_response(await asyncio.to_thread(
            pools.release_workbuddy_desktop,
            self.root,
            acct,
            info_json=body.get("info_json"),
            probe=bool(body.get("probe", True)),
        ))

    async def handle_wb_oauth_start(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support browser OAuth jump")
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        return web.json_response(await pools.start_workbuddy_oauth(
            self.root,
            email=str(body.get("email") or ""),
            account_name=str(body.get("account") or body.get("name") or ""),
            note=str(body.get("note") or ""),
            backup=bool(body.get("backup", True)),
        ))

    async def handle_wb_oauth_latest(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support browser OAuth jump")
        return web.json_response({"ok": True, "session": pools.get_latest_workbuddy_oauth()})

    async def handle_wb_oauth_status(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support browser OAuth jump")
        sid = request.match_info["session_id"]
        return web.json_response({"ok": True, "session": pools.get_workbuddy_oauth(sid)})

    async def handle_wb_oauth_dismiss(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support browser OAuth jump")
        sid = request.match_info["session_id"]
        return web.json_response({"ok": True, "session": pools.dismiss_workbuddy_oauth(sid)})

    async def handle_wb_oauth_cancel(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support browser OAuth jump")
        sid = request.match_info["session_id"]
        return web.json_response({"ok": True, "session": pools.cancel_workbuddy_oauth(sid)})

    async def handle_wb_credits_refresh(self, request: web.Request) -> web.Response:
        pool = str(request.match_info["pool"] or "").strip().lower()
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        acct = str(body.get("account") or "")
        if pool == "workbuddy":
            res = await asyncio.to_thread(pools.refresh_workbuddy_credits, self.root, acct)
        elif pool in pools.FREE_GATEWAY_POOLS or pool == "free_pools":
            res = await asyncio.to_thread(
                pools.refresh_free_pool_credits,
                self.root,
                "" if pool == "free_pools" else pool,
                acct,
            )
        elif pool == "claude":
            res = await asyncio.to_thread(pools.refresh_claude_quotas, self.root, acct)
        elif pool in ("chatgpt", "codex", "antigravity"):
            res = await asyncio.to_thread(
                pools.refresh_gateway_quotas,
                self.root,
                "codex" if pool in ("chatgpt", "codex") else pool,
                account=acct,
            )
        else:
            raise ValueError(f"Pool '{pool}' does not support credits refresh")
        self._invalidate_pool_caches()
        return web.json_response(res)

    async def handle_wb_checkin(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support daily check-in")
        body = await request.json() if request.can_read_body else {}
        body = body or {}
        acct = str(body.get("account") or "")
        active_poke = body.get("active_poke") if "active_poke" in body else None
        return web.json_response(await asyncio.to_thread(
            pools.run_workbuddy_checkin,
            self.root,
            acct,
            trigger="manual",
            active_poke=active_poke,
        ))

    async def handle_wb_checkin_config(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool != "workbuddy":
            raise ValueError(f"Pool '{pool}' does not support check-in schedule")
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            raise ValueError("Invalid JSON object")
        cfg = await asyncio.to_thread(pools.save_wb_checkin_config, self.root, body)
        return web.json_response({"ok": True, "checkin_config": cfg})

    async def handle_pool_relogin_status(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        job_id = request.match_info["job_id"]
        return web.json_response({"ok": True, "job": pools.get_relogin_job(pool, job_id)})

    async def handle_pool_relogin_cancel(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        job_id = request.match_info["job_id"]
        try:
            return web.json_response(pools.cancel_relogin_job(pool, job_id))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_pool_relogin_list(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        limit = int(request.query.get("limit") or 20)
        return web.json_response({"ok": True, "jobs": pools.list_relogin_jobs(pool, limit=limit)})

    async def handle_android_recovery_status(self, request: web.Request) -> web.Response:
        proxy_port = int(request.query.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        return web.json_response(await asyncio.to_thread(pools.android_recovery_status, self.root, proxy_port=proxy_port))

    async def handle_android_recovery_launch(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        avd = str(body.get("avd") or "")
        proxy_port = int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        return web.json_response(
            await asyncio.to_thread(pools.android_recovery_launch, self.root, avd=avd, proxy_port=proxy_port)
        )

    async def handle_android_recovery_open_verify(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        verify_url = str(body.get("verify_url") or "")
        pool = str(body.get("pool") or "")
        account = str(body.get("account") or "")
        proxy_port = int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        launch_numberify = bool(body.get("launch_numberify", False))
        return web.json_response(
            await asyncio.to_thread(
                pools.android_recovery_open_verify,
                self.root,
                verify_url,
                pool=pool,
                account=account,
                proxy_port=proxy_port,
                launch_numberify=launch_numberify,
            )
        )

    async def handle_android_recovery_open_numberify(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        proxy_port = int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        return web.json_response(
            await asyncio.to_thread(pools.android_recovery_open_numberify, self.root, proxy_port=proxy_port)
        )

    async def handle_android_recovery_auto_step(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                pools.android_recovery_auto_step,
                self.root,
                verify_url=str(body.get("verify_url") or ""),
                avd=str(body.get("avd") or ""),
                pool=str(body.get("pool") or ""),
                account=str(body.get("account") or ""),
                proxy_port=int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT),
                open_numberify=bool(body.get("open_numberify", True)),
            )
        )

    async def handle_android_recovery_stop(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        proxy_port = int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        return web.json_response(
            await asyncio.to_thread(pools.android_recovery_stop, self.root, proxy_port=proxy_port)
        )

    async def handle_android_recovery_import_session(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                pools.android_import_account_session,
                self.root,
                pool=str(body.get("pool") or ""),
                account=str(body.get("account") or ""),
                email=str(body.get("email") or ""),
                target_url=str(body.get("target_url") or body.get("url") or ""),
                proxy_port=int(body.get("proxy_port") or 0),
                platform=str(body.get("platform") or ""),
                flow_id=str(body.get("flow_id") or ""),
                session_id=str(body.get("session_id") or ""),
                clear_others=bool(body.get("clear_others", False)),
            )
        )

    async def handle_android_recovery_restore_session(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                pools.android_restore_mobile_session,
                self.root,
                key=str(body.get("key") or ""),
                proxy_port=int(body.get("proxy_port") or 0),
                target_url=str(body.get("target_url") or body.get("url") or ""),
            )
        )

    async def handle_android_recovery_capture_session(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                pools.android_capture_mobile_session,
                self.root,
                pool=str(body.get("pool") or ""),
                account=str(body.get("account") or ""),
                email=str(body.get("email") or ""),
                target_url=str(body.get("target_url") or body.get("url") or ""),
            )
        )

    async def handle_android_recovery_launch_app(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        return web.json_response(
            await asyncio.to_thread(
                pools.android_recovery_launch_app,
                self.root,
                app=str(body.get("app") or "gmail"),
                pool=str(body.get("pool") or ""),
                account=str(body.get("account") or ""),
                email=str(body.get("email") or ""),
                proxy_port=int(body.get("proxy_port") or 0),
            )
        )

    async def handle_qr_downgrade_status(self, request: web.Request) -> web.Response:
        proxy_port = int(request.query.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        return web.json_response(await asyncio.to_thread(pools.qr_downgrade_status, self.root, proxy_port=proxy_port))

    async def handle_qr_downgrade_launch(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        pool = str(body.get("pool") or "")
        account = str(body.get("account") or "")
        target_url = str(body.get("target_url") or "")
        open_herosms = bool(body.get("open_herosms", True))
        open_automa = bool(body.get("open_automa", True))
        proxy_port = int(body.get("proxy_port") or pools.DEFAULT_CLASH_PORT)
        display = str(body.get("display") or pools.RECOVERY_DISPLAY)
        return web.json_response(
            await asyncio.to_thread(
                pools.qr_downgrade_launch,
                self.root,
                pool=pool,
                account=account,
                target_url=target_url,
                open_herosms=open_herosms,
                open_automa=open_automa,
                proxy_port=proxy_port,
                display=display,
            )
        )

    async def handle_qr_downgrade_automa_workflow(self, _request: web.Request) -> web.Response:
        wf = pools.build_automa_qr_workflow()
        body = json.dumps(wf, ensure_ascii=False, indent=2).encode("utf-8")
        return web.Response(
            body=body,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{pools.AUTOMA_WORKFLOW_FILENAME}"',
            },
        )

    async def handle_remote_desktop_info(self, request: web.Request) -> web.Response:
        target = str(request.query.get("target") or "recovery")
        return web.json_response(await self._run_desktop(pools.remote_desktop_info, self.root, target=target))

    async def handle_bot_desktops_catalog(self, _request: web.Request) -> web.Response:
        res = await self._run_desktop(bot_desktop_engine.get_fleet_catalog)
        return web.json_response(res)

    async def handle_bot_desktops_info(self, request: web.Request) -> web.Response:
        target = str(request.query.get("target") or "bot:leishen:antigravity")
        try:
            res = await self._run_desktop(bot_desktop_engine.remote_target_info, target)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_bot_desktops_action(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target = str(body.get("target") or "")
        if not target:
            host_id = str(body.get("host") or "leishen")
            bot_id = str(body.get("bot") or "antigravity")
            mode = str(body.get("mode") or "isolated")
            target = bot_desktop_engine.format_bot_target(host_id, bot_id, mode)
        action = str(body.get("action") or "ensure")
        try:
            res = await self._run_desktop(bot_desktop_engine.remote_target_action, target, action, body)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_phones_list(self, request: web.Request) -> web.Response:
        inc_ts = str(request.query.get("include_tailscale") or "1") != "0"
        res = await self._run_desktop(scrcpy_bridge.list_phones_payload, self.root, include_tailscale=inc_ts)
        return web.json_response(res)

    async def handle_phones_pair(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await self._run_desktop(
                scrcpy_bridge.pair_remote_phone,
                self.root,
                host=body.get("host"),
                port=body.get("port"),
                pairing_code=body.get("pairing_code") or body.get("code"),
            )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_phones_discover(self, request: web.Request) -> web.Response:
        scan_5555 = str(request.query.get("scan_5555") or "1") != "0"
        res = await self._run_desktop(scrcpy_bridge.discover_lan_phones, self.root, scan_5555=scan_5555)
        return web.json_response(res)

    async def handle_phones_install_tailscale(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target_or_serial = str(body.get("target") or body.get("serial") or "").strip()
        if not target_or_serial:
            return web.json_response({"ok": False, "error": "缺少 target 或 serial 参数"}, status=400)
        host_node = str(body.get("host_node") or "").strip().lower()
        try:
            if host_node == "thinkbook":
                res = await self._run_desktop(
                    scrcpy_bridge.bridge_thinkbook_usb_action,
                    self.root,
                    serial=target_or_serial,
                    action="install_tailscale",
                )
            else:
                res = await self._run_desktop(
                    scrcpy_bridge.install_tailscale_on_phone,
                    self.root,
                    target_or_serial=target_or_serial,
                    force_reinstall=bool(body.get("force_reinstall")),
                    launch=bool(body.get("launch", True)),
                )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=409)

    async def handle_phones_connect(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        host_node = str(body.get("host_node") or "").strip().lower()
        try:
            if host_node == "thinkbook" and body.get("serial"):
                res = await self._run_desktop(
                    scrcpy_bridge.bridge_thinkbook_usb_action,
                    self.root,
                    serial=str(body.get("serial") or ""),
                    action="enable_wireless",
                    alias=str(body.get("alias") or ""),
                )
            else:
                res = await self._run_desktop(
                    scrcpy_bridge.connect_remote_phone,
                    self.root,
                    host=body.get("host") or "",
                    port=body.get("port") or 5555,
                    serial_override=str(body.get("serial") or ""),
                    alias=str(body.get("alias") or ""),
                    switch_tcpip=bool(body.get("switch_tcpip")),
                )
            if res.get("ok"):
                self.invalidate_read_cache()
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_phone_action(self, request: web.Request) -> web.Response:
        phone_id = str(request.match_info.get("phone_id") or "").strip()
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        action = str(body.get("action") or "").strip()
        try:
            res = await self._run_desktop(
                scrcpy_bridge.phone_action,
                self.root,
                phone_id,
                action,
                switch_tcpip=bool(body.get("switch_tcpip")),
                force_reinstall=bool(body.get("force_reinstall")),
            )
            self.invalidate_read_cache()
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=409)

    async def handle_recovery_handoff_status(self, request: web.Request) -> web.Response:
        job_id = str(request.query.get("job_id") or "").strip()
        snap = await asyncio.to_thread(
            pools.get_recovery_handoff_snapshot,
            for_job_id=job_id,
            include_x98_windows=True,
            force_windows=True,
        )
        return web.json_response({"ok": True, **snap})

    async def handle_recovery_handoff_preempt(self, request: web.Request) -> web.Response:
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        job_id = str(body.get("job_id") or "").strip()
        mode = str(body.get("mode") or "preempt").strip().lower()
        try:
            res = await asyncio.to_thread(pools.preempt_recovery_handoff, job_id=job_id, mode=mode)
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_pool_challenge_screenshot(self, request: web.Request) -> web.Response:
        raw = str(request.query.get("path") or "").strip()
        if not raw or "/" not in raw:
            return web.json_response({"ok": False, "error": "invalid screenshot path"}, status=400)
        p = Path(raw).resolve()
        if p.parent != Path("/tmp").resolve() or not re.fullmatch(
            r"[A-Za-z0-9._-]+_(?:challenge|captcha|verify)[A-Za-z0-9._-]*\.png", p.name
        ):
            return web.json_response({"ok": False, "error": "screenshot path not allowed"}, status=403)
        if not p.is_file():
            return web.json_response({"ok": False, "error": "screenshot not found"}, status=404)
        return web.Response(body=p.read_bytes(), content_type="image/png", headers={"Cache-Control": "no-store"})

    async def handle_remote_desktop_start_display(self, _request: web.Request) -> web.Response:
        return web.json_response(await self._run_desktop(pools.ensure_recovery_display))

    async def handle_remote_desktop_snapshot(self, request: web.Request) -> web.Response:
        target = str(request.query.get("target") or "recovery")
        quality = int(request.query.get("quality") or 68)
        try:
            scale = float(request.query.get("scale") or 1.0)
        except Exception:
            scale = 1.0
        try:
            frame = await self._run_stream_frame(
                pools.capture_remote_frame, self.root, target, quality=quality, scale=scale
            )
        except (ValueError, RuntimeError) as exc:
            err_s = str(exc)
            if target.strip().lower().startswith("vdesk:") or "令牌不匹配" in err_s or "虚拟桌面会话已结束" in err_s:
                return web.json_response(
                    {"ok": False, "target": target, "lease_expired": True, "error": err_s},
                    status=409,
                )
            raise
        snap_headers = {
            "Content-Type": "image/jpeg",
            "Cache-Control": "no-store",
            "X-Desktop-Width": str(frame["width"]),
            "X-Desktop-Height": str(frame["height"]),
            "X-Device-Width": str(frame["device_width"]),
            "X-Device-Height": str(frame["device_height"]),
            "X-Desktop-Target": str(frame.get("target") or target),
        }
        if frame.get("display"):
            snap_headers["X-Desktop-Display"] = str(frame["display"])
        if frame.get("stream_backend"):
            snap_headers["X-Stream-Backend"] = str(frame["stream_backend"])
        return web.Response(body=frame["jpeg"], headers=snap_headers)

    async def handle_pool_account_open(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        acct = request.match_info["acct"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            if pool == "social-mobile":
                res = await asyncio.to_thread(pools.open_pool_account_on_desktop, self.root, pool, acct, body)
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("pool:")
                return web.json_response(res)
            raw_only = bool(body.get("raw_only"))
            if not raw_only and not body.get("force_reopen"):
                active_f = login_flow.find_active_flow_for_account(pool, acct)
                if active_f is not None:
                    await self._run_desktop(
                        pools._focus_pid_x11_window,
                        str(active_f.get("display") or pools.RECOVERY_DISPLAY),
                        int(active_f.get("pid") or 0),
                        profile_dir=active_f.get("profile_dir"),
                    )
                    reused_sess = None
                    sid_af = str(active_f.get("session_id") or "")
                    if sid_af:
                        with pools._OPEN_DESKTOP_LOCK:
                            raw_s = pools._OPEN_DESKTOP_SESSIONS.get(sid_af)
                        if raw_s is not None:
                            reused_sess = await self._run_desktop(pools._public_open_session, raw_s, True)
                    return web.json_response({
                        "ok": True,
                        "attached": True,
                        "reused": True,
                        "target": active_f.get("target") or "recovery",
                        "flow": active_f,
                        "session": reused_sess,
                    })
                reused = await self._run_desktop(
                    pools.find_reusable_open_desktop_session,
                    self.root,
                    pool,
                    acct,
                    require_verified=False,
                    requested_url=str(body.get("url") or ""),
                )
                if reused is not None:
                    fid = str((reused.get("session") or {}).get("login_flow_id") or "")
                    if fid:
                        try:
                            reused["flow"] = (login_flow.get_login_flow(fid) or {}).get("flow")
                        except Exception:
                            pass
                    return web.json_response(reused)
            default_plat = "google_account" if pool == "antigravity" else ("colab" if pool == "google-media" else pool)
            platform = str(body.get("platform") or default_plat).strip().lower()
            if not raw_only and platform in login_flow.PLATFORM_ADAPTERS:
                flow_payload = {**body, "pool": pool, "account": acct, "platform": platform, "keep_open": True}
                res = await self._run_desktop(
                    login_flow.start_login_flow,
                    self.root,
                    flow_payload,
                    pools_mod=pools,
                    on_state_change=self._invalidate_pool_caches,
                )
            else:
                res = await self._run_desktop(pools.open_pool_account_on_desktop, self.root, pool, acct, body)
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_email_open_desktop(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await self._run_desktop(pools.open_email_on_desktop, self.root, body)
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except FileNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_remote_desktop_sessions(self, _request: web.Request) -> web.Response:
        res = await self._run_desktop(pools.list_open_desktop_sessions, self.root)
        if isinstance(res, dict) and res.get("state_changed"):
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_remote_desktop_session_action(self, request: web.Request) -> web.Response:
        sid = request.match_info["session_id"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await self._run_desktop(pools.action_open_desktop_session, self.root, sid, body)
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("pool:")
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    def _invalidate_pool_caches(self, pool: str = "") -> None:
        self.mark_cache_stale("overview")
        self.mark_cache_stale("pools:")
        self.mark_cache_stale("free_plugins")
        self.mark_cache_stale("platform_plugins")
        if pool:
            self.invalidate_read_cache(f"pool:{pool}")
        else:
            self.mark_cache_stale("pool:")

    async def handle_remote_desktop_login_flow_start(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await self._run_desktop(
                login_flow.start_login_flow,
                self.root,
                body,
                pools_mod=pools,
                on_state_change=self._invalidate_pool_caches,
            )
            self._invalidate_pool_caches()
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except RuntimeError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=409)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_remote_desktop_login_flows(self, _request: web.Request) -> web.Response:
        return web.json_response(login_flow.list_login_flows())

    async def handle_remote_desktop_login_flows_clear_finished(self, _request: web.Request) -> web.Response:
        return web.json_response(login_flow.clear_finished_login_flows())

    async def handle_remote_desktop_login_flow_get(self, request: web.Request) -> web.Response:
        fid = request.match_info["flow_id"]
        try:
            return web.json_response(login_flow.get_login_flow(fid))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_remote_desktop_login_flow_action(self, request: web.Request) -> web.Response:
        fid = request.match_info["flow_id"]
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await self._run_desktop(login_flow.action_login_flow, self.root, fid, body, pools_mod=pools)
            self._invalidate_pool_caches()
            return web.json_response(res)
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_remote_desktop_phone_qr(self, request: web.Request) -> web.Response:
        import phone_qr_scanner as _qr  # type: ignore

        target = ""
        mode = "auto"
        qr_payload = ""
        filename = "qr.png"
        image_bytes = b""

        ctype = str(request.content_type or "").lower()
        if ctype.startswith("multipart/"):
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                name = str(part.name or "").strip()
                if name == "file":
                    filename = str(part.filename or filename)
                    chunks: list[bytes] = []
                    total = 0
                    while True:
                        ch = await part.read_chunk(65536)
                        if not ch:
                            break
                        total += len(ch)
                        if total > _qr.MAX_QR_IMAGE_BYTES:
                            return web.json_response({"ok": False, "error": "图片过大（最大支持 12 MB）"}, status=413)
                        chunks.append(ch)
                    image_bytes = b"".join(chunks)
                elif name == "target":
                    target = (await part.text()).strip()
                elif name == "mode":
                    mode = (await part.text()).strip() or "auto"
                elif name == "qr_payload":
                    qr_payload = (await part.text()).strip()
        else:
            body = await request.json() if request.can_read_body else {}
            body = body if isinstance(body, dict) else {}
            target = str(body.get("target") or "").strip()
            mode = str(body.get("mode") or "auto").strip()
            qr_payload = str(body.get("qr_payload") or "").strip()
            filename = str(body.get("filename") or filename)
            raw_b64 = str(body.get("image_base64") or body.get("image_data_url") or "")
            if raw_b64:
                try:
                    image_bytes = _qr._strip_data_url(raw_b64)
                except Exception:
                    return web.json_response({"ok": False, "error": "二维码图片 Base64 数据无效"}, status=400)

        if not target:
            return web.json_response({"ok": False, "error": "缺少目标手机 target"}, status=400)
        try:
            res = await asyncio.to_thread(
                _qr.handle_phone_qr_request,
                self.root,
                target=target,
                image_bytes=image_bytes,
                filename=filename,
                mode=mode,
                qr_payload=qr_payload,
            )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def handle_remote_desktop_input(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target = str(body.get("target") or "recovery")
        event = body.get("event") if isinstance(body.get("event"), dict) else body
        try:
            res_inp = await self._run_stream_input(pools.dispatch_remote_input, self.root, target, event)
        except (ValueError, RuntimeError) as exc:
            err_s = str(exc)
            if target.strip().lower().startswith("vdesk:") or "令牌不匹配" in err_s or "虚拟桌面会话已结束" in err_s:
                return web.json_response(
                    {"ok": False, "target": target, "lease_expired": True, "error": err_s},
                    status=409,
                )
            raise
        login_flow.touch_flows_for_target(target)
        return web.json_response(res_inp)

    async def handle_remote_desktop_freefall_get(self, request: web.Request) -> web.Response:
        target = str(request.query.get("target") or "").strip()
        job_id = str(request.query.get("job_id") or "").strip()
        res = await asyncio.to_thread(pools.get_remote_desktop_freefall_status, target=target, job_id=job_id)
        status_code = 404 if (job_id and not res.get("ok")) else 200
        return web.json_response(res, status=status_code)

    async def handle_remote_desktop_freefall_post(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        target = str(body.get("target") or "recovery").strip()
        try:
            res = await asyncio.to_thread(pools.run_remote_desktop_freefall, self.root, target, body)
        except (ValueError, RuntimeError) as exc:
            err_s = str(exc)
            if target.lower().startswith("vdesk:") or "令牌不匹配" in err_s or "虚拟桌面会话已结束" in err_s:
                return web.json_response(
                    {"ok": False, "target": target, "lease_expired": True, "error": err_s},
                    status=409,
                )
            return web.json_response({"ok": False, "target": target, "error": err_s}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "target": target, "error": str(exc)}, status=500)
        login_flow.touch_flows_for_target(target)
        return web.json_response(res)

    async def handle_remote_desktop_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)
        self._active_remote_ws.add(ws)
        raw_init_target = str(request.query.get("target") or "recovery").strip()
        init_error = ""
        try:
            init_target = pools._normalize_remote_target(raw_init_target)
            if init_target.startswith("vdesk:"):
                pools._resolve_x11_target_display(init_target, require_active_lease=True)
        except (ValueError, RuntimeError) as exc:
            init_target = ""
            init_error = str(exc)
        try:
            init_scale = max(0.5, min(float(request.query.get("scale") or 1.0), 1.0))
        except Exception:
            init_scale = 1.0
        state: dict[str, Any] = {
            "target": init_target,
            "paused": bool(init_error),
            "quality": max(35, min(int(request.query.get("quality") or 68), 92)),
            "scale": init_scale,
            "force_keyframe": True,
            "sent_seq": 0,
            "ack_seq": 0,
            "client_acks": False,
        }
        wake_evt = asyncio.Event()
        ack_evt = asyncio.Event()
        wake_evt.set()
        ack_evt.set()
        if init_error:
            await ws.send_json({
                "type": "error",
                "code": "lease_invalid",
                "target": raw_init_target,
                "error": init_error,
            })

        async def _sender() -> None:
            last_raw_hash = ""
            last_digest = b""
            last_meta: tuple[Any, ...] | None = None
            idle_streak = 0
            last_keepalive_ts = time.monotonic()
            while not ws.closed:
                if state["paused"]:
                    try:
                        await asyncio.wait_for(wake_evt.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
                    wake_evt.clear()
                    continue
                if state["client_acks"] and (state["sent_seq"] - state["ack_seq"]) >= 2:
                    ack_evt.clear()
                    if (state["sent_seq"] - state["ack_seq"]) >= 2:
                        try:
                            await asyncio.wait_for(ack_evt.wait(), timeout=0.14)
                        except asyncio.TimeoutError:
                            pass
                cur_target = state["target"]
                if not cur_target:
                    state["paused"] = True
                    continue
                prev_hash = "" if state["force_keyframe"] else last_raw_hash
                try:
                    frame = await self._run_stream_frame(
                        pools.capture_remote_frame,
                        self.root,
                        cur_target,
                        quality=state["quality"],
                        scale=state["scale"],
                        prev_hash=prev_hash,
                    )
                    state["force_keyframe"] = False
                    stream_backend = str(frame.get("stream_backend") or "")
                    meta_key = (
                        cur_target,
                        frame["width"],
                        frame["height"],
                        frame["device_width"],
                        frame["device_height"],
                        stream_backend,
                    )
                    if meta_key != last_meta:
                        meta_msg: dict[str, Any] = {
                            "type": "meta",
                            "target": cur_target,
                            "width": frame["width"],
                            "height": frame["height"],
                            "device_width": frame["device_width"],
                            "device_height": frame["device_height"],
                            "seq": state["sent_seq"],
                        }
                        if stream_backend:
                            meta_msg["stream_backend"] = stream_backend
                            meta_msg["fps"] = float(frame.get("fps") or 0.0)
                        if frame.get("display"):
                            meta_msg["display"] = str(frame.get("display"))
                        if frame.get("vdesk_owner"):
                            meta_msg["vdesk_owner"] = frame.get("vdesk_owner")
                        if frame.get("scrcpy_error"):
                            meta_msg["scrcpy_error"] = str(frame.get("scrcpy_error"))
                        await ws.send_json(meta_msg)
                        last_meta = meta_key

                    raw_h = str(frame.get("raw_hash") or "")
                    if frame.get("unchanged") and prev_hash != "":
                        idle_streak = min(idle_streak + 1, 8)
                        now_m = time.monotonic()
                        if (now_m - last_keepalive_ts) >= 2.0 and not ws.closed:
                            await ws.send_json({"type": "keepalive", "ts": int(time.time() * 1000), "seq": state["sent_seq"]})
                            last_keepalive_ts = now_m
                    else:
                        jpeg = frame.get("jpeg") or b""
                        if jpeg:
                            digest = b"" if raw_h else hashlib.md5(jpeg).digest()
                            if raw_h or digest != last_digest or prev_hash == "":
                                await ws.send_bytes(jpeg)
                                state["sent_seq"] += 1
                                last_digest = digest
                                last_raw_hash = raw_h
                                idle_streak = 0
                                last_keepalive_ts = time.monotonic()
                            else:
                                idle_streak = min(idle_streak + 1, 8)
                        else:
                            idle_streak = min(idle_streak + 1, 8)
                except Exception as exc:
                    if not ws.closed:
                        err_s = str(exc)
                        is_lease_err = cur_target.startswith("vdesk:") and (
                            "令牌不匹配" in err_s or "虚拟桌面会话已结束" in err_s or "Invalid virtual desktop" in err_s
                        )
                        payload_err = {"type": "error", "target": cur_target, "error": err_s}
                        if is_lease_err:
                            payload_err["code"] = "lease_invalid"
                            state["paused"] = True
                            state["target"] = ""
                        await ws.send_json(payload_err)
                        await asyncio.sleep(1.0)
                        continue

                if cur_target == "emulator" or cur_target.startswith("emulator:"):
                    interval = 0.16 if idle_streak == 0 else 0.36
                elif cur_target.startswith("phone:"):
                    if frame.get("stream_backend") == "scrcpy":
                        interval = 0.028 if idle_streak == 0 else (0.05 if idle_streak <= 3 else 0.11)
                    else:
                        interval = 0.18 if idle_streak == 0 else 0.35
                elif cur_target.startswith("bot:thinkbook:"):
                    interval = 0.045 if idle_streak == 0 else (0.08 if idle_streak <= 3 else 0.16)
                else:
                    if idle_streak == 0:
                        interval = 0.032
                    elif idle_streak <= 2:
                        interval = 0.055
                    elif idle_streak <= 5:
                        interval = 0.09
                    else:
                        interval = 0.15
                try:
                    await asyncio.wait_for(wake_evt.wait(), timeout=interval)
                    wake_evt.clear()
                    idle_streak = 0
                except asyncio.TimeoutError:
                    pass

        latest_move: dict[str, Any] = {"event": None}
        move_evt = asyncio.Event()

        async def _mover() -> None:
            while not ws.closed:
                await move_evt.wait()
                move_evt.clear()
                ev_item = latest_move["event"]
                latest_move["event"] = None
                if not ev_item:
                    continue
                ev_tgt = ev_item.get("target") if isinstance(ev_item, dict) else ""
                ev = ev_item.get("event") if isinstance(ev_item, dict) else None
                if ev is None or not ev_tgt or ev_tgt != state["target"]:
                    continue
                try:
                    await self._run_stream_input(pools.dispatch_remote_input, self.root, ev_tgt, ev)
                    wake_evt.set()
                except Exception:
                    pass

        async def _receiver() -> None:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                mtype = str(data.get("type") or "").strip().lower()
                if mtype == "switch_target":
                    latest_move["event"] = None
                    raw_nt = str(data.get("target") or "").strip()
                    try:
                        nt = pools._normalize_remote_target(raw_nt)
                        if nt.startswith("vdesk:"):
                            pools._resolve_x11_target_display(nt, require_active_lease=True)
                    except (ValueError, RuntimeError) as exc:
                        state["target"] = ""
                        state["paused"] = True
                        if not ws.closed:
                            await ws.send_json({
                                "type": "error",
                                "code": "lease_invalid",
                                "target": raw_nt,
                                "error": str(exc),
                            })
                        continue
                    state["target"] = nt
                    state["paused"] = False
                    state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "set_options":
                    if "quality" in data:
                        state["quality"] = max(35, min(int(data.get("quality") or 68), 92))
                    if "scale" in data:
                        state["scale"] = max(0.5, min(float(data.get("scale") or 1.0), 1.0))
                    state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "pause":
                    state["paused"] = bool(data.get("paused", True))
                    if not state["paused"]:
                        state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "frame_ack":
                    state["client_acks"] = True
                    if "seq" in data and data.get("seq") is not None:
                        state["ack_seq"] = max(state["ack_seq"], min(state["sent_seq"], int(data["seq"])))
                    else:
                        state["ack_seq"] = min(state["sent_seq"], state["ack_seq"] + 1)
                    ack_evt.set()
                elif mtype == "refresh":
                    state["force_keyframe"] = True
                    wake_evt.set()
                elif mtype == "mousemove":
                    ev_tgt_m = str(data.get("target") or "").strip().lower()
                    if not state["target"] or (ev_tgt_m and ev_tgt_m != state["target"]):
                        continue
                    login_flow.touch_flows_for_target(state["target"])
                    latest_move["event"] = {"target": state["target"], "event": data}
                    move_evt.set()
                else:
                    latest_move["event"] = None
                    ev_tgt_in = str(data.get("target") or "").strip().lower()
                    if not state["target"]:
                        if not ws.closed:
                            await ws.send_json({
                                "type": "input_error",
                                "code": "lease_invalid",
                                "error": "虚拟桌面会话已结束或未绑定目标，已拦截输入",
                            })
                        continue
                    if ev_tgt_in and ev_tgt_in != state["target"]:
                        if not ws.closed:
                            await ws.send_json({
                                "type": "input_error",
                                "code": "target_mismatch",
                                "target": state["target"],
                                "error": f"目标桌面已切换 ({ev_tgt_in} != {state['target']})，已拦截串台输入",
                            })
                        continue
                    login_flow.touch_flows_for_target(state["target"])
                    try:
                        res_in = await self._run_stream_input(pools.dispatch_remote_input, self.root, state["target"], data)
                        wake_evt.set()
                        if isinstance(res_in, dict) and res_in.get("ok") is False and not ws.closed:
                            await ws.send_json({
                                "type": "input_error",
                                "error": str(res_in.get("error") or res_in.get("output") or f"{state['target']} 输入失败"),
                            })
                        elif (
                            isinstance(res_in, dict)
                            and res_in.get("ok")
                            and mtype in ("type", "paste_text", "type_exact", "key", "focus_window", "switch_ascii_ime")
                            and not ws.closed
                        ):
                            await ws.send_json({
                                "type": "input_ack",
                                "action": str(res_in.get("action") or mtype),
                                "fast": str(res_in.get("fast") or ""),
                                "chars": int(res_in.get("chars") or 0),
                                "combo": str(res_in.get("combo") or ""),
                                "ime_engine": str(res_in.get("ime_engine") or ""),
                                "active_window": res_in.get("active_window"),
                            })
                    except Exception as exc:
                        if not ws.closed:
                            await ws.send_json({"type": "input_error", "error": str(exc)})

        send_task = asyncio.create_task(_sender())
        recv_task = asyncio.create_task(_receiver())
        move_task = asyncio.create_task(_mover())
        try:
            done, pending = await asyncio.wait([send_task, recv_task, move_task], return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if not t.cancelled():
                    _ = t.exception()
        finally:
            self._active_remote_ws.discard(ws)
            for t in (send_task, recv_task, move_task):
                if not t.done():
                    t.cancel()
            if not ws.closed:
                await ws.close()
        return ws

    async def handle_dsh(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(ops.read_dsh_base, self.root))

    async def handle_dsh_marketplace(self, request: web.Request) -> web.Response:
        force = request.query.get("force", "").lower() in {"1", "true", "yes"}
        return web.json_response(await asyncio.to_thread(ops.read_dsh_marketplace, self.root, force))

    async def handle_dsh_mcp_install(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        return web.json_response(await ops.install_dsh_mcp(self.root, body or {}))

    async def handle_dsh_mcp_uninstall(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        return web.json_response(await ops.uninstall_dsh_mcp(self.root, name))

    async def handle_dsh_plan(self, request: web.Request) -> web.Response:
        """Dry-run: return the exact config delta + commands, without touching anything."""
        body = await request.json() if request.can_read_body else {}
        return web.json_response(await asyncio.to_thread(ops.plan_dsh_mcp, self.root, body or {}))

    async def handle_bridge_unbind(self, request: web.Request) -> web.Response:
        provider = request.match_info["provider"]
        body = await request.json()
        channel = str(body.get("channel") or "").strip()
        return web.json_response(pools.unbind_mcp_channel(self.root, provider, channel))

    async def handle_bridge_bind(self, request: web.Request) -> web.Response:
        provider = request.match_info["provider"]
        body = await request.json()
        channel = str(body.get("channel") or "").strip()
        account = str(body.get("account") or "").strip()
        conv_url = str(body.get("conv_url") or "").strip()
        return web.json_response(pools.bind_mcp_channel(self.root, provider, channel, account, conv_url=conv_url))

    async def handle_google_sync_from_gemini(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        overwrite = bool((body or {}).get("overwrite", False))
        return web.json_response(await asyncio.to_thread(pools.sync_google_web_from_gemini, self.root, overwrite=overwrite))

    async def handle_chatgpt_web_sync_from_emails(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        clone_profiles = bool((body or {}).get("clone_profiles", True))
        return web.json_response(await asyncio.to_thread(pools.sync_pool_from_gmails, self.root, "chatgpt-web", clone_profiles=clone_profiles))

    async def handle_pool_cleanup_shells(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        target_pools = ("gmail", "gemini-web", "google-web", "google-media", "chatgpt-web", "deepseek-web") if pool == "all" else (pool,)
        clean_res = await asyncio.to_thread(email_dir.gsv.quarantine_anonymous_shells, self.root, pools=target_pools)
        sync_res = {}
        if pool in pools.GMAIL_SYNC_WEB_POOLS:
            sync_res = await asyncio.to_thread(pools.sync_pool_from_gmails, self.root, pool, clone_profiles=True)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response({"ok": True, "cleanup": clean_res, "sync": sync_res})

    async def handle_pool_sync_from_emails(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool not in pools.GMAIL_SYNC_WEB_POOLS:
            return web.json_response(
                {"ok": False, "error": f"pool '{pool}' does not support Gmail directory sync"},
                status=400,
            )
        body = await request.json() if request.can_read_body else {}
        clone_profiles = bool((body or {}).get("clone_profiles", True))
        res = await asyncio.to_thread(pools.sync_pool_from_gmails, self.root, pool, clone_profiles=clone_profiles)
        self.invalidate_read_cache("overview")
        self.invalidate_read_cache("pool:")
        return web.json_response(res)

    async def handle_pool_import_sealed_gmails_start(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool not in pools.POOL_ORDER:
            return web.json_response({"ok": False, "error": f"unknown pool '{pool}'"}, status=400)
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        if body.get("async_job", True):
            return web.json_response(await asyncio.to_thread(pools.start_import_sealed_gmails_job, self.root, pool, body))
        return web.json_response(
            await asyncio.to_thread(
                pools.import_sealed_gmails_to_pool,
                self.root,
                pool,
                only_sealed=bool(body.get("only_sealed", True)),
                include_staged=bool(body.get("include_staged", True)),
                accounts=body.get("accounts") if isinstance(body.get("accounts"), list) else ([body["account"]] if body.get("account") else None),
                emails=body.get("emails") if isinstance(body.get("emails"), list) else ([body["email"]] if body.get("email") else None),
                auto_login_gmail=bool(body.get("auto_login_gmail", True)),
                verify_online=bool(body.get("verify_online", True)),
                force_relogin=bool(body.get("force_relogin", False)),
            )
        )

    async def handle_pool_import_sealed_gmails_handoff_action(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(pools.execute_import_sealed_gmails_handoff_action, job_id, body)
            kind_s = str(body.get("kind") or "").strip().lower()
            if kind_s in ("ban_and_next", "skip_and_next", "complete") or res.get("provider_banned") or res.get("completed"):
                self.invalidate_read_cache("overview")
                self.invalidate_read_cache("pool:")
                self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_pool_provider_ban(self, request: web.Request) -> web.Response:
        pool = request.match_info["pool"]
        if pool not in pools.POOL_ORDER:
            return web.json_response({"ok": False, "error": f"unknown pool '{pool}'"}, status=400)
        body = (await request.json()) if request.can_read_body else {}
        body = body if isinstance(body, dict) else {}
        try:
            res = await asyncio.to_thread(
                pools.set_provider_ban,
                self.root,
                pool,
                email=str(body.get("email") or ""),
                slot=str(body.get("account") or body.get("slot") or ""),
                banned=bool(body.get("banned", True)),
                reason=str(body.get("reason") or ""),
                source=str(body.get("source") or "ui_manual"),
            )
            self.invalidate_read_cache("overview")
            self.invalidate_read_cache("pool:")
            self.invalidate_read_cache("emails:")
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def handle_pool_import_sealed_gmails_active(self, request: web.Request) -> web.Response:
        pool = str(request.match_info.get("pool") or "").strip()
        return web.json_response(await asyncio.to_thread(pools.list_active_import_sealed_gmails_jobs, pool))

    async def handle_pool_import_sealed_gmails_status(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(pools.get_import_sealed_gmails_job, job_id))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_pool_import_sealed_gmails_cancel(self, request: web.Request) -> web.Response:
        job_id = request.match_info["job_id"]
        try:
            return web.json_response(await asyncio.to_thread(pools.cancel_import_sealed_gmails_job, job_id))
        except KeyError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)

    async def handle_bridges(self, request: web.Request) -> web.Response:
        force = str((request.query.get("force") if request is not None else "") or "") in ("1", "true")
        payload = await self._cached_fetch("bridges", 6.0, lambda: self._run_read(ops.read_bridges_overview, self.root), force=force)
        return web.json_response(payload)

    async def handle_orchestration(self, request: web.Request) -> web.Response:
        q = request.query.get("q") or ""
        return web.json_response(await asyncio.to_thread(ops.read_orchestration, self.root, q))

    async def handle_concurrency_cleanup(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        inc_zombies = bool((body or {}).get("include_zombies", True))
        return web.json_response(ops.cleanup_stale_locks(self.root, include_zombies=inc_zombies))

    async def handle_captain_action(self, request: web.Request) -> web.Response:
        body = await request.json()
        action = str(body.get("action") or "set")
        thread_ts = str(body.get("thread_ts") or "").strip()
        bot = str(body.get("bot") or "").strip()
        wake = bool(body.get("wake", True))
        reason = str(body.get("reason") or "webui").strip()
        return web.json_response(await ops.set_thread_captain(self.root, thread_ts, bot, action=action, wake=wake, reason=reason))

    async def handle_debate_mode(self, request: web.Request) -> web.Response:
        body = await request.json()
        thread_ts = str(body.get("thread_ts") or "").strip()
        enabled = bool(body.get("enabled", False))
        level = str(body.get("level") or "mid").strip()
        return web.json_response(await ops.set_thread_debate_mode(self.root, thread_ts, enabled, level))

    async def handle_ledger_content(self, request: web.Request) -> web.Response:
        kind = request.match_info["kind"]
        filename = request.match_info["filename"]
        return web.json_response(ops.read_ledger_content(self.root, kind, filename))

    async def handle_debate_action(self, request: web.Request) -> web.Response:
        thread_ts = request.match_info["thread_ts"]
        if not ops.THREAD_TS_RE.match(thread_ts):
            raise ValueError("Invalid thread_ts")
        body = await request.json()
        action = str(body.get("action") or "").strip()
        script = self.root / "bin/debate.py"
        if not script.is_file():
            raise FileNotFoundError("bin/debate.py")
        cmd = [sys.executable, str(script)]
        if action == "status":
            cmd.extend(["status", thread_ts])
        elif action == "signatures":
            cmd.extend(["signatures", thread_ts])
        elif action == "focus":
            text = str(body.get("text") or "").strip()
            if not text:
                raise ValueError("focus text required")
            cmd.extend(["focus", thread_ts, text[:300]])
        elif action == "sideline":
            num = str(int(body.get("issue_id")))
            reason = str(body.get("reason") or "off-main").strip()[:200]
            ev = str(body.get("evidence") or "manual UI dismiss").strip()[:200]
            cmd.extend(["sideline", thread_ts, num, reason, "--evidence", ev])
        elif action == "rule":
            num = str(int(body.get("issue_id")))
            ruling = str(body.get("ruling") or "").strip()[:300]
            ev = str(body.get("evidence") or "").strip()[:300]
            if not ruling or not ev:
                raise ValueError("ruling and evidence required")
            cmd.extend(["rule", thread_ts, num, ruling, "--evidence", ev])
        else:
            raise ValueError("Unsupported debate action")
        env = os.environ.copy()
        env["OPENAB_HOME"] = str(self.root)
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(self.root), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        return web.json_response({"ok": proc.returncode == 0, "output": out.decode("utf-8", errors="replace").strip()})

    async def handle_rules(self, request: web.Request) -> web.Response:
        doc_id = request.query.get("doc") or ""
        return web.json_response(ops.read_rules_index(self.root, doc_id=doc_id))

    async def handle_logs(self, request: web.Request) -> web.Response:
        source = request.query.get("source") or "unit:aigroupchat-agy.service"
        lines = int(request.query.get("lines") or 120)
        q = request.query.get("q") or ""
        res = await ops.read_logs(self.root, source, lines=lines, query=q)
        res["sources"] = {
            "units": [s["unit"] for s in ops.ALLOWED_SERVICES],
            "files": sorted(ops.LOG_SOURCES.keys()),
        }
        return web.json_response(res)

    async def handle_spa_index(self, _request: web.Request) -> web.Response:
        idx = self.static_dir / "index.html"
        if not idx.is_file():
            return web.Response(
                text="<h1>AI Group Chat Console</h1><p>Frontend bundle not built yet (`frontend/dist/index.html`).</p>",
                content_type="text/html",
            )
        return web.FileResponse(idx, headers={"Cache-Control": "no-store"})

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[self.gzip_middleware, self.auth_middleware], client_max_size=36 * 1024 * 1024)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        app.router.add_get("/health", self.handle_health)
        app.router.add_get("/api/auth/session", self.handle_session)
        app.router.add_post("/api/auth/login", self.handle_login)
        app.router.add_post("/api/auth/logout", self.handle_logout)

        app.router.add_get("/api/bootstrap/status", self.handle_bootstrap_status)
        app.router.add_get("/api/bootstrap/companion.tar.gz", self.handle_bootstrap_companion_tar)
        app.router.add_get("/api/bootstrap/companion.sh", self.handle_bootstrap_companion_sh)
        app.router.add_get("/api/bootstrap/companion.ps1", self.handle_bootstrap_companion_ps1)
        app.router.add_get("/api/bootstrap/browser-bridge-extension.zip", self.handle_bootstrap_browser_bridge_zip)
        app.router.add_get("/api/local-host/status", self.handle_local_host_status)
        app.router.add_post("/api/local-host/bootstrap-companion", self.handle_local_host_bootstrap_companion)
        app.router.add_post("/api/local-host/extract-chrome-cookies", self.handle_local_host_extract_cookies)
        app.router.add_post("/api/local-host/batch-extract-google-chrome", self.handle_local_host_batch_extract_google)
        app.router.add_post("/api/local-host/launch-web-login", self.handle_local_host_launch_web_login)
        app.router.add_get("/api/local-host/web-login-status/{job_id}", self.handle_local_host_web_login_status)
        app.router.add_post("/api/local-host/web-login-capture/{job_id}", self.handle_local_host_web_login_capture)
        app.router.add_post("/api/local-host/web-login-cancel/{job_id}", self.handle_local_host_web_login_cancel)
        app.router.add_post("/api/local-host/exec", self.handle_local_host_exec)
        app.router.add_post("/api/local-host/fs/list", self.handle_local_host_fs_list)
        app.router.add_post("/api/local-host/fs/read", self.handle_local_host_fs_read)
        app.router.add_post("/api/local-host/fs/write", self.handle_local_host_fs_write)
        app.router.add_get("/api/overview", self.handle_overview)
        app.router.add_get("/api/network", self.handle_network_overview)
        app.router.add_post("/api/network/netcheck", self.handle_network_netcheck)
        app.router.add_post("/api/network/ping", self.handle_network_ping)
        app.router.add_post("/api/network/provider/select", self.handle_network_provider_select)
        app.router.add_post("/api/network/provider/daemon", self.handle_network_provider_daemon)
        app.router.add_post("/api/network/easytier/deploy-peer", self.handle_network_easytier_deploy_peer)
        app.router.add_post("/api/network/peers/profile", self.handle_network_peer_profile)
        app.router.add_get("/api/network/join-script", self.handle_network_join_script)
        app.router.add_post("/api/network/plugins/install", self.handle_network_plugin_install)
        app.router.add_get("/api/network/plugins/jobs/{job_id}", self.handle_network_plugin_job_status)
        app.router.add_post("/api/network/plugins/register", self.handle_network_plugin_register)
        app.router.add_delete("/api/network/plugins/{provider_id}", self.handle_network_plugin_uninstall)
        app.router.add_get("/api/video-bases", self.handle_video_bases)
        app.router.add_post("/api/video-bases/probe-nodes", self.handle_video_bases_probe_nodes)
        app.router.add_post("/api/video-bases/probe-accounts", self.handle_video_bases_probe_accounts)
        app.router.add_get("/api/video-bases/probe-accounts/{job_id}", self.handle_video_bases_probe_account_status)
        app.router.add_post("/api/video-bases/account/update", self.handle_video_bases_account_update)
        app.router.add_post("/api/video-bases/platform/switch", self.handle_video_bases_platform_switch)
        app.router.add_post("/api/video-bases/free-instance/upsert", self.handle_video_bases_free_instance_upsert)
        app.router.add_get("/api/creative/sessions", self.handle_creative_sessions_list)
        app.router.add_post("/api/creative/sessions", self.handle_creative_session_create)
        app.router.add_get("/api/creative/sessions/{session_id}", self.handle_creative_session_detail)
        app.router.add_patch("/api/creative/sessions/{session_id}", self.handle_creative_session_patch)
        app.router.add_delete("/api/creative/sessions/{session_id}", self.handle_creative_session_delete)
        app.router.add_post("/api/creative/upload", self.handle_creative_upload)
        app.router.add_get("/api/creative/assets/{asset_id}", self.handle_creative_asset_serve)
        app.router.add_post("/api/creative/chat", self.handle_creative_chat)
        app.router.add_get("/api/creative/jobs/{job_id}", self.handle_creative_job_status)
        app.router.add_post("/api/creative/jobs/{job_id}/cancel", self.handle_creative_job_cancel)
        app.router.add_post("/api/creative/jobs/{job_id}/retry", self.handle_creative_job_retry)
        app.router.add_post("/api/creative/sessions/{session_id}/compose", self.handle_creative_compose)
        app.router.add_get("/api/gateway", self.handle_gateway)
        app.router.add_post("/api/gateway/quotas/refresh", self.handle_gateway_quotas_refresh)
        app.router.add_post("/api/gateway/models/refresh", self.handle_gateway_models_refresh)
        app.router.add_post("/api/gateway/routes", self.handle_gateway_routes_update)
        app.router.add_get("/api/gateway/clients/discover", self.handle_gateway_clients_discover)
        app.router.add_post("/api/gateway/clients/discover", self.handle_gateway_clients_discover)
        app.router.add_post("/api/gateway/clients/sync", self.handle_gateway_clients_sync)
        app.router.add_get("/api/services", self.handle_services)
        app.router.add_post("/api/services/{unit}/action", self.handle_service_action)
        app.router.add_get("/api/services/{unit}/logs", self.handle_service_logs)
        app.router.add_post("/api/health/bot-probe", self.handle_bot_probe)

        app.router.add_post("/api/internal/cache-stale", self.handle_internal_cache_stale)
        app.router.add_get("/api/marketplace/catalog", self.handle_mkt_catalog)
        app.router.add_get("/api/marketplace/submissions", self.handle_mkt_submissions_list)
        app.router.add_post("/api/marketplace/submissions", self.handle_mkt_submission_create)
        app.router.add_post("/api/marketplace/submissions/demo", self.handle_mkt_submission_demo)
        app.router.add_post("/api/marketplace/submissions/{submission_id}/review", self.handle_mkt_submission_review)
        app.router.add_post("/api/marketplace/orders", self.handle_mkt_order_create)
        app.router.add_post("/api/marketplace/orders/{order_id}/confirm", self.handle_mkt_order_confirm)
        app.router.add_post("/api/marketplace/plugins/{plugin_id}/install", self.handle_mkt_plugin_install)
        app.router.add_get("/api/marketplace/plugins/{plugin_id}/download", self.handle_mkt_plugin_download)
        app.router.add_get("/api/marketplace/ledger", self.handle_mkt_ledger)
        app.router.add_get("/api/marketplace/licenses", self.handle_mkt_licenses)
        app.router.add_get("/api/remote-plugins", self.handle_remote_plugins_list)
        app.router.add_post("/api/remote-plugins/{plugin_id}/install", self.handle_remote_plugin_install)
        app.router.add_post("/api/remote-plugins/{plugin_id}/uninstall", self.handle_remote_plugin_uninstall)
        app.router.add_get("/api/platform-plugins/trust-info", self.handle_platform_plugins_trust_info)
        app.router.add_post("/api/platform-plugins/verify-package", self.handle_platform_plugin_verify_package)
        app.router.add_post("/api/platform-plugins/install-package", self.handle_platform_plugin_install_package)
        app.router.add_get("/api/platform-plugins", self.handle_platform_plugins_list)
        app.router.add_post("/api/platform-plugins/{plugin_id}/install", self.handle_platform_plugin_install)
        app.router.add_post("/api/platform-plugins/{plugin_id}/uninstall", self.handle_platform_plugin_uninstall)
        app.router.add_get("/api/free-plugins", self.handle_free_plugins_list)
        app.router.add_post("/api/free-plugins/{plugin_id}/install", self.handle_free_plugin_install)
        app.router.add_post("/api/free-plugins/{plugin_id}/uninstall", self.handle_free_plugin_uninstall)
        app.router.add_post("/api/free-plugins/{plugin_id}/open-web", self.handle_free_plugin_open_web)
        app.router.add_get("/api/pools", self.handle_pools)
        app.router.add_get("/api/pools/active-targets", self.handle_pools_active_targets)
        app.router.add_get("/api/pools/android-recovery/status", self.handle_android_recovery_status)
        app.router.add_post("/api/pools/android-recovery/launch", self.handle_android_recovery_launch)
        app.router.add_post("/api/pools/android-recovery/open-verify", self.handle_android_recovery_open_verify)
        app.router.add_post("/api/pools/android-recovery/open-numberify", self.handle_android_recovery_open_numberify)
        app.router.add_post("/api/pools/android-recovery/auto-step", self.handle_android_recovery_auto_step)
        app.router.add_post("/api/pools/android-recovery/stop", self.handle_android_recovery_stop)
        app.router.add_post("/api/pools/android-recovery/import-session", self.handle_android_recovery_import_session)
        app.router.add_post("/api/pools/android-recovery/restore-session", self.handle_android_recovery_restore_session)
        app.router.add_post("/api/pools/android-recovery/capture-session", self.handle_android_recovery_capture_session)
        app.router.add_post("/api/pools/android-recovery/launch-app", self.handle_android_recovery_launch_app)
        app.router.add_get("/api/pools/qr-downgrade/status", self.handle_qr_downgrade_status)
        app.router.add_post("/api/pools/qr-downgrade/launch", self.handle_qr_downgrade_launch)
        app.router.add_get("/api/pools/qr-downgrade/automa-workflow", self.handle_qr_downgrade_automa_workflow)
        app.router.add_get("/api/pools/challenge-screenshot", self.handle_pool_challenge_screenshot)
        app.router.add_get("/api/pools/recovery-handoff/status", self.handle_recovery_handoff_status)
        app.router.add_post("/api/pools/recovery-handoff/preempt", self.handle_recovery_handoff_preempt)
        app.router.add_get("/api/pools/remote-desktop/info", self.handle_remote_desktop_info)
        app.router.add_get("/api/bot-desktops", self.handle_bot_desktops_catalog)
        app.router.add_get("/api/bot-desktops/info", self.handle_bot_desktops_info)
        app.router.add_post("/api/bot-desktops/action", self.handle_bot_desktops_action)
        app.router.add_get("/api/phones", self.handle_phones_list)
        app.router.add_get("/api/phones/discover", self.handle_phones_discover)
        app.router.add_post("/api/phones/install-tailscale", self.handle_phones_install_tailscale)
        app.router.add_post("/api/phones/pair", self.handle_phones_pair)
        app.router.add_post("/api/phones/connect", self.handle_phones_connect)
        app.router.add_post("/api/phones/{phone_id}/action", self.handle_phone_action)
        app.router.add_post("/api/pools/remote-desktop/start-display", self.handle_remote_desktop_start_display)
        app.router.add_get("/api/pools/remote-desktop/snapshot", self.handle_remote_desktop_snapshot)
        app.router.add_post("/api/pools/remote-desktop/input", self.handle_remote_desktop_input)
        app.router.add_post("/api/pools/remote-desktop/phone-qr", self.handle_remote_desktop_phone_qr)
        app.router.add_get("/api/pools/remote-desktop/freefall", self.handle_remote_desktop_freefall_get)
        app.router.add_post("/api/pools/remote-desktop/freefall", self.handle_remote_desktop_freefall_post)
        app.router.add_get("/api/pools/remote-desktop/ws", self.handle_remote_desktop_ws)
        app.router.add_get("/api/pools/remote-desktop/sessions", self.handle_remote_desktop_sessions)
        app.router.add_post("/api/pools/remote-desktop/sessions/{session_id}/action", self.handle_remote_desktop_session_action)
        app.router.add_post("/api/pools/remote-desktop/login-flow/start", self.handle_remote_desktop_login_flow_start)
        app.router.add_get("/api/pools/remote-desktop/login-flows", self.handle_remote_desktop_login_flows)
        app.router.add_post("/api/pools/remote-desktop/login-flows/clear-finished", self.handle_remote_desktop_login_flows_clear_finished)
        app.router.add_get("/api/pools/remote-desktop/login-flows/{flow_id}", self.handle_remote_desktop_login_flow_get)
        app.router.add_post("/api/pools/remote-desktop/login-flows/{flow_id}/action", self.handle_remote_desktop_login_flow_action)
        app.router.add_post("/api/pools/{pool}/account/{acct}/open", self.handle_pool_account_open)
        app.router.add_post("/api/pools/google-web/sync-from-gemini", self.handle_google_sync_from_gemini)
        app.router.add_post("/api/pools/chatgpt-web/sync-from-emails", self.handle_chatgpt_web_sync_from_emails)
        app.router.add_post("/api/pools/{pool}/sync-from-emails", self.handle_pool_sync_from_emails)
        app.router.add_post("/api/pools/{pool}/import-sealed-gmails", self.handle_pool_import_sealed_gmails_start)
        app.router.add_get("/api/pools/{pool}/import-sealed-gmails/active", self.handle_pool_import_sealed_gmails_active)
        app.router.add_get("/api/pools/{pool}/import-sealed-gmails/{job_id}", self.handle_pool_import_sealed_gmails_status)
        app.router.add_post("/api/pools/{pool}/import-sealed-gmails/{job_id}/cancel", self.handle_pool_import_sealed_gmails_cancel)
        app.router.add_post("/api/pools/{pool}/import-sealed-gmails/{job_id}/handoff-action", self.handle_pool_import_sealed_gmails_handoff_action)
        app.router.add_post("/api/pools/{pool}/provider-ban", self.handle_pool_provider_ban)
        app.router.add_post("/api/pools/{pool}/cleanup-shells", self.handle_pool_cleanup_shells)
        app.router.add_get("/api/pools/{pool}/alerts", self.handle_pool_alerts_get)
        app.router.add_post("/api/pools/{pool}/alerts/dismiss", self.handle_pool_alerts_dismiss)
        app.router.add_post("/api/pools/social-mobile/init-base", self.handle_social_mobile_init_base)
        app.router.add_post("/api/pools/social-mobile/freeze-all", self.handle_social_mobile_freeze_all)
        app.router.add_get("/api/pools/social-mobile/discover-local", self.handle_social_mobile_discover_local)
        app.router.add_post("/api/pools/social-mobile/import-local", self.handle_social_mobile_import_local)
        app.router.add_post("/api/pools/social-mobile/account/{acct}/install-app", self.handle_social_mobile_install_app)
        app.router.add_post("/api/pools/social-mobile/account/{acct}/rebind-proxy", self.handle_social_mobile_rebind_proxy)
        app.router.add_post("/api/pools/social-mobile/account/{acct}/credentials-update", self.handle_social_mobile_credentials_update)
        app.router.add_post("/api/pools/social-mobile/import-sealed-gmails", self.handle_social_mobile_import_sealed_gmails)
        app.router.add_post("/api/pools/social-mobile/account/{acct}/inject-gmail", self.handle_social_mobile_inject_gmail)
        app.router.add_get("/api/seal-targets", self.handle_seal_targets_list)
        app.router.add_get("/api/pools/x/seal-sessions", self.handle_x_seal_sessions_list)
        app.router.add_post("/api/pools/x/seal-session/start", self.handle_x_seal_session_start)
        app.router.add_post("/api/pools/x/seal-session/{session_id}/complete", self.handle_x_seal_session_complete)
        app.router.add_post("/api/pools/x/seal-session/{session_id}/cancel", self.handle_x_seal_session_cancel)
        app.router.add_post("/api/pools/x/seal-session/{session_id}/action", self.handle_x_seal_session_action)
        app.router.add_post("/api/pools/x/import-sealed-gmails", self.handle_x_import_sealed_gmails)
        app.router.add_get("/api/pools/x/discover-local", self.handle_x_discover_local)
        app.router.add_post("/api/pools/x/import-local", self.handle_x_import_local)
        app.router.add_post("/api/pools/x/account/{acct}/credentials-update", self.handle_x_credentials_update)
        app.router.add_post("/api/pools/x/account/{acct}/export-session", self.handle_x_export_session)
        app.router.add_get("/api/pools/{pool}", self.handle_pool_detail)
        app.router.add_post("/api/pools/{pool}/accounts/bulk-delete", self.handle_pool_accounts_bulk_delete)
        app.router.add_post("/api/pools/{pool}/account/{acct}/action", self.handle_pool_account_action)
        app.router.add_post("/api/pools/{pool}/account/{acct}/switch", self.handle_pool_account_switch)
        app.router.add_post("/api/pools/{pool}/settings", self.handle_pool_settings)
        app.router.add_post("/api/pools/{pool}/probe", self.handle_pool_probe)
        app.router.add_post("/api/pools/antigravity/quotas/refresh", self.handle_pool_antigravity_quotas_refresh)
        app.router.add_get("/api/pools/antigravity/quotas/refresh/{job_id}", self.handle_pool_antigravity_quotas_refresh_status)
        app.router.add_post("/api/pools/antigravity/quotas/refresh/{job_id}/cancel", self.handle_pool_antigravity_quotas_refresh_cancel)
        app.router.add_get("/api/pools/antigravity/groups", self.handle_agy_groups_get)
        app.router.add_post("/api/pools/antigravity/groups", self.handle_agy_groups_save)
        app.router.add_get("/api/pools/antigravity/recycle-bin", self.handle_agy_recycle_bin_list)
        app.router.add_post("/api/pools/antigravity/recycle-bin/{recycle_id}/restore", self.handle_agy_recycle_bin_restore)
        app.router.add_delete("/api/pools/antigravity/recycle-bin/{recycle_id}", self.handle_agy_recycle_bin_purge)
        app.router.add_get("/api/pools/antigravity/automation", self.handle_agy_automation_get)
        app.router.add_post("/api/pools/antigravity/automation", self.handle_agy_automation_save)
        app.router.add_post("/api/pools/antigravity/smart-pick", self.handle_agy_smart_pick)
        app.router.add_get("/api/pools/antigravity/auto-switch/status", self.handle_agy_auto_switch_status)
        app.router.add_post("/api/pools/antigravity/auto-switch/report", self.handle_agy_auto_switch_report)
        app.router.add_post("/api/pools/antigravity/auto-switch/check", self.handle_agy_auto_switch_check)
        app.router.add_post("/api/pools/antigravity/wakeup/run", self.handle_agy_wakeup_run)
        app.router.add_get("/api/pools/antigravity/wakeup/history", self.handle_agy_wakeup_history)
        app.router.add_get("/api/pools/antigravity/switch-history", self.handle_agy_switch_history_get)
        app.router.add_delete("/api/pools/antigravity/switch-history", self.handle_agy_switch_history_clear)
        app.router.add_get("/api/pools/antigravity/export", self.handle_agy_export)
        app.router.add_post("/api/pools/antigravity/import-batch", self.handle_agy_import_batch)
        app.router.add_post("/api/pools/{pool}/models/probe", self.handle_pool_models_probe)
        app.router.add_post("/api/pools/{pool}/account/{acct}/relogin", self.handle_pool_account_relogin)
        app.router.add_post("/api/pools/{pool}/accounts", self.handle_pool_account_add)
        app.router.add_post("/api/pools/parse-account-line", self.handle_pool_parse_account_line)
        app.router.add_get("/api/pools/{pool}/account/{acct}/quota", self.handle_pool_account_quota_get)
        app.router.add_post("/api/pools/{pool}/account/{acct}/quota", self.handle_pool_account_quota_save)
        app.router.add_post("/api/pools/{pool}/account/{acct}/test-chat", self.handle_pool_account_test_chat)
        app.router.add_delete("/api/pools/{pool}/account/{acct}", self.handle_pool_account_delete)
        app.router.add_post("/api/pools/{pool}/account/{acct}/login", self.handle_pool_account_login)
        app.router.add_get("/api/pools/{pool}/account/{acct}/credentials", self.handle_pool_account_credentials)
        app.router.add_post("/api/pools/{pool}/account/{acct}/credentials/reveal", self.handle_pool_account_credentials_reveal)
        app.router.add_post("/api/pools/{pool}/prepare-login-proxy", self.handle_pool_prepare_login_proxy)
        app.router.add_post("/api/pools/{pool}/import-session", self.handle_wb_import_session)
        app.router.add_post("/api/pools/{pool}/oauth/start", self.handle_wb_oauth_start)
        app.router.add_get("/api/pools/{pool}/oauth/latest", self.handle_wb_oauth_latest)
        app.router.add_get("/api/pools/{pool}/oauth/{session_id}", self.handle_wb_oauth_status)
        app.router.add_post("/api/pools/{pool}/oauth/{session_id}/dismiss", self.handle_wb_oauth_dismiss)
        app.router.add_post("/api/pools/{pool}/oauth/{session_id}/cancel", self.handle_wb_oauth_cancel)
        app.router.add_post("/api/pools/{pool}/credits/refresh", self.handle_wb_credits_refresh)
        app.router.add_post("/api/pools/{pool}/checkin", self.handle_wb_checkin)
        app.router.add_post("/api/pools/{pool}/checkin/config", self.handle_wb_checkin_config)
        app.router.add_post("/api/pools/{pool}/account/{acct}/desktop-checkout", self.handle_wb_desktop_checkout)
        app.router.add_get("/api/pools/{pool}/account/{acct}/desktop-bundle.tar.gz", self.handle_wb_desktop_bundle)
        app.router.add_post("/api/pools/{pool}/account/{acct}/desktop-release", self.handle_wb_desktop_release)
        app.router.add_get("/api/pools/{pool}/login-methods", self.handle_pool_login_methods)
        app.router.add_get("/api/pools/{pool}/local-login-script", self.handle_pool_local_login_script)
        app.router.add_get("/api/pools/{pool}/relogin", self.handle_pool_relogin_list)
        app.router.add_get("/api/pools/{pool}/relogin/{job_id}", self.handle_pool_relogin_status)
        app.router.add_post("/api/pools/{pool}/relogin/{job_id}/cancel", self.handle_pool_relogin_cancel)
        app.router.add_get("/api/emails", self.handle_emails_list)
        app.router.add_get("/api/emails/totp", self.handle_emails_totp)
        app.router.add_get("/api/emails/detail", self.handle_email_detail)
        app.router.add_post("/api/emails/reveal", self.handle_email_reveal)
        app.router.add_post("/api/emails/credentials", self.handle_email_credentials_save)
        app.router.add_post("/api/emails/fetch-code", self.handle_email_fetch_code)
        app.router.add_get("/api/emails/fetch-code/{job_id}", self.handle_email_fetch_code_status)
        app.router.add_get("/api/emails/gmail/keepalive-config", self.handle_gmail_keepalive_config_get)
        app.router.add_post("/api/emails/gmail/keepalive-config", self.handle_gmail_keepalive_config_save)
        app.router.add_get("/api/emails/steward/summary", self.handle_email_steward_summary)
        app.router.add_get("/api/emails/steward/investigations", self.handle_email_steward_investigations)
        app.router.add_post("/api/emails/steward/auto-heal", self.handle_email_steward_auto_heal)
        app.router.add_post("/api/emails/steward/decouple-sessions", self.handle_email_steward_decouple_sessions)
        app.router.add_post("/api/emails/steward/run", self.handle_email_steward_run)
        app.router.add_get("/api/emails/steward/status", self.handle_email_steward_status)
        app.router.add_get("/api/emails/steward/status/{job_id}", self.handle_email_steward_status)
        app.router.add_post("/api/emails/gmail/sync-profiles", self.handle_gmail_sync_profiles)
        app.router.add_post("/api/emails/gmail/keepalive", self.handle_gmail_keepalive_start)
        app.router.add_get("/api/emails/gmail/keepalive/{job_id}", self.handle_gmail_keepalive_status)
        app.router.add_post("/api/emails/open-desktop", self.handle_email_open_desktop)
        app.router.add_post("/api/emails/gmail/account-ops", self.handle_gmail_account_op_start)
        app.router.add_get("/api/emails/gmail/account-ops/{job_id}", self.handle_gmail_account_op_status)
        app.router.add_post("/api/emails/gmail/account-ops/{job_id}/input", self.handle_gmail_account_op_input)
        app.router.add_post("/api/emails/gmail/account-ops/{job_id}/cancel", self.handle_gmail_account_op_cancel)
        app.router.add_post("/api/emails/gmail/interactive-login", self.handle_gmail_interactive_start)
        app.router.add_get("/api/emails/gmail/interactive-login/{job_id}", self.handle_gmail_interactive_status)
        app.router.add_post("/api/emails/gmail/interactive-login/{job_id}/stop", self.handle_gmail_interactive_stop)
        app.router.add_post("/api/emails/gmail/import-session", self.handle_gmail_import_session)
        app.router.add_post("/api/emails/gmail/batch-import", self.handle_gmail_batch_import)
        app.router.add_post("/api/emails/gmail/seal-and-sync", self.handle_gmail_seal_and_sync)
        app.router.add_post("/api/emails/gmail/seal-phone/start", self.handle_gmail_seal_phone_start)
        app.router.add_post("/api/emails/gmail/seal-phone/complete", self.handle_gmail_seal_phone_complete)
        app.router.add_get("/api/emails/gmail/seal-phone/jobs", self.handle_gmail_seal_phone_jobs_list)
        app.router.add_get("/api/emails/gmail/seal-phone/job/{job_id}", self.handle_gmail_seal_phone_job_status)
        app.router.add_post("/api/emails/gmail/seal-phone/job/{job_id}/action", self.handle_gmail_seal_phone_job_action)
        app.router.add_post("/api/emails/gmail/seal-phone/job/{job_id}/cancel", self.handle_gmail_seal_phone_job_cancel)
        app.router.add_post("/api/emails/gmail/wake-phone", self.handle_gmail_wake_phone)
        app.router.add_post("/api/emails/gmail/seal-job", self.handle_gmail_seal_job_start)
        app.router.add_get("/api/emails/gmail/seal-job/{job_id}", self.handle_gmail_seal_job_status)
        app.router.add_post("/api/emails/gmail/seal-job/{job_id}/cancel", self.handle_gmail_seal_job_cancel)
        app.router.add_post("/api/emails/gmail/seal-job/{job_id}/handoff-action", self.handle_gmail_seal_job_handoff_action)
        app.router.add_post("/api/emails/gmail/onboard-platforms", self.handle_gmail_platform_onboard_start)
        app.router.add_get("/api/emails/gmail/onboard-platforms/{job_id}", self.handle_gmail_platform_onboard_status)
        app.router.add_post("/api/emails/gmail/onboard-platforms/{job_id}/cancel", self.handle_gmail_platform_onboard_cancel)
        app.router.add_post("/api/emails/gmail/onboard-platforms/{job_id}/handoff-action", self.handle_gmail_platform_onboard_handoff_action)
        app.router.add_get("/api/emails/gmail/onboard-status", self.handle_gmail_platform_onboard_summary)
        app.router.add_get("/api/emails/inbox/cached", self.handle_email_inbox_cached)
        app.router.add_post("/api/emails/inbox/fetch", self.handle_email_inbox_fetch)
        app.router.add_get("/api/emails/inbox/fetch/{job_id}", self.handle_email_inbox_fetch_status)
        app.router.add_post("/api/emails/message/read", self.handle_email_message_read)

        app.router.add_get("/api/bridges", self.handle_bridges)
        app.router.add_post("/api/bridges/{provider}/bind", self.handle_bridge_bind)
        app.router.add_post("/api/bridges/{provider}/unbind", self.handle_bridge_unbind)
        app.router.add_get("/api/dsh", self.handle_dsh)
        app.router.add_get("/api/dsh/marketplace", self.handle_dsh_marketplace)
        app.router.add_post("/api/dsh/mcp/plan", self.handle_dsh_plan)
        app.router.add_post("/api/dsh/mcp/install", self.handle_dsh_mcp_install)
        app.router.add_delete("/api/dsh/mcp/{name}", self.handle_dsh_mcp_uninstall)

        app.router.add_get("/api/orchestration", self.handle_orchestration)
        app.router.add_post("/api/concurrency/cleanup", self.handle_concurrency_cleanup)
        app.router.add_post("/api/captains", self.handle_captain_action)
        app.router.add_post("/api/debates/mode", self.handle_debate_mode)
        app.router.add_get("/api/ledgers/{kind}/{filename}", self.handle_ledger_content)
        app.router.add_post("/api/debates/{thread_ts}/action", self.handle_debate_action)

        app.router.add_get("/api/agent/models", self.handle_agent_models)
        app.router.add_get("/api/solo/models", self.handle_agent_models)
        app.router.add_get("/api/solo/bootstrap", self.handle_solo_bootstrap)
        app.router.add_get("/api/solo/smart-pick", self.handle_solo_smart_pick)
        app.router.add_post("/api/solo/smart-pick", self.handle_solo_smart_pick)
        app.router.add_get("/api/solo/accounts", self.handle_agent_accounts)
        app.router.add_get("/api/solo/tree", self.handle_solo_tree)
        app.router.add_get("/api/solo/messages", self.handle_solo_messages)
        app.router.add_post("/api/solo/project", self.handle_solo_project_create)
        app.router.add_post("/api/solo/session", self.handle_solo_session_create)
        app.router.add_post("/api/solo/delete", self.handle_solo_delete)
        app.router.add_post("/api/solo/chat", self.handle_solo_chat)
        app.router.add_post("/api/solo/chat/start", self.handle_solo_chat_start)
        app.router.add_get("/api/solo/chat/active", self.handle_solo_chat_active)
        app.router.add_get("/api/solo/chat/status", self.handle_solo_chat_status)
        app.router.add_post("/api/solo/chat/cancel", self.handle_solo_chat_cancel)
        app.router.add_post("/api/solo/upload", self.handle_solo_upload)
        app.router.add_get("/api/solo/uploads/{rel_path:.+}", self.handle_solo_upload_get)
        app.router.add_get("/api/solo/extensions", self.handle_solo_extensions_list)
        app.router.add_post("/api/solo/extensions", self.handle_solo_extensions_mutate)

        app.router.add_get("/api/group-chat/member-models", self.handle_group_member_models)
        app.router.add_get("/api/group-chat/rooms", self.handle_group_rooms)
        app.router.add_post("/api/group-chat/rooms", self.handle_group_room_create)
        app.router.add_get("/api/group-chat/rooms/{room_id}", self.handle_group_room_detail)
        app.router.add_patch("/api/group-chat/rooms/{room_id}", self.handle_group_room_settings)
        app.router.add_delete("/api/group-chat/rooms/{room_id}", self.handle_group_room_delete)
        app.router.add_post("/api/group-chat/rooms/{room_id}/settings", self.handle_group_room_settings)
        app.router.add_patch("/api/group-chat/rooms/{room_id}/messages/{seq}", self.handle_group_message_update)
        app.router.add_delete("/api/group-chat/rooms/{room_id}/messages/{seq}", self.handle_group_message_delete)
        app.router.add_post("/api/group-chat/rooms/{room_id}/captain", self.handle_group_room_captain)
        app.router.add_post("/api/group-chat/rooms/{room_id}/message", self.handle_group_room_message)
        app.router.add_post("/api/group-chat/rooms/{room_id}/preflight", self.handle_group_room_preflight)
        app.router.add_post("/api/group-chat/rooms/{room_id}/orchestrate", self.handle_group_room_orchestrate)
        app.router.add_post("/api/group-chat/rooms/{room_id}/retrospective", self.handle_group_room_retrospective)
        app.router.add_post("/api/group-chat/rooms/{room_id}/repair", self.handle_group_room_repair)
        app.router.add_post("/api/group-chat/rooms/{room_id}/report", self.handle_group_room_report)
        app.router.add_get("/api/group-chat/rooms/{room_id}/report-file", self.handle_group_room_report_file)
        app.router.add_get("/api/group-chat/rooms/{room_id}/artifact", self.handle_group_room_artifact)
        app.router.add_get("/api/group-chat/projects/{project_id}/context", self.handle_group_project_context)
        app.router.add_get("/api/agent/accounts", self.handle_agent_accounts)
        app.router.add_post("/api/agent/chat", self.handle_agent_chat)

        app.router.add_get("/api/rules", self.handle_rules)
        app.router.add_get("/api/logs", self.handle_logs)

        assets = self.static_dir / "assets"
        if assets.is_dir():
            app.router.add_static("/assets/", path=assets, name="assets")
        avatars_dir = self.static_dir / "avatars"
        if avatars_dir.is_dir():
            app.router.add_static("/avatars/", path=avatars_dir, name="avatars")
        market_icons = self.static_dir / "market-icons"
        if market_icons.is_dir():
            app.router.add_static("/market-icons/", path=market_icons, name="market-icons")
        brand_logos = self.static_dir / "brand-logos"
        if brand_logos.is_dir():
            app.router.add_static("/brand-logos/", path=brand_logos, name="brand-logos")
        app.router.add_get("/", self.handle_spa_index)
        app.router.add_get("/{tail:(?!api/|assets/|avatars/|market-icons/|brand-logos/|health).*}", self.handle_spa_index)

        async def _on_shutdown(_app: web.Application) -> None:
            for _ws in list(self._active_remote_ws):
                if not _ws.closed:
                    try:
                        await _ws.close()
                    except Exception:
                        pass
            self._active_remote_ws.clear()
            group_bus.cancel_repair_tasks()
            for t in list(self._group_tasks.values()) + list(self._preflight_tasks.values()) + list(self._solo_tasks.values()):
                if t and not t.done():
                    t.cancel()

        app.on_shutdown.append(_on_shutdown)
        return app


def main() -> int:
    ap = argparse.ArgumentParser(description="AI Group Chat Management Web Console")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--token", default="")
    ap.add_argument("--no-auth", action="store_true", help="Disable WebUI token authentication")
    ap.add_argument("--trust-local", action="store_true", help="Bypass token login for loopback, LAN, and Tailscale peers")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("serve")
    sub.add_parser("init-auth")
    args = ap.parse_args()

    root = Path(args.root)
    if args.cmd == "init-auth":
        p, auth = ensure_ui_auth(root, override_token=args.token)
        print(f"UI auth ready: {p} (token={auth['token']})")
        return 0

    no_auth = bool(args.no_auth or os.environ.get("AGUI_NO_AUTH", "").strip().lower() in ("1", "true", "yes"))
    trust_local = bool(args.trust_local or os.environ.get("AGUI_TRUST_LOCAL", "").strip().lower() in ("1", "true", "yes"))
    gw = AiGroupChatUiApp(root, override_token=args.token, require_auth=not no_auth, trust_local=trust_local)
    web.run_app(gw.build_app(), host=args.host, port=args.port, shutdown_timeout=2.0, print=lambda s: print(f"[agui] {s}", flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
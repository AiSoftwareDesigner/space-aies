#!/usr/bin/env python3
"""Standalone Background Scheduler Worker for AI Group Chat Control Plane (Phase 2).

Isolates heavy periodic patrols (WorkBuddy check-in, Gmail keepalive steward, group room
health check, Antigravity quota/wakeup automation) outside `ui/server.py` so the HTTP
event loop and GIL remain completely free and responsive.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import antigravity_plus as agy_plus  # noqa: E402
import email_directory as email_dir  # noqa: E402
import pools_helper as pools  # noqa: E402

BIN_DIR = UI_DIR.parent / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))
import web_group_bus as group_bus  # noqa: E402


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


class BackgroundWorker:
    def __init__(self, root: Path, ui_url: str) -> None:
        self.root = root
        self.ui_url = ui_url.rstrip("/")
        self.started_at = int(time.time())
        self.hb_path = root / "runtime" / "state" / "worker_heartbeat.json"
        self.task_status: dict[str, dict[str, Any]] = {}

    def _mark(self, name: str, status: str, detail: str = "") -> None:
        self.task_status[name] = {
            "status": status,
            "last_at": int(time.time()),
            "detail": detail[:240],
        }

    def _write_heartbeat(self) -> None:
        try:
            _atomic_write_json(self.hb_path, {
                "pid": os.getpid(),
                "started_at": self.started_at,
                "updated_at": int(time.time()),
                "ui_url": self.ui_url,
                "tasks": self.task_status,
            })
        except Exception as exc:
            print(f"[worker] heartbeat write error: {exc}", flush=True)

    def _notify_ui_cache_stale_sync(self, prefixes: list[str]) -> None:
        try:
            payload = json.dumps({"prefixes": prefixes}).encode("utf-8")
            req = urllib.request.Request(
                f"{self.ui_url}/api/internal/cache-stale",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            pass

    async def notify_stale(self, prefixes: list[str]) -> None:
        await asyncio.to_thread(self._notify_ui_cache_stale_sync, prefixes)

    async def heartbeat_loop(self) -> None:
        while True:
            self._write_heartbeat()
            await asyncio.sleep(30.0)

    async def wb_daily_scheduler_loop(self) -> None:
        cst = timezone(timedelta(hours=8))
        name = "workbuddy_daily"
        self._mark(name, "starting")
        await asyncio.sleep(10.0)
        try:
            cache = await asyncio.to_thread(pools.load_wb_credits_cache, self.root)
            if not cache.get("updated_at") or (time.time() - float(cache.get("updated_at") or 0)) > 1800:
                await asyncio.to_thread(pools.refresh_workbuddy_credits, self.root)
                await self.notify_stale(["overview", "pool:workbuddy"])
        except Exception as exc:
            print(f"[worker] initial workbuddy credits refresh failed: {exc}", flush=True)
            self._mark(name, "error", str(exc))
        while True:
            try:
                cfg = await asyncio.to_thread(pools.load_wb_checkin_config, self.root)
                hist = await asyncio.to_thread(pools.load_wb_checkin_history, self.root)
                now_cst = datetime.now(cst)
                today_str = now_cst.strftime("%Y-%m-%d")
                if cfg.get("enabled") and (now_cst.hour, now_cst.minute) >= (int(cfg["hour"]), int(cfg["minute"])) and hist.get("last_auto_date") != today_str:
                    res = await asyncio.to_thread(pools.run_workbuddy_checkin, self.root, trigger="auto")
                    msg = f"checked_in={res.get('checked_in')} inactive={res.get('activity_inactive')}"
                    print(f"[worker] workbuddy daily auto check-in ({today_str}): {msg}", flush=True)
                    self._mark(name, "ok", msg)
                    await self.notify_stale(["overview", "pool:workbuddy"])
                else:
                    cache = await asyncio.to_thread(pools.load_wb_credits_cache, self.root)
                    if (time.time() - float(cache.get("updated_at") or 0)) > 3600:
                        await asyncio.to_thread(pools.refresh_workbuddy_credits, self.root)
                        self._mark(name, "ok", "credits_refreshed")
                        await self.notify_stale(["overview", "pool:workbuddy"])
                    else:
                        self._mark(name, "idle", "cache_fresh")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[worker] workbuddy tick error: {exc}", flush=True)
                self._mark(name, "error", str(exc))
            await asyncio.sleep(60.0)

    async def group_health_scheduler_loop(self) -> None:
        name = "group_health"
        self._mark(name, "starting")
        await asyncio.sleep(15.0)
        while True:
            try:
                await group_bus.tick_scheduled_room_health(self.root)
                self._mark(name, "ok")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[worker] group health tick error: {exc}", flush=True)
                self._mark(name, "error", str(exc))
            await asyncio.sleep(25.0)

    async def gmail_keepalive_scheduler_loop(self) -> None:
        name = "gmail_keepalive"
        self._mark(name, "starting")
        await asyncio.sleep(25.0)
        while True:
            try:
                tick_res = await asyncio.to_thread(email_dir.tick_gmail_keepalive, self.root, force=False)
                if isinstance(tick_res, dict) and not tick_res.get("skipped"):
                    if any(tick_res.get(k) for k in ("synced", "harvest_imported", "harvest_local_imported", "http_promoted", "logged_in", "onboard_scheduled")):
                        await self.notify_stale(["overview", "emails:", "pool:"])
                    self._mark(name, "ok", "tick_done")
                else:
                    self._mark(name, "idle", "skipped")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[worker] gmail keepalive tick error: {exc}", flush=True)
                self._mark(name, "error", str(exc))
            await asyncio.sleep(180.0)

    async def antigravity_automation_scheduler_loop(self) -> None:
        name = "antigravity_auto"
        self._mark(name, "starting")
        await asyncio.sleep(20.0)
        while True:
            try:
                cfg = await asyncio.to_thread(agy_plus.load_automation_config, self.root)
                now = int(time.time())
                acted = False
                if cfg.get("auto_refresh_enabled"):
                    interval_sec = max(300, int(cfg.get("auto_refresh_minutes") or 30) * 60)
                    last_ref = int(cfg.get("last_auto_refresh_at") or 0)
                    if now - last_ref >= interval_sec:
                        await asyncio.to_thread(agy_plus.save_automation_config, self.root, {"last_auto_refresh_at": now})
                        scope = str(cfg.get("auto_refresh_scope") or "ok_and_cooldown")
                        await asyncio.to_thread(
                            pools.refresh_antigravity_quotas,
                            self.root,
                            scope=scope,
                            concurrency=3,
                            background=True,
                        )
                        await self.notify_stale(["pool:antigravity", "overview"])
                        self._mark(name, "ok", f"quota_patrol:{scope}")
                        acted = True

                wpol = cfg.get("wakeup_policy") if isinstance(cfg.get("wakeup_policy"), dict) else {}
                if wpol.get("enabled"):
                    now_dt = datetime.now()
                    hhmm = now_dt.strftime("%H:%M")
                    slot_key = now_dt.strftime("%Y-%m-%d %H:%M")
                    times = {str(t).strip() for t in (wpol.get("times") or []) if str(t).strip()}
                    if hhmm in times and str(wpol.get("last_slot_fired") or "") != slot_key:
                        await asyncio.to_thread(agy_plus.save_automation_config, self.root, {"wakeup_policy": {"last_slot_fired": slot_key}})
                        await asyncio.to_thread(
                            agy_plus.run_wakeup,
                            self.root,
                            trigger=f"cron:{hhmm}",
                            ensure_fresh_fn=pools._ensure_antigravity_ecs_fresh_token,
                            refresh_quota_fn=pools.refresh_antigravity_quotas,
                        )
                        await self.notify_stale(["pool:antigravity", "overview"])
                        self._mark(name, "ok", f"wakeup:{hhmm}")
                        acted = True
                if not acted:
                    self._mark(name, "idle")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[worker] antigravity automation error: {exc}", flush=True)
                self._mark(name, "error", str(exc))
            await asyncio.sleep(45.0)

    async def run(self) -> None:
        stop_ev = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_ev.set)
            except NotImplementedError:
                pass
        print(f"[worker] started pid={os.getpid()} root={self.root} ui_url={self.ui_url}", flush=True)
        self._write_heartbeat()
        tasks = [
            asyncio.create_task(self.heartbeat_loop()),
            asyncio.create_task(self.wb_daily_scheduler_loop()),
            asyncio.create_task(self.group_health_scheduler_loop()),
            asyncio.create_task(self.gmail_keepalive_scheduler_loop()),
            asyncio.create_task(self.antigravity_automation_scheduler_loop()),
        ]
        await stop_ev.wait()
        print("[worker] shutting down cleanly...", flush=True)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/home/ubuntu/ai-group-chat")
    ap.add_argument("--ui-url", default="http://127.0.0.1:8090")
    args = ap.parse_args()
    worker = BackgroundWorker(Path(args.root).resolve(), args.ui_url)
    asyncio.run(worker.run())


if __name__ == "__main__":
    main()

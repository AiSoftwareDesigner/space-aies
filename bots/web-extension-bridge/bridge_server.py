#!/usr/bin/env python3
"""Local WebSocket bridge for MV3 Web-Bot Automation Bridge.

Listens on 127.0.0.1:8792 and serves path /bridge (also accepts /).
Protocol (matches background.js):
  - Extension connects as client and waits for server→client commands.
  - Command: {"action":"inject_message","text":"...","send":true,"correlation_id":"..."}
  - Reply:   {"correlation_id":"...","result":{"ok":bool,"length":int}}

Also accepts a local control client on the same socket that can enqueue inject
commands when an extension is connected. Without an extension, inject returns
status=no_extension.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
import uuid
from typing import Any

import websockets
from websockets.asyncio.server import ServerConnection

log = logging.getLogger("bridge8792")

HOST = "127.0.0.1"
PORT = 8792
PATHS = {"/bridge", "/"}


class BridgeState:
    def __init__(self) -> None:
        self.extensions: set[ServerConnection] = set()
        self.pending: dict[str, asyncio.Future] = {}
        self.lock = asyncio.Lock()
        self.started_at = time.time()
        self.stats = {"connects": 0, "injects": 0, "replies": 0, "errors": 0}

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": "web-extension-bridge",
            "listen": f"ws://{HOST}:{PORT}/bridge",
            "extensions_connected": len(self.extensions),
            "uptime_s": round(time.time() - self.started_at, 1),
            "stats": dict(self.stats),
        }


STATE = BridgeState()


async def handle_extension(ws: ServerConnection) -> None:
    STATE.extensions.add(ws)
    STATE.stats["connects"] += 1
    log.info("extension connected peer=%s total=%d", ws.remote_address, len(STATE.extensions))
    try:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except Exception:
                STATE.stats["errors"] += 1
                continue
            cid = data.get("correlation_id")
            if cid and cid in STATE.pending:
                fut = STATE.pending.pop(cid)
                if not fut.done():
                    fut.set_result(data)
                STATE.stats["replies"] += 1
            elif data.get("action") == "ping":
                await ws.send(json.dumps({"action": "pong", "ts": time.time()}))
            elif data.get("action") == "status":
                await ws.send(json.dumps(STATE.status()))
    finally:
        STATE.extensions.discard(ws)
        log.info("extension disconnected peer=%s total=%d", ws.remote_address, len(STATE.extensions))


async def handle_control(ws: ServerConnection) -> None:
    """Local control plane: status / inject_message."""
    log.info("control connected peer=%s", ws.remote_address)
    try:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except Exception as e:
                await ws.send(json.dumps({"ok": False, "error": f"bad_json:{e}"}))
                continue
            action = data.get("action")
            if action == "status":
                await ws.send(json.dumps(STATE.status()))
                continue
            if action == "inject_message":
                result = await inject_to_extension(data)
                await ws.send(json.dumps(result))
                continue
            if action == "ping":
                await ws.send(json.dumps({"action": "pong", "ts": time.time()}))
                continue
            await ws.send(json.dumps({"ok": False, "error": f"unknown_action:{action}"}))
    finally:
        log.info("control disconnected peer=%s", ws.remote_address)


async def inject_to_extension(data: dict[str, Any]) -> dict[str, Any]:
    STATE.stats["injects"] += 1
    if not STATE.extensions:
        return {"ok": False, "status": "no_extension", "error": "no MV3 extension connected"}
    cid = data.get("correlation_id") or str(uuid.uuid4())
    payload = {
        "action": "inject_message",
        "text": data.get("text") or "",
        "send": data.get("send", True),
        "correlation_id": cid,
    }
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    STATE.pending[cid] = fut
    # fan-out to all connected extensions; first reply wins
    dead = []
    for ext in list(STATE.extensions):
        try:
            await ext.send(json.dumps(payload))
        except Exception:
            dead.append(ext)
    for d in dead:
        STATE.extensions.discard(d)
    try:
        reply = await asyncio.wait_for(fut, timeout=float(data.get("timeout", 10)))
        return {"ok": True, "status": "replied", "correlation_id": cid, "result": reply.get("result")}
    except asyncio.TimeoutError:
        STATE.pending.pop(cid, None)
        STATE.stats["errors"] += 1
        return {"ok": False, "status": "timeout", "correlation_id": cid, "error": "extension did not reply"}


async def router(ws: ServerConnection) -> None:
    path = getattr(ws, "request", None)
    req_path = "/"
    if path is not None and getattr(path, "path", None):
        req_path = path.path.split("?", 1)[0]
    # websockets v16: connection has .request.path
    if req_path not in PATHS and not req_path.startswith("/bridge"):
        await ws.close(1008, f"unsupported path {req_path}")
        return
    role = "extension"
    # First message peek is hard; use query ?role=control or default: wait briefly
    # Simpler: path /bridge = extension, /bridge/control = control
    if req_path.rstrip("/").endswith("/control") or req_path.endswith("?role=control"):
        role = "control"
    # Also treat explicit header-less first-frame control via path /control
    if "/control" in req_path:
        await handle_control(ws)
    else:
        # Dual-mode: if first message is status/inject from local, treat as control;
        # otherwise keep as extension listener. Use a short peek with wait_for.
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.05)
        except asyncio.TimeoutError:
            await handle_extension(ws)
            return
        except Exception:
            await handle_extension(ws)
            return
        try:
            data = json.loads(raw)
        except Exception:
            # not JSON — treat as extension keep-alive noise, stay extension
            await handle_extension(ws)
            return
        # Control plane: status / inject only. Extension hello ping must NOT be
        # classified as control (MV3 SW sends {action:ping, role:extension} on open).
        action = data.get("action")
        is_ext_hello = action == "ping" and data.get("role") == "extension"
        is_control = (
            action in ("status", "inject_message")
            or (action == "ping" and not is_ext_hello and data.get("role") != "extension")
        ) and "result" not in data and not is_ext_hello
        if is_control:
            if action == "status":
                await ws.send(json.dumps(STATE.status()))
            elif action == "inject_message":
                await ws.send(json.dumps(await inject_to_extension(data)))
            elif action == "ping":
                await ws.send(json.dumps({"action": "pong", "ts": time.time()}))
            await handle_control(ws)
        else:
            # extension hello / reply — attach then continue as extension
            STATE.extensions.add(ws)
            STATE.stats["connects"] += 1
            if action == "ping":
                try:
                    await ws.send(json.dumps({"action": "pong", "ts": time.time()}))
                except Exception:
                    pass
            cid = data.get("correlation_id")
            if cid and cid in STATE.pending:
                fut = STATE.pending.pop(cid)
                if not fut.done():
                    fut.set_result(data)
                STATE.stats["replies"] += 1
            # already in extensions; drain further frames without double-counting connect
            try:
                async for raw2 in ws:
                    try:
                        data2 = json.loads(raw2)
                    except Exception:
                        STATE.stats["errors"] += 1
                        continue
                    cid2 = data2.get("correlation_id")
                    if cid2 and cid2 in STATE.pending:
                        fut2 = STATE.pending.pop(cid2)
                        if not fut2.done():
                            fut2.set_result(data2)
                        STATE.stats["replies"] += 1
                    elif data2.get("action") == "ping":
                        await ws.send(json.dumps({"action": "pong", "ts": time.time()}))
                    elif data2.get("action") == "status":
                        await ws.send(json.dumps(STATE.status()))
            finally:
                STATE.extensions.discard(ws)
                log.info("extension disconnected peer=%s total=%d", ws.remote_address, len(STATE.extensions))


async def main_async(host: str, port: int) -> None:
    async with websockets.serve(router, host, port, ping_interval=20, ping_timeout=20):
        log.info("8792 bridge listening on ws://%s:%d/bridge", host, port)
        await asyncio.Future()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(main_async(args.host, args.port))


if __name__ == "__main__":
    main()

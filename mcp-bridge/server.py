"""FastMCP Streamable HTTP multi-channel & pinned-account server for ChatGPT Web or Gemini Web."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import functools
import json
import logging
import os
import pathlib
import sys
from typing import Any
from urllib.parse import parse_qs

BRIDGE_DIR = pathlib.Path(__file__).resolve().parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

from mcp.server.fastmcp import Context, FastMCP  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

import bridge_logic  # noqa: E402

PROVIDER = bridge_logic.PROVIDER
DISPLAY_NAME = bridge_logic.DISPLAY_NAME
DEFAULT_PORT = int(bridge_logic.PROVIDER_META["port"])
DEFAULT_WAIT_SEC = max(1, int(os.environ.get("MCP_BRIDGE_DEFAULT_WAIT_SEC", "25")))
MAX_WAIT_SEC = max(1, int(os.environ.get("MCP_BRIDGE_MAX_WAIT_SEC", "35")))

logging.basicConfig(
    level=os.environ.get("MCP_BRIDGE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger(f"mcp-bridge.{PROVIDER}.server")

_FAST_EXEC = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix=f"mcp-{PROVIDER}-fast")
_STATUS_EXEC = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix=f"mcp-{PROVIDER}-status")
_ASK_EXEC = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix=f"mcp-{PROVIDER}-ask")


async def _run_in_exec(
    executor: concurrent.futures.ThreadPoolExecutor,
    fn: Any,
    *args: Any,
    timeout_sec: float | None = None,
    timeout_state: str = "bridge_stalled_timeout",
    **kwargs: Any,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    fut = loop.run_in_executor(executor, call)
    if timeout_sec is None or timeout_sec <= 0:
        return await fut
    try:
        return await asyncio.wait_for(fut, timeout=timeout_sec)
    except asyncio.TimeoutError:
        op_name = getattr(fn, "__name__", str(fn))
        log.warning("executor timeout op=%s timeout=%.1fs", op_name, timeout_sec)
        return {
            "ok": False,
            "provider": PROVIDER,
            "state": timeout_state,
            "error": f"{PROVIDER} bridge handler timed out after {timeout_sec:.1f}s ({op_name})",
            "next_action_hint": (
                f"【HARD STOP · BRIDGE TIMEOUT】`{op_name}` 在雷神侧超过 {timeout_sec:.1f}s 未返回（可能锁竞争或下游阻塞）。"
                f"请单独调用 1 次 `{PROVIDER}_health` 排查，若仍异常请立即停机汇报并等待用户处理，严禁连环重试 180s 或未授权切回本地大脑。"
            ),
        }

SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[
        "127.0.0.1:*",
        "localhost:*",
        "100.64.0.10:*",
        "control-node-01:*",
    ],
    allowed_origins=[
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://100.64.0.10:*",
    ],
)

mcp = FastMCP(
    f"{PROVIDER}-web-bridge",
    instructions=(
        f"Multi-channel & autonomous DSH {DISPLAY_NAME} Web agent bridge on Leishen (0-LLM DSH 133+ tools/MCPs + Tailscale ThinkBook access). "
        f"Call {PROVIDER}_ask once with the user's task (preserving channel isolation). "
        f"By default (auto_loop=True, max_rounds=0 unlimited), Leishen autonomously executes multi-round ```tool loops until final answer—do NOT pre-read local files or relay loops from the host App. "
        f"If {PROVIDER}_ask returns state='running_async' with job_id, poll ONLY {PROVIDER}_job_status(job_id) in that turn—NEVER stack {PROVIDER}_pool_status in the same turn (same-turn calls serialize on client, doubling stalls). "
        f"Retry {PROVIDER}_job_status (up to 3x) ONLY on fast local tunnel disconnect (EOF / connection refused); on a 180s RPC timeout, run {PROVIDER}_health ONCE (<=12s) and Fail-Fast STOP if degraded instead of repeating 180s waits. "
        "STRICT FAIL-FAST GATE: Execute ONLY the user-designated channel/provider. If the call fails, errors, or available_accounts_count==0, STOP immediately, report the raw error and pool_status to the user, and wait for permission—NEVER fall back to local host LLM/subagents or silently switch channel/provider."
    ),
    stateless_http=True,
    transport_security=SECURITY,
)


@mcp.tool(name=f"{PROVIDER}_ask")
async def web_ask(
    prompt: str,
    channel: str = "",
    pinned_account: str = "",
    failover: bool = True,
    target_host: str = "thinkbook",
    execute_on_leishen: bool = False,
    auto_loop: bool = True,
    max_rounds: int = 0,
    workspace_root: str = "",
    new_chat: bool = False,
    clear_memory: bool = False,
    model: str = "",
    level: str = "",
    think: bool = True,
    timeout: int = 300,
    wait_sec: int = DEFAULT_WAIT_SEC,
    ctx: Context | None = None,
) -> dict[str, Any]:
    f"""向雷神 {DISPLAY_NAME} 网页端提问或派发任务（默认 auto_loop=True、max_rounds=0 不限死轮数；若单段等待超过 wait_sec 默认 {DEFAULT_WAIT_SEC}s/上限 {MAX_WAIT_SEC}s 将安全转后台返回 running_async+job_id，接 {PROVIDER}_job_status 分段续等，彻底避免隧道长静默断连与 180s 客户端超时）。"""
    ch = bridge_logic.extract_channel_from_context(ctx, explicit_channel=channel)
    pin = bridge_logic.extract_pin_from_context(ctx, explicit_pin=pinned_account)
    strict_mode = bridge_logic.extract_strict_from_context(ctx, explicit_failover=failover)
    wait_clamped = min(wait_sec, MAX_WAIT_SEC) if wait_sec > 0 else wait_sec
    return await _run_in_exec(
        _ASK_EXEC,
        bridge_logic.ask_with_wait,
        timeout_sec=(float(wait_clamped) + 20.0) if wait_clamped >= 0 else None,
        wait_sec=wait_clamped,
        channel=ch,
        prompt=prompt,
        pinned_account=pin,
        failover=not strict_mode,
        strict=strict_mode,
        target_host=target_host,
        execute_on_leishen=execute_on_leishen,
        auto_loop=auto_loop,
        max_rounds=max_rounds,
        workspace_root=workspace_root,
        new_chat=new_chat,
        clear_memory=clear_memory,
        model=model,
        level=level,
        think=think,
        timeout=timeout,
    )


@mcp.tool(name=f"{PROVIDER}_job_status")
async def web_job_status(
    job_id: str,
    wait_sec: int = DEFAULT_WAIT_SEC,
) -> dict[str, Any]:
    f"""查询/分段轮询等待后台运行的 {DISPLAY_NAME} DSH 任务结果（单次最多阻塞 {DEFAULT_WAIT_SEC}s/上限 {MAX_WAIT_SEC}s，未完继续返回 running_async；严禁同回合堆叠 {PROVIDER}_pool_status。仅当遇本地隧道瞬断 EOF/connection refused 可重试本工具最多 3 次；遇 180s RPC 超时仅调 1 次 {PROVIDER}_health 排查）。"""
    wait_clamped = min(wait_sec, MAX_WAIT_SEC) if wait_sec > 0 else wait_sec
    return await _run_in_exec(
        _FAST_EXEC,
        bridge_logic.get_job_status,
        timeout_sec=(float(wait_clamped) + 12.0) if wait_clamped >= 0 else None,
        job_id=job_id,
        wait_sec=wait_clamped,
    )


@mcp.tool(name=f"{PROVIDER}_sessions")
async def web_sessions(
    action: str = "list",
    channel: str = "",
    pinned_account: str = "",
    clear_memory: bool = False,
    ctx: Context | None = None,
) -> dict[str, Any]:
    f"""管理多通道绑定的 {DISPLAY_NAME} 网页对话（action: list | reset | release；clear_memory=true 可同时清空本地记忆）。"""
    resolved = ""
    if channel and channel.strip():
        resolved = bridge_logic.sanitize_channel(channel)
    elif action.strip().lower() in ("reset", "release"):
        resolved = bridge_logic.extract_channel_from_context(ctx)
    pin = bridge_logic.extract_pin_from_context(ctx, explicit_pin=pinned_account)
    is_list = (action or "list").strip().lower() == "list"
    return await _run_in_exec(
        _FAST_EXEC if is_list else _ASK_EXEC,
        bridge_logic.manage_session,
        timeout_sec=12.0 if is_list else 30.0,
        action=action,
        channel=resolved,
        pinned_account=pin,
        clear_memory=clear_memory,
    )


@mcp.tool(name=f"{PROVIDER}_history")
async def web_history(
    channel: str = "",
    limit: int = 20,
    ctx: Context | None = None,
) -> dict[str, Any]:
    f"""读取某个通道在雷神持久化保存的 {DISPLAY_NAME} 问答记录（不打开浏览器，直接读取本地记忆 JSONL 与 Markdown）。"""
    ch = bridge_logic.extract_channel_from_context(ctx, explicit_channel=channel)
    return await _run_in_exec(_FAST_EXEC, bridge_logic.get_channel_history, timeout_sec=12.0, channel=ch, limit=limit)


@mcp.tool(name=f"{PROVIDER}_pool_status")
async def web_pool_status() -> dict[str, Any]:
    f"""查看雷神 {DISPLAY_NAME} 账号池状态（可用账号、冷却倒计时、Slack 保留账号、已绑定通道与热浏览器列表）。"""
    return await _run_in_exec(_STATUS_EXEC, bridge_logic.get_pool().pool_status, timeout_sec=12.0)


@mcp.tool(name=f"{PROVIDER}_health")
async def web_health(ctx: Context | None = None) -> dict[str, Any]:
    f"""轻量健康检查：检查 {DISPLAY_NAME} MCP 桥、雷神 :8791 DSH 网关与可用账号数（不开浏览器，秒回）。"""
    pin = bridge_logic.extract_pin_from_context(ctx)
    return await _run_in_exec(_FAST_EXEC, bridge_logic.health_check, timeout_sec=12.0, pinned_account=pin)


class ChannelRoutingMiddleware:
    """ASGI middleware capturing ?channel=&pin= or /channels/<ch>/mcp plus /health & /history endpoints."""

    def __init__(self, asgi_app: Any):
        self.app = asgi_app

    async def _send_json(self, send: Any, data: dict[str, Any], status: int = 200) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": payload})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or "/"
        method = scope.get("method", "GET")
        qs = parse_qs((scope.get("query_string") or b"").decode("utf-8", "replace"))

        if path == "/ping" and method == "GET":
            await self._send_json(send, {"ok": True, "provider": PROVIDER})
            return

        if path in ("/health", "/healthz") and method == "GET":
            pin_q = (qs.get("pin") or qs.get("account") or [""])[0]
            res = await _run_in_exec(_FAST_EXEC, bridge_logic.health_check, timeout_sec=12.0, pinned_account=pin_q)
            st_code = 503 if res.get("state") in ("bridge_stalled_timeout", "pool_lock_timeout") else 200
            await self._send_json(send, res, status=st_code)
            return

        if path == "/pool_status" and method == "GET":
            res = await _run_in_exec(_STATUS_EXEC, bridge_logic.get_pool().pool_status, timeout_sec=12.0)
            st_code = 503 if res.get("state") in ("bridge_stalled_timeout", "pool_lock_timeout") else 200
            await self._send_json(send, res, status=st_code)
            return

        if path in ("/models", "/models/probe") and method in ("GET", "POST"):
            pin_q = (qs.get("pin") or qs.get("account") or [""])[0]
            res = await _run_in_exec(_STATUS_EXEC, bridge_logic.get_pool().probe_live_models, pin_q, timeout_sec=45.0)
            st_code = 503 if res.get("state") == "bridge_stalled_timeout" else 200
            await self._send_json(send, res, status=st_code)
            return

        if path == "/jobs" and method == "GET":
            ch_q = (qs.get("channel") or [""])[0]
            all_q = (qs.get("all") or [""])[0] in ("1", "true", "yes")
            res = await _run_in_exec(_FAST_EXEC, bridge_logic.list_jobs, timeout_sec=10.0, channel=ch_q, running_only=not all_q)
            await self._send_json(send, res)
            return

        if ((path.startswith("/jobs/") and path.endswith("/cancel")) or path in ("/jobs/cancel", "/channels/cancel")) and method == "POST":
            chunks_c: list[bytes] = []
            while True:
                ev = await receive()
                if ev.get("type") != "http.request":
                    break
                if ev.get("body"):
                    chunks_c.append(ev["body"])
                if not ev.get("more_body"):
                    break
            try:
                body_c = json.loads(b"".join(chunks_c).decode("utf-8") or "{}")
                if not isinstance(body_c, dict):
                    body_c = {}
            except Exception:
                body_c = {}
            jid_c = ""
            if path.startswith("/jobs/") and path.endswith("/cancel"):
                jid_c = path[len("/jobs/"):-len("/cancel")].strip("/")
            else:
                jid_c = str(body_c.get("job_id") or (qs.get("job_id") or [""])[0] or "").strip()
            ch_c = str(body_c.get("channel") or (qs.get("channel") or [""])[0] or "").strip()
            reason_c = str(body_c.get("reason") or "cancelled_by_caller").strip()
            try:
                wait_c = float(body_c.get("wait_sec") if body_c.get("wait_sec") is not None else 3.0)
            except (TypeError, ValueError):
                wait_c = 3.0
            res_c = await _run_in_exec(
                _FAST_EXEC,
                bridge_logic.cancel_job,
                timeout_sec=max(10.0, min(wait_c, 30.0) + 5.0),
                job_id=jid_c,
                channel=ch_c,
                reason=reason_c,
                wait_sec=wait_c,
            )
            st_c = 404 if res_c.get("state") == "job_not_found" else (400 if res_c.get("state") == "bad_request" else 200)
            await self._send_json(send, res_c, status=st_c)
            return

        if path.startswith("/jobs/") and method == "GET":
            jid = path[len("/jobs/"):].strip("/")
            wait_q = int((qs.get("wait_sec") or ["0"])[0] or 0)
            wait_clamped = min(wait_q, MAX_WAIT_SEC) if wait_q > 0 else wait_q
            job_res = await _run_in_exec(
                _FAST_EXEC,
                bridge_logic.get_job_status,
                timeout_sec=(float(wait_clamped) + 12.0) if wait_clamped >= 0 else None,
                job_id=jid,
                wait_sec=wait_clamped,
            )
            if job_res.get("state") == "job_not_found":
                st_code = 404
            elif job_res.get("state") == "bridge_stalled_timeout":
                st_code = 503
            else:
                st_code = 200
            await self._send_json(send, job_res, status=st_code)
            return

        if path == "/history/export" and method == "GET":
            res = await _run_in_exec(_FAST_EXEC, bridge_logic.export_all_history, timeout_sec=12.0)
            await self._send_json(send, res)
            return

        if path == "/history" and method == "GET":
            ch_q = (qs.get("channel") or [bridge_logic.DEFAULT_CHANNEL])[0]
            lim_q = int((qs.get("limit") or ["20"])[0] or 20)
            res = await _run_in_exec(_FAST_EXEC, bridge_logic.get_channel_history, timeout_sec=12.0, channel=ch_q, limit=lim_q)
            await self._send_json(send, res)
            return

        if path == "/ask" and method == "POST":
            chunks: list[bytes] = []
            while True:
                ev = await receive()
                if ev.get("type") != "http.request":
                    break
                if ev.get("body"):
                    chunks.append(ev["body"])
                if not ev.get("more_body"):
                    break
            try:
                body = json.loads(b"".join(chunks).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    body = {}
            except Exception as exc:
                await self._send_json(send, {"ok": False, "state": "bad_request", "error": str(exc)}, status=400)
                return
            ch_val = bridge_logic.sanitize_channel(str(body.get("channel") or bridge_logic.DEFAULT_CHANNEL))
            pin_val = bridge_logic.sanitize_pin(str(body.get("pinned_account") or ""))
            wait_s = int(body.get("wait_sec") if body.get("wait_sec") is not None else DEFAULT_WAIT_SEC)
            wait_clamped = min(wait_s, MAX_WAIT_SEC) if wait_s > 0 else wait_s
            res = await _run_in_exec(
                _ASK_EXEC,
                bridge_logic.ask_with_wait,
                timeout_sec=(float(wait_clamped) + 28.0) if wait_clamped >= 0 else None,
                wait_sec=wait_clamped,
                replace_busy=bool(body.get("replace_busy", False)),
                channel=ch_val,
                prompt=str(body.get("prompt") or ""),
                pinned_account=pin_val,
                failover=bool(body.get("failover", False if pin_val else True)),
                strict=not bool(body.get("failover", False if pin_val else True)),
                target_host=str(body.get("target_host") or "leishen"),
                execute_on_leishen=bool(body.get("execute_on_leishen", True)),
                auto_loop=bool(body.get("auto_loop", True)),
                inject_dsh=bool(body.get("inject_dsh", True)),
                max_rounds=int(body.get("max_rounds") or 0),
                workspace_root=str(body.get("workspace_root") or ""),
                new_chat=bool(body.get("new_chat", False)),
                clear_memory=bool(body.get("clear_memory", False)),
                model=str(body.get("model") or ""),
                level=str(body.get("level") or ""),
                think=bool(body.get("think", PROVIDER == "deepseek")),
                timeout=int(body.get("timeout") or 300),
            )
            await self._send_json(send, res)
            return

        if path == "/warm" and method == "POST":
            chunks = []
            while True:
                ev = await receive()
                if ev.get("type") != "http.request":
                    break
                if ev.get("body"):
                    chunks.append(ev["body"])
                if not ev.get("more_body"):
                    break
            try:
                body = json.loads(b"".join(chunks).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}
            acct_q = bridge_logic.sanitize_pin(str(body.get("account") or ""))
            url_q = str(body.get("url") or "").strip() or None
            if acct_q:
                try:
                    _STATUS_EXEC.submit(bridge_logic.get_pool().warm_account, acct_q, url_q)
                except Exception:
                    pass
            await self._send_json(send, {"ok": True, "queued": bool(acct_q), "account": acct_q})
            return

        if path == "/release_account" and method in ("GET", "POST"):
            body_rel: dict[str, Any] = {}
            if method == "POST":
                chunks_rel: list[bytes] = []
                while True:
                    ev = await receive()
                    if ev.get("type") != "http.request":
                        break
                    if ev.get("body"):
                        chunks_rel.append(ev["body"])
                    if not ev.get("more_body"):
                        break
                try:
                    parsed_rel = json.loads(b"".join(chunks_rel).decode("utf-8") or "{}")
                    if isinstance(parsed_rel, dict):
                        body_rel = parsed_rel
                except Exception:
                    body_rel = {}
            acct_rel = bridge_logic.sanitize_pin(str((qs.get("account") or qs.get("pin") or [""])[0] or body_rel.get("account") or ""))
            res_rel = await _run_in_exec(_FAST_EXEC, bridge_logic.get_pool().release_account_if_idle, timeout_sec=12.0, acct=acct_rel)
            st_rel = 409 if res_rel.get("busy") else (200 if res_rel.get("ok") else 400)
            await self._send_json(send, res_rel, status=st_rel)
            return

        if path == "/sync_dsh_instructions" and method == "POST":
            chunks_sd: list[bytes] = []
            while True:
                ev = await receive()
                if ev.get("type") != "http.request":
                    break
                if ev.get("body"):
                    chunks_sd.append(ev["body"])
                if not ev.get("more_body"):
                    break
            try:
                body_sd = json.loads(b"".join(chunks_sd).decode("utf-8") or "{}")
                if not isinstance(body_sd, dict):
                    body_sd = {}
            except Exception:
                body_sd = {}
            accts_sd = body_sd.get("accounts")
            if not isinstance(accts_sd, list):
                accts_sd = None
            res_sd = await _run_in_exec(
                _ASK_EXEC,
                bridge_logic.get_pool().sync_dsh_instructions_batch,
                timeout_sec=float(body_sd.get("timeout_sec") or 600.0),
                accounts=accts_sd,
                force=bool(body_sd.get("force", False)),
                limit=int(body_sd.get("limit") or 0),
            )
            await self._send_json(send, res_sd)
            return

        if path == "/sessions/release" and method == "POST":
            chunks: list[bytes] = []
            while True:
                ev = await receive()
                if ev.get("type") != "http.request":
                    break
                if ev.get("body"):
                    chunks.append(ev["body"])
                if not ev.get("more_body"):
                    break
            try:
                body = json.loads(b"".join(chunks).decode("utf-8") or "{}")
            except Exception:
                body = {}
            ch_val = bridge_logic.sanitize_channel(str((body or {}).get("channel") or ""))
            res = await _run_in_exec(
                _ASK_EXEC,
                bridge_logic.manage_session,
                timeout_sec=30.0,
                action="release",
                channel=ch_val,
                pinned_account=str((body or {}).get("pinned_account") or ""),
                clear_memory=bool((body or {}).get("clear_memory", False)),
            )
            await self._send_json(send, res)
            return

        ch, pin, new_path = bridge_logic.extract_scope_routing(path, scope.get("query_string", b""))
        strict_q = bridge_logic.extract_scope_strict(scope.get("query_string", b""))
        patched_scope = scope if new_path == path else {**scope, "path": new_path}
        ch_tok = bridge_logic.set_http_channel(ch)
        pin_tok = bridge_logic.set_http_pin(pin)
        strict_tok = bridge_logic.set_http_strict(strict_q)
        try:
            await self.app(patched_scope, receive, send)
        finally:
            bridge_logic.reset_http_strict(strict_tok)
            bridge_logic.reset_http_pin(pin_tok)
            bridge_logic.reset_http_channel(ch_tok)


def create_app():
    starlette_app = mcp.streamable_http_app()
    starlette_app.add_middleware(ChannelRoutingMiddleware)
    return starlette_app


app = create_app()


def main() -> None:
    import uvicorn

    host = os.environ.get("MCP_BRIDGE_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_BRIDGE_PORT", str(DEFAULT_PORT)))
    log.info("starting %s-web-bridge on http://%s:%d/mcp", PROVIDER, host, port)
    try:
        uvicorn.run(app, host=host, port=port, log_level="info", timeout_keep_alive=120)
    finally:
        for _ex in (_FAST_EXEC, _STATUS_EXEC, _ASK_EXEC):
            with contextlib.suppress(Exception):
                _ex.shutdown(wait=False, cancel_futures=True)
        with contextlib.suppress(Exception):
            bridge_logic.get_pool().close_all()


if __name__ == "__main__":
    main()

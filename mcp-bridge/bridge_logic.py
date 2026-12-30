"""Orchestration layer combining DSH router/chunking/parser, memory.py handoff, and ChannelAccountPool."""
from __future__ import annotations

import contextvars
import datetime
import inspect
import json
import os
import pathlib
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import tempfile
from pool_worker import BRIDGE_DIR, DEFAULT_STATE_DIR, PROVIDER, PROVIDER_META, ChannelAccountPool, append_account_event  # sets sys.path
import memory as web_memory  # noqa: E402
from dsh.chatgpt_web_dsh_adapter import (
    DshToolCall,
    GatewayClient,
    build_capability_refusal_correction_prompt,
    build_mid_loop_refusal_continuation_prompt,
    collect_host_ground_truth,
    detect_host_capability_refusal,
    execute_chatgpt_web_tools_via_gateway,
    is_empty_discovery_results,
    parse_chatgpt_web_tools,
)
from dsh.text_chunking import STAGE_THRESHOLD, plan_overflow
from dsh.web_session_router import WebSessionRouter

GATEWAY_URL = os.environ.get("OPENAB_GATEWAY_URL", "http://127.0.0.1:8791")
BRIDGE_INLINE_THRESHOLD = max(2000, int(os.environ.get("MCP_BRIDGE_STAGE_THRESHOLD", "12000") or 12000))
FAILOVER_STATES = {"quota", "logged_out", "captcha", "unsupported", "cf_wall"}
DEFAULT_CHANNEL = PROVIDER_META["default_channel"]
ASSISTANT_ROLE = PROVIDER_META["assistant_role"]
DISPLAY_NAME = PROVIDER_META["display_name"]

_HTTP_CHANNEL_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_http_channel", default=DEFAULT_CHANNEL)
_HTTP_PIN_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_http_pin", default="")
_HTTP_STRICT_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar("mcp_http_strict", default=False)
_SAFE_CHANNEL_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_PIN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
_TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

_POOL: ChannelAccountPool | None = None
_ROUTER: WebSessionRouter | None = None
_INIT_LOCK = threading.Lock()
_ROUTER_LOCK = threading.Lock()
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_MAX_FINISHED_JOBS = 200
_log = logging.getLogger(f"mcp-bridge.{PROVIDER}.logic")


def sanitize_channel(raw: str | None) -> str:
    val = _SAFE_CHANNEL_RE.sub("-", (raw or "").strip()).strip("-")
    return val[:48] or DEFAULT_CHANNEL


def sanitize_pin(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    return val if _PIN_RE.fullmatch(val) else ""


def get_http_channel() -> str:
    return _HTTP_CHANNEL_CTX.get() or DEFAULT_CHANNEL


def set_http_channel(raw: str | None) -> contextvars.Token[str]:
    return _HTTP_CHANNEL_CTX.set(sanitize_channel(raw))


def reset_http_channel(token: contextvars.Token[str]) -> None:
    _HTTP_CHANNEL_CTX.reset(token)


def get_http_pin() -> str:
    return _HTTP_PIN_CTX.get() or ""


def set_http_pin(raw: str | None) -> contextvars.Token[str]:
    return _HTTP_PIN_CTX.set(sanitize_pin(raw))


def reset_http_pin(token: contextvars.Token[str]) -> None:
    _HTTP_PIN_CTX.reset(token)


def get_http_strict() -> bool:
    return bool(_HTTP_STRICT_CTX.get())


def set_http_strict(val: bool) -> contextvars.Token[bool]:
    return _HTTP_STRICT_CTX.set(bool(val))


def reset_http_strict(token: contextvars.Token[bool]) -> None:
    _HTTP_STRICT_CTX.reset(token)


def _truthy(raw: str | None) -> bool:
    return (raw or "").strip().lower() in ("1", "true", "yes", "on")


def extract_strict_from_context(ctx: Any, explicit_failover: bool | None = None) -> bool:
    """Return True only when caller explicitly requests strict 1-to-1 pin lock (failover=False or ?strict=1)."""
    if explicit_failover is False:
        return True
    try:
        req = getattr(getattr(ctx, "request_context", None), "request", None)
        if req is not None:
            qp = getattr(req, "query_params", None)
            if qp:
                for key in ("strict", "strict_pin"):
                    if _truthy(qp.get(key)):
                        return True
            hdrs = getattr(req, "headers", None)
            if hdrs and _truthy(hdrs.get("x-mcp-strict")):
                return True
    except Exception:  # noqa: BLE001
        pass
    return get_http_strict()


def extract_scope_strict(query_bytes: bytes) -> bool:
    qs = parse_qs((query_bytes or b"").decode("utf-8", "replace"))
    for key in ("strict", "strict_pin"):
        val = (qs.get(key) or [""])[0]
        if _truthy(val):
            return True
    return False


def extract_channel_from_context(ctx: Any, explicit_channel: str = "") -> str:
    if explicit_channel and explicit_channel.strip():
        return sanitize_channel(explicit_channel)
    try:
        req = getattr(getattr(ctx, "request_context", None), "request", None)
        if req is not None:
            qp = getattr(req, "query_params", None)
            if qp and qp.get("channel"):
                return sanitize_channel(qp.get("channel"))
            hdrs = getattr(req, "headers", None)
            if hdrs and hdrs.get("x-mcp-channel"):
                return sanitize_channel(hdrs.get("x-mcp-channel"))
    except Exception:  # noqa: BLE001
        pass
    return get_http_channel()


def extract_pin_from_context(ctx: Any, explicit_pin: str = "") -> str:
    if explicit_pin and explicit_pin.strip():
        return sanitize_pin(explicit_pin)
    try:
        req = getattr(getattr(ctx, "request_context", None), "request", None)
        if req is not None:
            qp = getattr(req, "query_params", None)
            if qp:
                for key in ("pin", "account", "acct"):
                    if qp.get(key):
                        return sanitize_pin(qp.get(key))
            hdrs = getattr(req, "headers", None)
            if hdrs and hdrs.get("x-mcp-pin"):
                return sanitize_pin(hdrs.get("x-mcp-pin"))
    except Exception:  # noqa: BLE001
        pass
    return get_http_pin()


def extract_scope_routing(path: str, query_bytes: bytes) -> tuple[str, str, str]:
    """Return (channel, pin, rewritten_path) supporting /channels/<ch>/mcp?pin=<acct> and /mcp?channel=<ch>&pin=<acct>."""
    qs = parse_qs((query_bytes or b"").decode("utf-8", "replace"))
    pin = ""
    for key in ("pin", "account", "acct"):
        val = (qs.get(key) or [""])[0]
        if val:
            pin = sanitize_pin(val)
            break
    m = re.match(r"^/channels/([a-zA-Z0-9._-]+)/mcp/?$", path or "")
    if m:
        return sanitize_channel(m.group(1)), pin, "/mcp"
    ch = (qs.get("channel") or [""])[0]
    return sanitize_channel(ch), pin, path


def extract_channel_from_scope(path: str, query_bytes: bytes) -> tuple[str, str]:
    ch, _, new_path = extract_scope_routing(path, query_bytes)
    return ch, new_path


def get_pool() -> ChannelAccountPool:
    global _POOL
    if _POOL is None:
        with _INIT_LOCK:
            if _POOL is None:
                _POOL = ChannelAccountPool(DEFAULT_STATE_DIR)
    return _POOL


def get_router() -> WebSessionRouter:
    global _ROUTER
    if _ROUTER is None:
        with _INIT_LOCK:
            if _ROUTER is None:
                _ROUTER = WebSessionRouter(store_path=DEFAULT_STATE_DIR / "mcp_sessions.json")
    return _ROUTER


def _memory_file(channel: str, state_dir: pathlib.Path) -> pathlib.Path:
    ch = sanitize_channel(channel)
    return pathlib.Path(web_memory.path("mcp", PROVIDER, ch, base=str(state_dir / "memory")))


def _history_md_file(channel: str, state_dir: pathlib.Path) -> pathlib.Path:
    ch = sanitize_channel(channel)
    return state_dir / "history" / f"{ch}.md"


def _build_memory_seed(mem_path: pathlib.Path, channel: str) -> str:
    recs = web_memory.load(str(mem_path))
    if not recs:
        return ""
    has_poisoned_refusal = any(
        r.get("role") not in ("user", "files") and bool(detect_host_capability_refusal(str(r.get("text") or "")))
        for r in recs
    )
    if has_poisoned_refusal:
        clean_recs = [
            r for r in recs
            if r.get("role") in ("user", "files") or not detect_host_capability_refusal(str(r.get("text") or ""))
        ]
        if not clean_recs:
            return ""
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jsonl", delete=False) as tf:
                tmp_path = tf.name
                for item in clean_recs:
                    tf.write(json.dumps(item, ensure_ascii=False) + "\n")
            raw = web_memory.seed(tmp_path, last_turns=6, verbatim_cap=1600, summary_cap=180, total_cap=4500)
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    else:
        raw = web_memory.seed(str(mem_path), last_turns=6, verbatim_cap=1600, summary_cap=180, total_cap=4500)
    if not raw:
        return ""
    return raw.replace("同一个 Slack 线程", f"同一个 MCP 通道 ({channel})")


def _append_markdown_history(
    md_path: pathlib.Path,
    *,
    channel: str,
    account: str,
    conv_url: str,
    prompt: str,
    response: str,
    tool_calls: list[dict[str, Any]],
) -> None:
    md_path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(_TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    url_str = conv_url or "(未分配链接)"
    lines = [
        f"## [{ts}] 通道 `{channel}` · 账号 `{account}`",
        f"- 网页会话: {url_str}",
        "",
        "### 我问：",
        prompt.strip(),
        "",
        f"### {DISPLAY_NAME} 答：",
        (response or "").strip() or "(空响应)",
    ]
    if tool_calls:
        lines.extend([
            "",
            "### 提取的执行动作 (`tool_calls`)：",
            "```json",
            json.dumps([{"name": c["name"], "arguments": c["arguments"]} for c in tool_calls], ensure_ascii=False, indent=2),
            "```",
        ])
    lines.append("\n---\n")
    with open(md_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines))


_LIVE_WS_DEMO_CACHE: dict[tuple[str, str], tuple[float, str]] = {}


def _cached_workspace_probe_preview(target_host: str, workspace_root: str) -> str:
    """Return a compact, 20s-cached live directory entry preview for Turn-0 DSH 1-shot grounding."""
    ws = (workspace_root or "/home/ubuntu/ai-group-chat").strip() or "/home/ubuntu/ai-group-chat"
    key = (target_host, ws)
    now = time.monotonic()
    hit = _LIVE_WS_DEMO_CACHE.get(key)
    if hit and (now - hit[0]) < 20.0:
        return hit[1]
    entries: list[str] = []
    if target_host != "thinkbook" and os.path.isdir(ws):
        try:
            for ent in sorted(os.scandir(ws), key=lambda e: e.name)[:14]:
                if not ent.name.startswith(".bak"):
                    entries.append(ent.name + ("/" if ent.is_dir(follow_symlinks=True) else ""))
        except OSError:
            pass
    preview = ", ".join(entries) if entries else f"{ws} (DSH :8791/:8792 ready)"
    _LIVE_WS_DEMO_CACHE[key] = (now, preview)
    return preview


def build_scheme_a_prefix(target_host: str, workspace_root: str, *, auto_loop: bool = True) -> str:
    target_desc = (
        "ThinkBook 工作区（100.64.0.11，本机 :8791 DSH 守护进程已直连工作区读写与终端命令）"
        if target_host == "thinkbook"
        else "雷神主机 control-node-01（本机 :8791/:8792 DSH 工具桥接器已直连工作区与终端，工程根目录 `/home/ubuntu/ai-group-chat`）"
    )
    ws_preview = _cached_workspace_probe_preview(target_host, workspace_root)
    loop_rule = (
        "- 工作机制（关键）：主机工具**并非**挂载在你的内置 Function-Calling / Code Interpreter / Library 工具栏中，而是由外层常驻 DSH 守护进程实时解析你回复中的 ```tool 纯文本代码块，在真实主机执行后把标准输出作为下一条消息 `[DSH 自动执行真实回显]` 发回给你。当需要查文件、搜代码、看日志或跑命令时，请另起新行只输出标准 ```tool 代码块（首行仅写 ```tool 勿写 id= 属性，每行一条指令，末行单独写 ``` ；无需内置工具插件也无需请用户代跑）；遇到 `.overflow_stage/*.txt` 分页路径时，继续输出 `READ <path> <起>-<止>` 或 `RUN python3 ...` 分段读取即可。"
        if auto_loop
        else "- 你输出的 ```tool 纯文本代码块会由外层常驻 DSH 守护进程实时解析并在真实主机执行回传（无需内置工具插件）。"
    )
    return (
        "[开发工作区执行底座 · DSH 代码块工具协议（已连通在线）]\n"
        f"- 当前目标主机：{target_desc}\n"
        f"- 当前工作目录：{workspace_root}（实时可见：{ws_preview}）\n"
        f"{loop_rule}\n"
        "- ```tool 原生工具语法（动词必须大写，支持同块多条批处理）：\n"
        "  OUTLINE <文件...> | READ_SLICES <文件>:<起>-<止>[,...] | READ <文件> <起>-<止>\n"
        "  LIST <目录> | FIND <glob> <目录> | GREP <正则> <目录>\n"
        "  WRITE <文件> <<EOF ... EOF | APPEND <文件> <<EOF ... EOF | REPLACE <文件> <<EOF\\n旧\\n=====\\n新\\nEOF\n"
        "  RUN <bash命令>\n"
        "  SEARCH_WEB <关键词> | FETCH_URL <网址> | TOOLS [过滤词] | TOOL_SPEC <工具名> | DSH <工具名> <JSON参数> | ASK_BOT <通道或auto> <子任务>\n"
        "- 示例：输出 ```tool\nREAD /home/ubuntu/ai-group-chat/bots.json 1-5\n``` -> 下一轮即收到 `=== DSH/read_file ok=True ===` 真实内容。\n"
        "- 分批读写原则：单轮回显总预算约 11KB；每次最多并发 2–4 个小范围读取（每次 80–150 行），避免一次并发 READ 十几个大文件全部进入 `.overflow_stage`；若遇 `.overflow_stage` 分页路径，可继续输出 `READ <staged_path> 1-100`（每轮 2–4 个）分批读取。\n"
        "- 拿到真实结果后直接用中文输出最终结论（终稿不要再带 ```tool 块）。"
    )


def build_reused_turn_dsh_anchor(target_host: str, workspace_root: str) -> str:
    host_tag = "ThinkBook(100.64.0.11)" if target_host == "thinkbook" else "雷神主机(control-node-01, 工程根 /home/ubuntu/ai-group-chat)"
    return (
        f"[DSH 主机执行底座在线 · 文本代码块运行协议 · 主机: {host_tag} · 默认目录: {workspace_root}]\n"
        "工作机制：主机工具并非内置 Function-Calling，而是由外层常驻 DSH 守护进程实时解析你回复中的 ```tool 纯文本代码块（LIST / READ / READ_SLICES / OUTLINE / GREP / FIND / WRITE / REPLACE / RUN）并在目标主机执行回传（含续读 `.overflow_stage` 分页），请直接输出代码块即可。"
    )


def build_long_prompt_tail_dsh_anchor(target_host: str, workspace_root: str) -> str:
    host_tag = "ThinkBook(100.64.0.11)" if target_host == "thinkbook" else "雷神主机(control-node-01)"
    return (
        f"\n\n[DSH 执行提示：主机工具并非内置插件，而是由外层常驻 DSH 守护进程解析你回复中的 ```tool 纯文本代码块后在 {host_tag}（默认目录 `{workspace_root}`）执行回传。如需读取文件、`.overflow_stage/*.txt` 分页或运行命令，请直接输出 ```tool 代码块（READ / GREP / LIST / RUN / WRITE / REPLACE）即可。]"
    )


def _last_memory_assistant_was_refusal(mem_path: pathlib.Path) -> bool:
    recs = [r for r in web_memory.load(str(mem_path)) if r.get("role") not in ("user", "files")]
    if not recs:
        return False
    return bool(detect_host_capability_refusal(str(recs[-1].get("text") or "")))


def _serialize_tool_call(tc: DshToolCall) -> dict[str, Any]:
    return {"name": tc.name, "arguments": tc.arguments, "raw": tc.raw}


_OVERFLOW_STAGED_PATH_RE = re.compile(r"/[^\s`\"'<>]+\.overflow_stage/[^\s`\"'<>)]+?\.txt")
_OVERFLOW_STALL_RE = re.compile(
    r"(?:部分输出仍处于|仍处于|留在|落在)\s*`?\.overflow_stage`?|"
    r"(?:不能据此宣称已经完成|尚未完成全部(?:源码|代码)|请继续给出具体(?:分析|修改))",
    re.IGNORECASE,
)


def _extract_staged_paths(text: str, limit: int = 4) -> list[str]:
    seen: list[str] = []
    for m in _OVERFLOW_STAGED_PATH_RE.findall(text or ""):
        if m not in seen:
            seen.append(m)
            if len(seen) >= limit:
                break
    return seen


def _looks_like_overflow_stall(text: str) -> bool:
    s = (text or "").strip()
    if not s or ".overflow_stage" not in s:
        return False
    if len(s) > 1200 and "请继续给出具体" not in s and "不能据此宣称已经完成" not in s:
        return False
    return bool(_OVERFLOW_STALL_RE.search(s))


def _bundle_has_timeout_or_fail(results: list[Any]) -> tuple[bool, bool]:
    """Return (has_timeout, has_error) by inspecting DSH tool execution results."""
    has_timeout = False
    has_error = False
    for r in (results or []):
        ok = getattr(r, "ok", True) if not isinstance(r, dict) else bool(r.get("ok", True))
        err_raw = getattr(r, "error", None) if not isinstance(r, dict) else r.get("error")
        err = "" if err_raw is None else str(err_raw)
        payload = getattr(r, "payload", None) if not isinstance(r, dict) else r.get("payload")
        exit_c = payload.get("exit_code") if isinstance(payload, dict) else None
        if not ok or err or (exit_c is not None and str(exit_c).strip() not in ("", "0", "None")):
            has_error = True
        snippet = err
        if payload is not None:
            try:
                snippet += " " + json.dumps(payload, ensure_ascii=False)[:400]
            except Exception:
                snippet += " " + str(payload)[:400]
        low = snippet.lower()
        if (
            str(exit_c).strip() == "124"
            or '"exit_code": 124' in low
            or "exit_code: 124" in low
            or "timed out" in low
            or "timeout" in low
        ):
            has_timeout = True
    return has_timeout, has_error


def build_followup_wrap_prompt(
    *,
    round_no: int,
    reinjection: str,
    extra_hint: str = "",
    hit_round_cap: bool = False,
    cap_rounds: int = 0,
    hit_dup_stop: bool = False,
    dup_round_streak: int = 0,
    has_timeout: bool = False,
) -> str:
    """Build calm Round 1..N continuation prompt after executing DSH tool calls."""
    hint_parts: list[str] = []
    if (extra_hint or "").strip():
        hint_parts.append(extra_hint.strip())
    if has_timeout:
        hint_parts.append(
            "[DSH 超时恢复提示] 上轮某条命令执行超时（如 exit_code=124），仅表示单条命令耗时超限，外层 DSH 守护进程持续在线。"
            "请将该步骤拆分为更短命令、加窄参数/过滤或跳过阻塞节点后，直接继续输出最小化 ```tool 代码块推进，不要改称无法访问主机或让用户代跑贴输出。"
        )
    merged_hint = ("\n" + "\n".join(hint_parts) + "\n") if hint_parts else ""
    if hit_round_cap or hit_dup_stop:
        reason_hdr = (
            f"已达本次调用显式指定的轮次上限 {cap_rounds} 轮"
            if hit_round_cap
            else f"连续 {dup_round_streak} 轮检测到完全重复的 DSH 指令，已中止重复调用"
        )
        return (
            f"[DSH 自动执行真实回显 · 第 {round_no} 轮（{reason_hdr}）]\n"
            f"{reinjection}\n{merged_hint}\n"
            "请立即停止再发重复命令，直接基于以上真实工具结果与已有线索汇总最终完整中文答复（终稿不要再包含 ```tool 代码块）。"
        )
    return (
        f"[DSH 真实执行回显 · 第 {round_no} 轮（外层 DSH 守护进程持续在线，无轮数上限）]\n"
        f"{reinjection}\n{merged_hint}\n"
        "后续指引（机制说明：宿主机权限位于外层 DSH 守护进程，网页端内置工具栏不显示本地扩展属正常架构）："
        "若还需查改文件、续读 `.overflow_stage` 分页或运行命令，请另起新行直接输出最小化 ```tool 代码块"
        "（首行仅写 ```tool 勿加 id=，大写动词 LIST/READ/GREP/FIND/RUN/WRITE/REPLACE 每行一条，末行单独 ``` ），守护进程会立即执行并回传下一轮输出；"
        "无需向用户索要本地终端输出，也不必改称无法操作主机。若已有实证足够收尾，请直接给出最终完整中文结论（终稿不要再带 ```tool 块）。"
    )


def _resolve_max_rounds(max_rounds: int | None, *, env_var: str = "MCP_BRIDGE_AUTO_MAX_ROUNDS") -> int:
    """Resolve auto-loop round cap: >0 explicit limit wins; <=0 means unlimited (or env override)."""
    if max_rounds is not None and int(max_rounds) > 0:
        return int(max_rounds)
    raw_env = os.environ.get(env_var, "0") or "0"
    try:
        val = int(raw_env)
    except ValueError:
        val = 0
    return val if val > 0 else 0


def _subagent_round_cap(parent_cap: int) -> int:
    """Inherit parent round cap (0 = unlimited) unless MCP_BRIDGE_SUBAGENT_MAX_ROUNDS overrides."""
    try:
        sub_env = int(os.environ.get("MCP_BRIDGE_SUBAGENT_MAX_ROUNDS", "0") or 0)
    except ValueError:
        sub_env = 0
    if sub_env > 0 and parent_cap > 0:
        return min(sub_env, parent_cap)
    if sub_env > 0:
        return sub_env
    return parent_cap


_UNPARSED_TOOL_FENCE_RE = re.compile(
    r"(?:"
    r"```[ \t]*(?:tool|dsh)\b[^\n]*\n[ \t]*(?:LIST|READ|GREP|FIND|WRITE|APPEND|REPLACE|RUN|TOOLS|TOOL_SPEC|DSH|MCP|OUTLINE|READ_SLICES|SEARCH_WEB|FETCH_URL|ASK_BOT|SUBAGENT_ASK)\b"
    r"|```[ \t]*(?:tool|dsh)[ \t]+id=\"[^\"]+\""
    r"|(?:^|[\s：:。])(?:tool|dsh)[ \t]*`[ \t]*(?:LIST|READ|GREP|FIND|WRITE|APPEND|REPLACE|RUN|OUTLINE|READ_SLICES)[ \t]+\S"
    r")",
    re.IGNORECASE | re.MULTILINE,
)
_BARE_ABS_DSH_CMD_RE = re.compile(
    r"^\s*(?:READ|GREP|LIST|FIND|RUN|WRITE|REPLACE|OUTLINE|READ_SLICES)[ \t]+/(?:home|usr|etc|var|opt|tmp|root|data|vhost)/\S+",
    re.MULTILINE,
)


def detect_unparsed_tool_intent(text: str, parse_err: str = "") -> str:
    """Return a concise diagnostic if response still contains an unexecuted/broken DSH tool block."""
    if (parse_err or "").strip():
        return f"parse_err:{parse_err.strip()[:120]}"
    raw = (text or "").strip()
    if not raw:
        return ""
    m = _UNPARSED_TOOL_FENCE_RE.search(raw)
    if m:
        return m.group(0).strip()[:120]
    # Check outside standard code fences for un-fenced trailing DSH commands targeting absolute paths.
    stripped_std = re.sub(r"```[ \t]*(?:bash|sh|shell|python|py|c|cpp|json|yaml|text|markdown|md)?\n.*?```", " ", raw, flags=re.I | re.S)
    tail = "\n".join(stripped_std.splitlines()[-12:])
    m2 = _BARE_ABS_DSH_CMD_RE.search(tail)
    if m2:
        return m2.group(0).strip()[:120]
    return ""


def _extract_non_tool_thought(md: str) -> str:
    """Return concise non-code reasoning text alongside ```tool blocks."""
    cleaned = re.sub(r"```[ \t]*(?:tool|dsh|text|plaintext|txt)?\b[^\n]*\n.*?```", "", md or "", flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned[:450]


def _format_dsh_bundle_trace(bundle: Any) -> tuple[str, str]:
    """Build concise title and multiline command/output preview for a DSH TurnBundle."""
    calls = list(getattr(bundle, "calls", None) or [])
    results = list(getattr(bundle, "results", None) or [])
    ok_cnt = sum(1 for r in results if getattr(r, "ok", False))
    title = f"DSH 执行 {len(calls)} 个命令（成功 {ok_cnt}/{len(results) or len(calls)}）"
    lines: list[str] = []
    for idx, call in enumerate(calls[:8]):
        cmd_line = (getattr(call, "raw", "") or "").strip()
        if not cmd_line:
            args = getattr(call, "arguments", {}) or {}
            cmd_line = f"{getattr(call, 'name', 'TOOL')} {json.dumps(args, ensure_ascii=False)}"
        res_item = results[idx] if idx < len(results) else None
        if res_item is None:
            lines.append(f"• {cmd_line[:160]}")
            continue
        ok_flag = bool(getattr(res_item, "ok", False))
        if ok_flag:
            payload = getattr(res_item, "payload", None)
            if isinstance(payload, dict):
                preview = (
                    str(payload.get("stdout") or payload.get("output") or payload.get("text") or "")
                    or (f"files={len(payload.get('files') or [])}" if "files" in payload else "")
                    or json.dumps(payload, ensure_ascii=False)
                )
            else:
                preview = str(payload or "")
            preview = " ".join(preview.split())[:140]
            lines.append(f"✓ {cmd_line[:140]}" + (f" -> {preview}" if preview else ""))
        else:
            err_s = " ".join(str(getattr(res_item, "error", "") or "failed").split())[:140]
            lines.append(f"✗ {cmd_line[:140]} -> ERR: {err_s}")
    if len(calls) > 8:
        lines.append(f"... 共 {len(calls)} 条")
    return title, "\n".join(lines)[:700]


def ask_turn(
    *,
    channel: str,
    prompt: str,
    pinned_account: str = "",
    failover: bool = True,
    strict: bool = False,
    target_host: str = "thinkbook",
    execute_on_leishen: bool = False,
    auto_loop: bool = True,
    inject_dsh: bool = True,
    max_rounds: int = 0,
    workspace_root: str = "",
    new_chat: bool = False,
    clear_memory: bool = False,
    model: str = "",
    level: str = "",
    think: bool = True,
    timeout: int = 120,
    pool: ChannelAccountPool | None = None,
    router: WebSessionRouter | None = None,
    _subagent_depth: int = 0,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    p = pool or get_pool()
    r = router or get_router()
    ch = sanitize_channel(channel)
    strict_mode = (not failover) or bool(strict)
    preferred_acct = sanitize_pin(pinned_account)
    pin = preferred_acct if strict_mode else ""
    host = "leishen" if (target_host or "").strip().lower() == "leishen" else "thinkbook"
    ws_root = (
        workspace_root.strip()
        if workspace_root and workspace_root.strip()
        else ("/home/ubuntu/ai-group-chat" if host == "leishen" else "/home/ubuntu/softwares/antigravity-skills")
    )
    cap_rounds = _resolve_max_rounds(max_rounds)

    mem_path = _memory_file(ch, p.state_dir)
    md_path = _history_md_file(ch, p.state_dir)

    if clear_memory:
        for stale in (mem_path, md_path):
            try:
                if stale.exists():
                    stale.unlink()
            except OSError:
                pass

    with _ROUTER_LOCK:
        proj_id, sess_id, sess_key = r.route_turn(f"mcp:{ch}", is_bypass=False, caller=ch)

    initial_prompt = (prompt or "").strip()
    overflow_meta: dict[str, Any] | None = None
    if len(initial_prompt) > STAGE_THRESHOLD and host == "leishen":
        plan = plan_overflow(initial_prompt, request_id=f"{ch}-{sess_id[:10]}", threshold=STAGE_THRESHOLD, root=ws_root)
        overflow_meta = {"mode": plan.mode, "staged_path": plan.stage.path if plan.stage else None, "original_chars": len(initial_prompt)}

    base_prefix = build_scheme_a_prefix(host, ws_root, auto_loop=bool(auto_loop)) if inject_dsh else ""
    default_model_label = os.environ.get("MCP_BRIDGE_GEMINI_MODEL", "4 Neon").strip() if PROVIDER == "gemini" else "Default"
    req_model = model.strip()
    if req_model.lower() in ("default", "auto", "none", "默认", "自动"):
        req_model = ""
    max_attempts = 3 if pin else (max(3, int(os.environ.get("MCP_BRIDGE_FAILOVER_ATTEMPTS", "10"))) + 1)

    reused_anchor = build_reused_turn_dsh_anchor(host, ws_root) if inject_dsh else ""
    ask_t0 = time.monotonic()
    trace_steps: list[dict[str, Any]] = []

    def _is_cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    try:
        _ask_on_acct_accepts_cancel = "cancel_event" in inspect.signature(p.ask_on_account).parameters
    except (TypeError, ValueError):
        _ask_on_acct_accepts_cancel = False

    class _ScopedHeartbeat:
        def __init__(self, phase_name: str, acct_name: str = "", round_no_v: int = 0) -> None:
            self._phase = phase_name
            self._acct = acct_name
            self._round = round_no_v
            self._stop = threading.Event()
            self._thread: threading.Thread | None = None

        def __enter__(self) -> "_ScopedHeartbeat":
            if on_progress is None:
                return self
            def _beat() -> None:
                interval_s = float(globals().get("_HB_INTERVAL_SEC", 10.0) or 10.0)
                while not self._stop.wait(max(0.01, interval_s)):
                    try:
                        on_progress({
                            "phase": self._phase,
                            "account": self._acct,
                            "rounds_executed": self._round,
                            "trace_steps": list(trace_steps),
                            "heartbeat": True,
                        })
                    except Exception:
                        pass
            self._thread = threading.Thread(target=_beat, daemon=True, name="mcp-bridge-hb")
            self._thread.start()
            return self

        def __exit__(self, *_exc: Any) -> None:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=0.5)

    def _add_trace(kind: str, title: str, detail: str = "", *, status: str = "ok", round_no_v: int = 0) -> None:
        if len(trace_steps) >= 40:
            return
        trace_steps.append({
            "kind": kind,
            "title": str(title)[:120],
            "detail": str(detail)[:700],
            "status": status,
            "ts": round(max(0.0, time.monotonic() - ask_t0), 1),
            "round": int(round_no_v),
        })

    def _run_web_turn(
        turn_prompt: str,
        *,
        force_new_chat: bool,
        seed_enabled: bool,
        attach_turn_anchor: bool = False,
        round_no: int = 0,
        progress_phase: str = "browser_opening",
        extra_exclude: set[str] | None = None,
    ) -> dict[str, Any]:
        binding = p.get_channel_binding(ch)
        if not force_new_chat and inject_dsh and binding.get("conv_url") and _last_memory_assistant_was_refusal(mem_path):
            p.clear_channel_binding(ch, keep_account=True)
            binding = p.get_channel_binding(ch)
        bound_acct = "" if force_new_chat else binding.get("account", "")
        bound_url = "" if force_new_chat else binding.get("conv_url", "")
        memory_seed = _build_memory_seed(mem_path, ch) if seed_enabled else ""
        full_fresh_prefix = f"{base_prefix}\n\n{memory_seed}" if memory_seed else base_prefix

        eff_target_m = req_model or default_model_label
        raw_req_is_auto = (model or "").strip().lower() in ("auto", "自动")
        strict_tier_first = bool(
            PROVIDER == "gemini"
            and not pin
            and eff_target_m
            and not raw_req_is_auto
        )

        tried: list[dict[str, str]] = []
        exclude_accts: set[str] = set(extra_exclude or ())
        disk_retried = False
        sticky_same_url_not_ready_retried = False
        sticky_not_ready_retried = False
        last_state = "no_accounts"
        last_md = ""
        last_conv: str | None = None
        used_acct = ""
        used_fresh = False
        last_meta: dict[str, Any] = {}

        pref_unavailable_reason = ""
        if preferred_acct and not pin:
            ok_pref, reason_pref = p.explain_account(preferred_acct)
            if not ok_pref:
                pref_unavailable_reason = reason_pref
            elif strict_tier_first and preferred_acct in getattr(p, "low_tier_accounts", set()):
                pref_unavailable_reason = f"low_tier_auto_only(lacks_{eff_target_m})"

        for _ in range(max_attempts):
            if _is_cancelled():
                last_state = "cancelled"
                last_md = ""
                last_meta = {"error": "后台任务已取消"}
                break
            try:
                acct = p.reserve_account(
                    ch,
                    exclude=exclude_accts,
                    pinned_account=pin,
                    preferred_account=preferred_acct,
                    want_pro_tier=strict_tier_first,
                )
            except TypeError:
                acct = p.reserve_account(
                    ch,
                    exclude=exclude_accts,
                    pinned_account=pin,
                    preferred_account=preferred_acct,
                )
            if not acct and last_state == "model_select_failed" and not pin and strict_tier_first:
                # Emergency fallback if zero Pro accounts are currently available in the pool.
                strict_tier_first = False
                exclude_accts = set(extra_exclude or ())
                acct = p.reserve_account(
                    ch,
                    exclude=exclude_accts,
                    pinned_account=pin,
                    preferred_account=preferred_acct,
                )
            if not acct:
                break
            exclude_accts.add(acct)
            try:
                if on_progress:
                    prog_evt: dict[str, Any] = {
                        "phase": progress_phase,
                        "account": acct,
                        "rounds_executed": round_no,
                        "trace_steps": list(trace_steps),
                    }
                    if round_no == 0:
                        prog_evt["last_tools"] = []
                    on_progress(prog_evt)
                append_account_event({
                    "kind": "call_start",
                    "channel": ch,
                    "account": acct,
                    "session": (bound_url if (not force_new_chat and acct == bound_acct and bound_url) else ""),
                    "state": "start",
                })
                use_url = bound_url if (not force_new_chat and acct == bound_acct and bound_url) else None
                used_fresh = use_url is None
                effective_turn_prompt = turn_prompt
                if inject_dsh and attach_turn_anchor and len(turn_prompt) > 1800 and "```tool" not in turn_prompt[-500:]:
                    effective_turn_prompt = turn_prompt + build_long_prompt_tail_dsh_anchor(host, ws_root)
                browser_prompt = (
                    f"{reused_anchor}\n\n{effective_turn_prompt}"
                    if (use_url is not None and attach_turn_anchor and reused_anchor)
                    else effective_turn_prompt
                )
                try:
                    with _ScopedHeartbeat(progress_phase, acct, round_no):
                        _aoa_kw = {
                            "channel": ch,
                            "prompt": browser_prompt,
                            "url": use_url,
                            "timeout": max(30, min(int(timeout or 120), 900)),
                            "fresh_prefix": full_fresh_prefix,
                            "model": model.strip() or None,
                            "think": bool(think),
                            "level": level.strip() or None,
                            "allow_weak_fallback": not strict_tier_first,
                        }
                        if _ask_on_acct_accepts_cancel and cancel_event is not None:
                            _aoa_kw["cancel_event"] = cancel_event
                        st, md, conv, _last = p.ask_on_account(acct, **_aoa_kw)
                except Exception as exc:  # noqa: BLE001
                    from pool_worker import cleanup_stale_browser_tmp, is_infra_error_text, _tmp_free_mb
                    active_exc: Exception | None = exc
                    if is_infra_error_text(str(active_exc)) == "disk_full":
                        p.reset_account_browser(acct)
                        cleaned = cleanup_stale_browser_tmp(min_age_sec=600)
                        if not disk_retried:
                            disk_retried = True
                            try:
                                with _ScopedHeartbeat(progress_phase, acct, round_no):
                                    st, md, conv, _last = p.ask_on_account(
                                        acct,
                                        channel=ch,
                                        prompt=browser_prompt,
                                        url=use_url,
                                        timeout=max(30, min(int(timeout or 120), 900)),
                                        fresh_prefix=full_fresh_prefix,
                                        model=model.strip() or None,
                                        think=bool(think),
                                        level=level.strip() or None,
                                    )
                                active_exc = None
                            except Exception as exc2:  # noqa: BLE001
                                active_exc = exc2
                        if active_exc is not None and is_infra_error_text(str(active_exc)) == "disk_full":
                            free_mb = _tmp_free_mb()
                            tried.append({"account": acct, "state": "infra_error:disk_full", "detail": f"{active_exc} (cleaned={cleaned}, free_mb={free_mb})"[:180]})
                            append_account_event({
                                "kind": "call_error",
                                "channel": ch,
                                "account": acct,
                                "state": "infra_error:disk_full",
                                "error_type": "infra_error",
                                "error": f"{active_exc} (cleaned={cleaned}, free_mb={free_mb})",
                            })
                            last_state, last_md, last_conv, used_acct = "infra_error:disk_full", "", None, acct
                            last_meta = {"error": f"宿主磁盘空间不足 (ENOSPC, /tmp free={free_mb}MB): {str(active_exc)[:180]}"}
                            p.reset_account_browser(acct)
                            break
                    if active_exc is not None:
                        err_tag = f"error:{type(active_exc).__name__}"
                        tried.append({"account": acct, "state": err_tag, "detail": str(active_exc)[:180]})
                        append_account_event({
                            "kind": "call_error",
                            "channel": ch,
                            "account": acct,
                            "state": err_tag,
                            "error_type": type(active_exc).__name__,
                            "error": str(active_exc),
                        })
                        last_state, last_md, last_conv, used_acct = err_tag, "", None, acct
                        last_meta = {"error": str(active_exc)[:240]}
                        p.reset_account_browser(acct)
                        _low_exc = str(active_exc).lower()
                        _fast_cd = (
                            err_tag == "error:TimeoutError"
                            or "targetclosed" in err_tag.lower()
                            or "has been closed" in _low_exc
                        )
                        cd_mins = 1.5 if _fast_cd else 15.0
                        p.record_cooldown(acct, err_tag, detail=f"mcp provider={PROVIDER} channel={ch} crash={active_exc}", mins=cd_mins)
                        if acct == bound_acct or pin:
                            p.clear_channel_binding(ch, keep_account=bool(pin))
                        if pin:
                            break
                        continue
                tried.append({"account": acct, "state": st})
                last_state, last_md, last_conv, used_acct = st, md, conv, acct
                last_meta = dict(_last or {})
                used_fresh = bool((use_url is None) or last_meta.get("fresh"))
                if st == "cancelled" or _is_cancelled():
                    last_state = "cancelled"
                    last_md = ""
                    last_meta.setdefault("error", "后台任务已取消")
                    break
                if st == "ok":
                    final_url = conv or ("" if used_fresh else use_url) or ""
                    append_account_event({
                        "kind": "call_ok",
                        "channel": ch,
                        "account": acct,
                        "session": final_url,
                        "state": st,
                    })
                    p.update_channel_binding(ch, account=acct, conv_url=final_url)
                    if final_url:
                        with _ROUTER_LOCK:
                            r.bind_web_url(f"mcp:{ch}", sess_key, final_url)
                    break

                if st in FAILOVER_STATES or st in ("network_error", "timeout", "model_select_failed", "not_ready"):
                    _fail_title = (
                        f"账号 {acct} 未解锁 {eff_target_m}（仅免费 Auto），自动切换至 Pro 账号"
                        if st == "model_select_failed" and PROVIDER == "gemini"
                        else f"账号 {acct} 返回 {st}，尝试切换"
                    )
                    _add_trace(
                        "failover",
                        _fail_title,
                        f"round={round_no}, url={'new' if used_fresh else 'reused'}",
                        status="error",
                        round_no_v=round_no,
                    )

                if st in FAILOVER_STATES:
                    append_account_event({
                        "kind": "call_error",
                        "channel": ch,
                        "account": acct,
                        "state": st,
                        "error_type": "failover_state",
                        "error": f"mcp provider={PROVIDER} channel={ch} state={st}",
                    })
                    p.record_cooldown(acct, st, detail=f"mcp provider={PROVIDER} channel={ch} state={st}")
                    p.reset_account_browser(acct)
                    if acct == bound_acct or pin:
                        p.clear_channel_binding(ch, keep_account=bool(pin))
                    if pin:
                        break
                    continue

                if st == "network_error":
                    append_account_event({
                        "kind": "call_error",
                        "channel": ch,
                        "account": acct,
                        "state": st,
                        "error_type": "network_error",
                        "error": f"mcp provider={PROVIDER} channel={ch} state={st}",
                    })
                    p.record_cooldown(acct, st, detail=f"mcp provider={PROVIDER} channel={ch} state={st}", mins=3.0)
                    p.reset_account_browser(acct)
                    if acct == bound_acct or pin:
                        p.clear_channel_binding(ch, keep_account=bool(pin))
                    if pin:
                        break
                    continue

                if st == "model_select_failed" and PROVIDER == "gemini" and not pin:
                    if acct == bound_acct:
                        p.clear_channel_binding(ch, keep_account=False)
                    continue

                if st == "timeout" and not pin:
                    append_account_event({
                        "kind": "call_error",
                        "channel": ch,
                        "account": acct,
                        "state": st,
                        "error_type": "timeout",
                        "error": f"mcp provider={PROVIDER} channel={ch} state={st}",
                    })
                    p.record_cooldown(acct, "timeout", detail=f"mcp provider={PROVIDER} channel={ch} state={st}", mins=2.0)
                    p.reset_account_browser(acct)
                    if acct == bound_acct:
                        p.clear_channel_binding(ch, keep_account=False)
                    continue

                if st == "not_ready":
                    p.reset_account_browser(acct)
                    if use_url and not sticky_same_url_not_ready_retried:
                        sticky_same_url_not_ready_retried = True
                        # Retry the SAME sticky conv_url once in a fresh browser before discarding thread context.
                        exclude_accts.discard(acct)
                        continue
                    if use_url and not sticky_not_ready_retried:
                        sticky_not_ready_retried = True
                        bound_url = ""
                        if acct == bound_acct:
                            p.clear_channel_binding(ch, keep_account=True)
                        exclude_accts.discard(acct)
                        continue
                    if not pin:
                        if acct == bound_acct:
                            p.clear_channel_binding(ch, keep_account=False)
                        continue

                break
            finally:
                p.release_account_claim(ch, acct)

        if last_state == "model_select_failed" and PROVIDER == "gemini" and not pin and req_model:
            acct_fb = p.reserve_account(ch, exclude=set(extra_exclude or ()), pinned_account="", preferred_account=preferred_acct)
            if acct_fb:
                try:
                    use_url_fb = bound_url if (not force_new_chat and acct_fb == bound_acct and bound_url) else None
                    used_fresh = use_url_fb is None
                    eff_prompt_fb = (
                        turn_prompt + build_long_prompt_tail_dsh_anchor(host, ws_root)
                        if (inject_dsh and attach_turn_anchor and len(turn_prompt) > 1800 and "```tool" not in turn_prompt[-500:])
                        else turn_prompt
                    )
                    b_prompt_fb = f"{reused_anchor}\n\n{eff_prompt_fb}" if (use_url_fb is not None and attach_turn_anchor and reused_anchor) else eff_prompt_fb
                    with _ScopedHeartbeat(progress_phase, acct_fb, round_no):
                        st, md, conv, _last = p.ask_on_account(
                            acct_fb,
                            channel=ch,
                            prompt=b_prompt_fb,
                            url=use_url_fb,
                            timeout=max(30, min(int(timeout or 120), 900)),
                            fresh_prefix=full_fresh_prefix,
                            model=model.strip() or None,
                            think=bool(think),
                            level=level.strip() or None,
                            allow_weak_fallback=True,
                        )
                    tried.append({"account": acct_fb, "state": st})
                    last_state, last_md, last_conv, used_acct = st, md, conv, acct_fb
                    last_meta = dict(_last or {})
                    used_fresh = bool((use_url_fb is None) or last_meta.get("fresh"))
                    if st == "ok":
                        final_url = conv or ("" if used_fresh else use_url_fb) or ""
                        p.update_channel_binding(ch, account=acct_fb, conv_url=final_url)
                        if final_url:
                            with _ROUTER_LOCK:
                                r.bind_web_url(f"mcp:{ch}", sess_key, final_url)
                except Exception:
                    pass
                finally:
                    p.release_account_claim(ch, acct_fb)

        parsed_calls: list[dict[str, Any]] = []
        parse_err = ""
        if last_state == "ok" and last_md:
            try:
                parsed = parse_chatgpt_web_tools(last_md, workspace_root=ws_root)
                parsed_calls = [_serialize_tool_call(tc) for tc in parsed]
            except ValueError as exc:
                parse_err = str(exc)

        sel_meta = (last_meta.get("select") or {}) if isinstance(last_meta, dict) else {}
        task_meta = (last_meta.get("task") or {}) if isinstance(last_meta, dict) else {}
        actual_model = sel_meta.get("model") or req_model or default_model_label or "Default"
        task_mode_on = bool(task_meta.get("task_on")) if task_meta else False

        is_interceptable_refusal = bool(
            last_state == "ok"
            and inject_dsh
            and auto_loop
            and not parsed_calls
            and detect_host_capability_refusal(last_md)
        )
        if last_state == "ok" and not is_interceptable_refusal:
            web_memory.add(mem_path, "user", turn_prompt, acct=used_acct)
            web_memory.add(mem_path, ASSISTANT_ROLE, last_md, acct=used_acct, model=actual_model)
            touched_files = [
                tc["arguments"].get("path") or tc["arguments"].get("glob")
                for tc in parsed_calls
                if tc["arguments"].get("path") or tc["arguments"].get("glob")
            ]
            if touched_files:
                web_memory.add(mem_path, "files", touched_files)
            _append_markdown_history(
                md_path,
                channel=ch,
                account=used_acct,
                conv_url=last_conv or bound_url or "",
                prompt=turn_prompt,
                response=last_md,
                tool_calls=parsed_calls,
            )

        failover_from = ""
        failover_reason = ""
        if preferred_acct and not pin and used_acct and used_acct != preferred_acct:
            failover_from = preferred_acct
            failover_reason = pref_unavailable_reason or next(
                (t["state"] for t in tried if t.get("account") == preferred_acct),
                "unavailable",
            )
        elif len(tried) > 1 and used_acct and tried[0].get("account") != used_acct:
            failover_from = tried[0].get("account", "")
            failover_reason = tried[0].get("state", "")

        return {
            "state": last_state,
            "md": last_md,
            "conv": last_conv or "",
            "acct": used_acct,
            "fresh": used_fresh,
            "seeded": bool(used_fresh and memory_seed),
            "meta": last_meta,
            "model": actual_model,
            "task_mode": task_mode_on,
            "tool_calls": parsed_calls,
            "parse_err": parse_err,
            "tried": tried,
            "failover_from": failover_from,
            "failover_reason": failover_reason,
        }

    def _run_subagent(target_ch: str, sub_prompt: str) -> dict[str, Any]:
        if _subagent_depth >= 1:
            return {"ok": False, "error": "已达到子通道嵌套上限（最多 1 层）"}
        req_ch = sanitize_channel(target_ch) if (target_ch or "").strip().lower() not in ("", "auto", "idle") else ""
        ephemeral = False
        if not req_ch:
            ephemeral = True
            in_flight = set((p.pool_status().get("in_flight") or {}).keys())
            n = 1
            while f"sub-{ch}-{n}" in in_flight:
                n += 1
            req_ch = f"sub-{ch}-{n}"
        elif req_ch == ch:
            return {"ok": False, "error": f"ASK_BOT 不能自我递归调用当前通道 `{ch}`，请传 `auto` 或其他通道名"}
        try:
            sub_res = ask_turn(
                channel=req_ch,
                prompt=sub_prompt,
                target_host=host,
                auto_loop=True,
                max_rounds=_subagent_round_cap(cap_rounds),
                workspace_root=ws_root,
                new_chat=ephemeral,
                clear_memory=ephemeral,
                model=model,
                level=level,
                think=think,
                timeout=timeout,
                pool=p,
                router=r,
                _subagent_depth=_subagent_depth + 1,
            )
            return {
                "ok": bool(sub_res.get("ok")),
                "channel": req_ch,
                "account": sub_res.get("account"),
                "rounds_executed": sub_res.get("rounds_executed", 0),
                "response": (sub_res.get("response") or "")[:4000],
                "error": sub_res.get("error") or "",
            }
        finally:
            if ephemeral:
                p.clear_channel_binding(req_ch, keep_account=False)

    res = _run_web_turn(
        initial_prompt,
        force_new_chat=bool(new_chat),
        seed_enabled=not clear_memory,
        attach_turn_anchor=bool(inject_dsh),
    )
    if res["state"] == "no_accounts":
        if pin:
            _, reason = p.explain_account(pin)
            status = p.pool_status()
            avail = [row["account"] for row in status["accounts"] if row["available_for_mcp"]]
            return {
                "ok": False,
                "provider": PROVIDER,
                "state": "pinned_account_unavailable",
                "channel": ch,
                "pinned_account": pin,
                "unavailable_reason": reason,
                "available_accounts": avail,
                "error": (
                    f"固定绑定账号 `{pin}` 当前不可用（{reason}）。为保持 1 对 1 隔离未自动窜号；"
                    + (f"当前空闲可用账号：{', '.join(avail)}" if avail else f"当前 {DISPLAY_NAME} 池暂无空闲好号。")
                ),
                "tool_calls": [],
                "next_action_hint": (
                    f"【HARD STOP · 严禁未授权切回本地大脑】指定通道 `{ch}` 的固定账号 `{pin}` 不可用（{reason}）。"
                    "请立即停止并向用户报错与汇报池状态、等待用户授权；未获明确允许前严禁本机模型/子代理接管读源码兜底或私自改派其他模型/通道。"
                ),
            }
        status = p.pool_status()
        summary = status.get("unavailable_summary", {})
        summary_str = ", ".join(f"{k}={v}" for k, v in sorted(summary.items())[:6]) or "none"
        return {
            "ok": False,
            "provider": PROVIDER,
            "state": "no_accounts",
            "channel": ch,
            "disk_free_mb": status.get("disk_free_mb", -1),
            "cooldown_accounts": status.get("cooldown_accounts", []),
            "unavailable_summary": summary,
            "error": f"没有可用的空闲健康 {DISPLAY_NAME} 账号（不可用分布：{summary_str}；/tmp free={status.get('disk_free_mb', -1)}MB，请调用 {PROVIDER}_pool_status 查看）",
            "tool_calls": [],
            "next_action_hint": (
                f"【HARD STOP · 严禁未授权切回本地大脑】指定通道 `{ch}`（{DISPLAY_NAME}）当前无可用健康账号。"
                "请立即停止并向用户汇报原始状态与池状态、等待用户授权；未获明确允许前严禁本机模型/子代理接管读源码兜底或私自改派其他模型/通道。"
            ),
        }

    all_tried = list(res["tried"])
    tool_trace: list[dict[str, Any]] = []
    dsh_exec: dict[str, Any] | None = None
    first_seeded = res["seeded"]

    if res["state"] == "ok":
        _add_trace(
            "account",
            f"命中通道 {res['acct']} ({res['model'] or default_model_label})",
            f"{'新建网页会话' if res['fresh'] else '复用网页会话'}"
            + (f" · 从 {res['failover_from']} 容灾切换 ({res['failover_reason']})" if res.get("failover_from") else ""),
            status="ok",
            round_no_v=0,
        )

    if on_progress:
        on_progress({
            "phase": "initial_web_done",
            "account": res.get("acct", ""),
            "rounds_executed": 0,
            "last_tools": [tc.get("name", "") for tc in (res.get("tool_calls") or [])],
            "trace_steps": list(trace_steps),
        })

    refusal_retries = 0
    max_refusal_retries = 2
    downgrade_failover_bonus_used = False
    mid_loop_failover_bonus_used = False
    mid_loop_continuation_tried = False
    overflow_nudge_tried = False
    format_repair_retries = 0
    last_bundle_reinjection = ""
    last_round_sig = ""
    dup_round_streak = 0
    last_tool_md_sig = ""
    dup_md_streak = 0
    round_summaries: list[str] = []
    anti_refusal_exclude: set[str] = set()
    if _is_cancelled():
        res["state"] = "cancelled"
        res["meta"]["error"] = "后台任务已取消"
    elif auto_loop and res["state"] == "ok":
        round_no = 0
        while True:
            if _is_cancelled():
                res["state"] = "cancelled"
                res["meta"]["error"] = "后台任务已取消"
                break
            if res["tool_calls"]:
                if cap_rounds > 0 and round_no >= cap_rounds:
                    break
                round_no += 1
                thought_prose = _extract_non_tool_thought(res.get("md") or "")
                planned_cmds = "\n".join(
                    f"• {tc.get('name', 'TOOL')} {str((tc.get('arguments') or {}).get('command') or (tc.get('arguments') or {}).get('path') or '')[:120]}".strip()
                    for tc in (res.get("tool_calls") or [])[:8]
                )
                _add_trace(
                    "thought",
                    f"第 {round_no} 轮模型思考与调度",
                    (thought_prose + ("\n" + planned_cmds if planned_cmds else "")).strip() or planned_cmds,
                    status="ok",
                    round_no_v=round_no,
                )
                if on_progress:
                    on_progress({
                        "phase": "dsh_exec",
                        "account": res.get("acct", ""),
                        "rounds_executed": round_no,
                        "last_tools": [tc.get("name", "") for tc in (res.get("tool_calls") or [])],
                        "trace_steps": list(trace_steps),
                    })
                with _ScopedHeartbeat("dsh_exec", res.get("acct", ""), round_no):
                    _gw_kw: dict[str, Any] = {
                        "gateway_url": GATEWAY_URL,
                        "session_id": f"mcp-{PROVIDER}-{ch}-{sess_id}",
                        "workspace_root": ws_root,
                        "target_host": host,
                        "subagent_handler": _run_subagent,
                        "inline_threshold": BRIDGE_INLINE_THRESHOLD,
                    }
                    try:
                        if "max_total_chars" in inspect.signature(execute_chatgpt_web_tools_via_gateway).parameters:
                            default_rb = "8000" if PROVIDER == "google" else "11500"
                            round_budget = int(os.environ.get("MCP_BRIDGE_ROUND_MAX_CHARS", default_rb) or default_rb)
                            cap_hi = 8500 if PROVIDER == "google" else max(BRIDGE_INLINE_THRESHOLD, 11500)
                            _gw_kw["max_total_chars"] = max(4000, min(round_budget, cap_hi))
                    except (TypeError, ValueError):
                        pass
                    bundle = execute_chatgpt_web_tools_via_gateway(res["md"], **_gw_kw)
                dsh_title, dsh_detail = _format_dsh_bundle_trace(bundle)
                _add_trace(
                    "tool",
                    dsh_title,
                    dsh_detail,
                    status="ok" if all(item.ok for item in bundle.results) else "error",
                    round_no_v=round_no,
                )
                last_bundle_reinjection = bundle.reinjection or ""
                round_summaries.append(f"[第 {round_no} 轮已执行] {dsh_title}: {dsh_detail[:360]}")
                dsh_exec = {
                    "session_id": bundle.session_id,
                    "request_id": bundle.request_id,
                    "results": [item.__dict__ for item in bundle.results],
                    "reinjection": bundle.reinjection,
                }
                tool_trace.append({
                    "round": round_no,
                    "tools": [c.name for c in bundle.calls],
                    "all_ok": all(item.ok for item in bundle.results),
                    "errors": [item.error for item in bundle.results if not item.ok],
                })
                if not bundle.calls:
                    break
                empty_disc_hint = ""
                if is_empty_discovery_results(bundle.results):
                    repo_hint = "/home/ubuntu/ai-group-chat" if host == "leishen" else ws_root
                    empty_disc_hint = (
                        f"\n[DSH 路径提示] 本轮目录/检索返回为空，仅代表该特定子路径或匹配模式无文件，绝非主机未挂载！"
                        f"主工程源码根目录位于 `{repo_hint}`（全盘 `/` 均可访问），可立即用 `LIST {repo_hint}` 或 `RUN ls -la {repo_hint}` 查看真实目录结构。\n"
                    )
                if "[OVERFLOW_STAGED" in (bundle.reinjection or "") or "round-budget sliced" in (bundle.reinjection or ""):
                    empty_disc_hint += (
                        "\n[DSH 分页提示] 上方较长结果已落盘至 `.overflow_stage`（单轮总回显预算约 11KB，请分批每轮只并发读取 2–4 个文件或分段，每次 `80–120` 行，例如 `READ <staged_path> 1-100`）；"
                        "请直接输出下一批 ```tool 块继续读取正文并完成分析，无需停下来让用户确认或去终端提取。\n"
                    )
                if _is_cancelled():
                    res["state"] = "cancelled"
                    res["meta"]["error"] = "后台任务已取消"
                    break
                cur_round_sig = json.dumps(
                    [{"n": c.name, "a": c.arguments} for c in bundle.calls],
                    sort_keys=True,
                    ensure_ascii=False,
                )
                cur_md_sig = re.sub(r"\s+", " ", (res.get("md") or "").strip())
                if cur_md_sig and cur_md_sig == last_tool_md_sig:
                    dup_md_streak += 1
                else:
                    last_tool_md_sig = cur_md_sig
                    dup_md_streak = 0

                if cur_round_sig and cur_round_sig == last_round_sig:
                    dup_round_streak += 1
                    empty_disc_hint += (
                        "\n[DSH 防重提示] 你本轮输出的 ```tool 指令与上一轮完全相同！请勿重复执行同一条命令；"
                        "若上方结果已落盘至 OVERFLOW_STAGED path，请直接 `READ <staged_path> 1-120` 或换用更精炼参数，或直接总结现有结果结束。\n"
                    )
                else:
                    last_round_sig = cur_round_sig
                    dup_round_streak = 0

                # Hard circuit breaker: stale web bubble echo OR repeated tool calls past warning threshold.
                if dup_md_streak >= 2:
                    _add_trace(
                        "retry",
                        "熔断：连续多轮返回完全相同的网页旧回复，中止死循环并重置通道会话",
                        f"round={round_no} acct={res.get('acct', '')}",
                        status="error",
                        round_no_v=round_no,
                    )
                    if res.get("acct"):
                        p.reset_account_browser(str(res["acct"]))
                    p.clear_channel_binding(ch, keep_account=bool(pin))
                    res["state"] = "stale_repeat_loop"
                    res["conv"] = ""
                    res["meta"]["error"] = (
                        f"{DISPLAY_NAME} 账号 `{res.get('acct', '')}` 连续返回完全相同的旧回复（第 {round_no} 轮），已自动熔断并清理卡死会话，请重试。"
                    )
                    break

                if dup_round_streak >= 3:
                    _add_trace(
                        "retry",
                        "熔断：连续 3 轮工具指令完全重复，停止再执行工具并收敛总结",
                        f"round={round_no}",
                        status="error",
                        round_no_v=round_no,
                    )
                    summary_prompt = (
                        f"[DSH 强制收尾 · 第 {round_no} 轮（连续重复指令熔断）]\n"
                        f"{(bundle.reinjection or '')[:4500]}\n\n"
                        "系统已中止重复工具调用。请立即停止输出任何 ```tool 代码块，直接基于以上及前几轮真实回显总结最终中文结论。"
                    )
                    fin_res = _run_web_turn(
                        summary_prompt,
                        force_new_chat=False,
                        seed_enabled=True,
                        attach_turn_anchor=False,
                        round_no=round_no,
                        progress_phase="web_followup",
                        extra_exclude=(set(anti_refusal_exclude) if anti_refusal_exclude else None),
                    )
                    all_tried.extend(fin_res["tried"])
                    res = fin_res
                    if res["state"] == "ok" and res.get("tool_calls"):
                        res["state"] = "dup_tool_loop"
                        res["meta"]["error"] = f"{DISPLAY_NAME} 在连续 {dup_round_streak} 轮重复工具调用并警告后仍输出重复指令，已强制终止循环。"
                    break

                hit_round_cap = cap_rounds > 0 and round_no >= cap_rounds
                hit_dup_stop = dup_round_streak >= 2
                has_timeout, _ = _bundle_has_timeout_or_fail(bundle.results)
                wrap_prompt = build_followup_wrap_prompt(
                    round_no=round_no,
                    reinjection=bundle.reinjection or "",
                    extra_hint=empty_disc_hint,
                    hit_round_cap=hit_round_cap,
                    cap_rounds=cap_rounds,
                    hit_dup_stop=hit_dup_stop,
                    dup_round_streak=dup_round_streak,
                    has_timeout=has_timeout,
                )
                if on_progress:
                    on_progress({
                        "phase": "web_followup",
                        "account": res.get("acct", ""),
                        "rounds_executed": round_no,
                        "last_tools": [c.name for c in bundle.calls],
                        "trace_steps": list(trace_steps),
                    })
                next_res = _run_web_turn(
                    wrap_prompt,
                    force_new_chat=False,
                    seed_enabled=True,
                    attach_turn_anchor=bool(has_timeout or (round_no >= 4 and round_no % 4 == 0)),
                    round_no=round_no,
                    progress_phase="web_followup",
                    extra_exclude=(set(anti_refusal_exclude) if anti_refusal_exclude else None),
                )
                all_tried.extend(next_res["tried"])
                res = next_res
                if on_progress:
                    on_progress({
                        "phase": "round_done",
                        "account": res.get("acct", ""),
                        "rounds_executed": round_no,
                        "last_tools": [tc.get("name", "") for tc in (res.get("tool_calls") or [])],
                        "trace_steps": list(trace_steps),
                    })
                if res["state"] != "ok":
                    break
                continue

            if (
                inject_dsh
                and round_no > 0
                and not overflow_nudge_tried
                and "[OVERFLOW_STAGED" in (last_bundle_reinjection or "")
                and _looks_like_overflow_stall(res["md"])
            ):
                overflow_nudge_tried = True
                staged_cands = _extract_staged_paths(last_bundle_reinjection, limit=4)
                staged_list = "\n".join(f"READ {sp} 1-100" for sp in staged_cands) if staged_cands else "READ <staged_path> 1-100"
                _add_trace(
                    "retry",
                    "检测到 .overflow_stage 分页提前停顿，自动续接下一批读取",
                    f"round={round_no} staged={len(staged_cands)}",
                    status="ok",
                    round_no_v=round_no,
                )
                nudge_prompt = (
                    "[DSH 自动分页续接 · 勿停顿等待用户确认]\n"
                    "刚才有输出缓存在 `.overflow_stage` 磁盘文件中，无需向用户询问“请继续给出具体分析或修改目标”。"
                    "请立即分批读取最关键的 2–4 个文件（每次只读 80–100 行，避免单轮并发十几条再次超出 11KB 预算）：\n"
                    f"```tool\n{staged_list}\n```\n"
                    f"或直接用 `READ <原始源码路径> <起始行>-<结束行>` 分批（每次 2–4 个）继续完成用户的完整任务：{initial_prompt[:400]}"
                )
                next_res = _run_web_turn(
                    nudge_prompt,
                    force_new_chat=False,
                    seed_enabled=True,
                    attach_turn_anchor=True,
                    round_no=round_no,
                    progress_phase="web_followup",
                    extra_exclude=(set(anti_refusal_exclude) if anti_refusal_exclude else None),
                )
                all_tried.extend(next_res["tried"])
                res = next_res
                if res["state"] != "ok":
                    break
                continue

            unparsed_sig = (
                detect_unparsed_tool_intent(res["md"], res.get("parse_err", ""))
                if (inject_dsh and not res["tool_calls"])
                else ""
            )
            if unparsed_sig and format_repair_retries < 2:
                format_repair_retries += 1
                _add_trace(
                    "retry",
                    f"检测到 ```tool 指令块格式损坏或未解析，自动重试修复 ({format_repair_retries}/2)",
                    unparsed_sig[:200],
                    status="error",
                    round_no_v=round_no,
                )
                repair_prompt = (
                    "[DSH 格式自动重试 · 上一轮 ```tool 指令块未能解析执行]\n"
                    f"检测异常：{unparsed_sig}\n"
                    "原因常见为：把 ```tool 紧跟在中文句号后同一行、添加了 `id=\"...\"` 属性、把多条指令挤在同一行、或末尾缺少独立成行的 ``` 闭合。\n"
                    "请立即只重新输出一个纯净标准的 ` ```tool ` 代码块来完成你刚才想执行的命令（要求：1. 另起新行写 ```tool，禁止加 id= 属性；2. 每行一条 DSH 指令，勿用 Markdown 表格或斜体包裹路径；3. 末行单独写 ``` 闭合；若已有足够实证无需再调用工具，请输出不含 ```tool 块的完整中文终稿）。"
                )
                next_res = _run_web_turn(
                    repair_prompt,
                    force_new_chat=False,
                    seed_enabled=True,
                    attach_turn_anchor=True,
                    round_no=round_no,
                    progress_phase="web_followup",
                    extra_exclude=(set(anti_refusal_exclude) if anti_refusal_exclude else None),
                )
                all_tried.extend(next_res["tried"])
                res = next_res
                if res["state"] != "ok":
                    break
                continue

            refusal_match = detect_host_capability_refusal(res["md"]) if inject_dsh else ""
            if refusal_match and refusal_retries < max_refusal_retries:
                refusal_retries += 1
                cur_acct = str(res.get("acct") or "")
                cur_model = str(res.get("model") or "")
                sel_m = (res.get("meta") or {}).get("select") if isinstance(res.get("meta"), dict) else None
                assumed_no_picker = bool(isinstance(sel_m, dict) and sel_m.get("note") == "no-picker-default")
                downgraded_to_auto = bool(
                    (req_model and cur_model.strip().lower() in ("auto", "fast", "lite", "flash-lite", "自动", "快速", "快捷"))
                    or assumed_no_picker
                )
                _log.warning(
                    "Intercepted host-capability refusal on provider=%s channel=%s acct=%s model=%s retry=%d match=%r",
                    PROVIDER, ch, cur_acct, cur_model, refusal_retries, refusal_match[:120],
                )
                _add_trace(
                    "retry",
                    f"拦截能力误判并注入实测证据重试 ({refusal_retries}/{max_refusal_retries})",
                    refusal_match[:200],
                    status="error",
                    round_no_v=round_no,
                )
                if on_progress:
                    on_progress({
                        "phase": "anti_refusal_retry",
                        "account": cur_acct,
                        "rounds_executed": round_no,
                        "last_tools": ["dsh_ground_truth_correction"],
                        "trace_steps": list(trace_steps),
                    })
                # Mid-loop refusal (after >=1 DSH round): first try continuing inside the active thread without wiping prior rounds.
                if round_no > 0 and not mid_loop_continuation_tried:
                    mid_loop_continuation_tried = True
                    corr_prompt = build_mid_loop_refusal_continuation_prompt(
                        initial_prompt,
                        ws_root,
                        round_no=round_no,
                        last_reinjection=last_bundle_reinjection,
                        target_host=host,
                    )
                    next_res = _run_web_turn(
                        corr_prompt,
                        force_new_chat=False,
                        seed_enabled=True,
                        attach_turn_anchor=True,
                        round_no=round_no,
                        progress_phase="anti_refusal_retry",
                        extra_exclude=(set(anti_refusal_exclude) if anti_refusal_exclude else None),
                    )
                else:
                    # Scrub poisoned URL binding so we never re-enter a refused conversation.
                    p.clear_channel_binding(ch, keep_account=True)
                    if round_no > 0 and not mid_loop_failover_bonus_used:
                        mid_loop_failover_bonus_used = True
                        max_refusal_retries = max(max_refusal_retries, 3)
                    use_exclude: set[str] | None = None
                    if not pin and cur_acct and (downgraded_to_auto or refusal_retries >= 2):
                        anti_refusal_exclude.add(cur_acct)
                        use_exclude = set(anti_refusal_exclude)
                    proof = collect_host_ground_truth(GATEWAY_URL, ws_root, target_host=host)
                    prior_ctx_parts: list[str] = []
                    if round_summaries:
                        prior_ctx_parts.append("\n".join(round_summaries[-6:]))
                    if last_bundle_reinjection:
                        prior_ctx_parts.append(f"[最新一轮真实回显]\n{last_bundle_reinjection[:2200]}")
                    corr_prompt = build_capability_refusal_correction_prompt(
                        initial_prompt,
                        ws_root,
                        proof,
                        target_host=host,
                        prior_rounds_context="\n\n".join(prior_ctx_parts),
                    )
                    next_res = _run_web_turn(
                        corr_prompt,
                        force_new_chat=True,
                        seed_enabled=(round_no > 0),
                        attach_turn_anchor=True,
                        round_no=round_no,
                        progress_phase="anti_refusal_retry",
                        extra_exclude=use_exclude,
                    )
                    if next_res["state"] == "no_accounts" and use_exclude:
                        # Single-account pool or all alternatives unavailable: retry on the original account cleanly.
                        anti_refusal_exclude.clear()
                        next_res = _run_web_turn(
                            corr_prompt,
                            force_new_chat=True,
                            seed_enabled=(round_no > 0),
                            attach_turn_anchor=True,
                            round_no=round_no,
                            progress_phase="anti_refusal_retry",
                        )
                    elif (
                        downgraded_to_auto
                        and not pin
                        and not downgrade_failover_bonus_used
                        and next_res.get("state") == "ok"
                        and next_res.get("acct")
                        and next_res.get("acct") != cur_acct
                    ):
                        downgrade_failover_bonus_used = True
                        max_refusal_retries = 3
                all_tried.extend(next_res["tried"])
                res = next_res
                if res["state"] != "ok":
                    break
                continue
            break
    elif res["state"] == "ok" and res["tool_calls"] and host == "leishen" and execute_on_leishen:
        bundle = execute_chatgpt_web_tools_via_gateway(
            res["md"],
            gateway_url=GATEWAY_URL,
            session_id=f"mcp-{PROVIDER}-{ch}-{sess_id}",
            workspace_root=ws_root,
            target_host=host,
            subagent_handler=_run_subagent,
            inline_threshold=BRIDGE_INLINE_THRESHOLD,
        )
        dsh_exec = {
            "session_id": bundle.session_id,
            "request_id": bundle.request_id,
            "results": [item.__dict__ for item in bundle.results],
            "reinjection": bundle.reinjection,
        }

    final_unparsed = (
        detect_unparsed_tool_intent(res["md"], res.get("parse_err", ""))
        if (inject_dsh and auto_loop and res["state"] == "ok" and not res["tool_calls"])
        else ""
    )
    if final_unparsed and not detect_host_capability_refusal(res["md"]):
        res["state"] = "tool_parse_error"
        res["meta"]["error"] = (
            f"{DISPLAY_NAME} 账号 `{res['acct']}` 回复中的 ```tool 指令块经自动纠偏后仍未能解析执行：{final_unparsed}"
        )

    final_refusal = (
        detect_host_capability_refusal(res["md"])
        if (inject_dsh and res["state"] == "ok" and not res["tool_calls"])
        else ""
    )
    if final_refusal:
        # Never persist or return a poisoned refusal conversation as healthy ok=True.
        p.clear_channel_binding(ch, keep_account=bool(pin))
        res["state"] = "refusal"
        res["conv"] = ""
        res["meta"]["error"] = (
            f"{DISPLAY_NAME} 账号 `{res['acct']}`（模型 {res['model']}）多次拒绝调用主机/DSH 工具"
            f"（已触发实测纠偏与容灾仍未解除）：{final_refusal[:160]}"
        )

    if res["state"] == "cancelled":
        hint = f"通道 `{ch}`（{DISPLAY_NAME}）当前任务已按请求取消。"
    elif res["state"] == "infra_error:disk_full":
        hint = (
            f"【HARD STOP · 宿主磁盘空间不足】指定外部通道 `{ch}`（{DISPLAY_NAME}）触发 ENOSPC，"
            "已保护健康账号未被拉黑冷却；请立即向用户汇报磁盘报错，清理宿主空间后重试。"
        )
    elif res["state"] != "ok":
        hint = (
            f"【HARD STOP · 严禁未授权切回本地大脑】指定外部通道 `{ch}`（{DISPLAY_NAME}）执行失败（state={res['state']}）。"
            "请立即停止并向用户汇报原始报错与池状态、等待用户授权；未获明确允许前严禁本机模型/子代理接管读源码兜底或私自改派其他模型/通道。"
        )
    elif res["state"] == "ok" and not res["tool_calls"]:
        hint = (
            f"已在雷神 DSH 自动闭环完成 {len(tool_trace)} 轮工具执行并返回终稿，本机 App 无需再调用本地工具。"
            if tool_trace
            else "本轮已直接给出完整答复，无需本地工具调用。"
        )
    elif res["tool_calls"] and auto_loop:
        hint = f"自动闭环已执行 {len(tool_trace)} 轮，因达到上限仍留有待执行 tool_calls。"
    elif res["tool_calls"] and host == "thinkbook":
        hint = f"当前为手动模式（auto_loop=False），请执行 tool_calls 并通过同一 channel 发回 {DISPLAY_NAME}。"
    else:
        hint = "已在雷神 :8791 DSH 执行 tool_calls，可直接把 dsh_execution.reinjection 发回继续下一轮。" if dsh_exec else "本轮已结束。"

    total_recs = len([x for x in web_memory.load(str(mem_path)) if x.get("role") in ("user", ASSISTANT_ROLE, "chatgpt", "gemini", "deepseek", "google")])
    # Avoid leaking large DSH raw outputs back into ThinkBook App context once auto_loop already finished.
    returned_dsh_exec = None if (auto_loop and res["state"] == "ok" and not res["tool_calls"]) else dsh_exec
    return {
        "ok": res["state"] == "ok",
        "provider": PROVIDER,
        "state": res["state"],
        "channel": ch,
        "pinned_account": preferred_acct,
        "strict_pin": bool(pin),
        "failover_applied": bool(res["failover_from"]),
        "failover_from": res["failover_from"],
        "failover_reason": res["failover_reason"],
        "project_id": proj_id,
        "session_id": sess_id,
        "account": res["acct"],
        "model": res["model"],
        "task_mode": res["task_mode"],
        "conversation_url": res["conv"],
        "target_host": host,
        "auto_loop": bool(auto_loop),
        "rounds_executed": len(tool_trace),
        "tool_trace": tool_trace,
        "trace_steps": trace_steps,
        "response": res["md"],
        "error": (res["meta"].get("error") or f"{DISPLAY_NAME} 账号 `{res['acct']}` 执行失败（{res['state']}）") if res["state"] != "ok" else "",
        "tool_calls": res["tool_calls"],
        "tool_parse_error": res["parse_err"],
        "dsh_execution": returned_dsh_exec,
        "overflow_staged": overflow_meta,
        "memory_seeded": first_seeded,
        "history_records_count": total_recs,
        "attempts": all_tried,
        "refusal_detected": bool(final_refusal),
        "next_action_hint": hint,
    }


def manage_session(
    *,
    action: str = "list",
    channel: str = "",
    pinned_account: str = "",
    clear_memory: bool = False,
    pool: ChannelAccountPool | None = None,
    router: WebSessionRouter | None = None,
) -> dict[str, Any]:
    p = pool or get_pool()
    r = router or get_router()
    act = (action or "list").strip().lower()
    ch = sanitize_channel(channel) if channel and channel.strip() else ""
    pin = sanitize_pin(pinned_account)

    if act == "list":
        bindings = p.list_bindings()
        if ch:
            with _ROUTER_LOCK:
                sessions = [s.__dict__ for s in r.list_sessions(f"mcp:{ch}")]
            return {"ok": True, "provider": PROVIDER, "channel": ch, "pinned_account": pin, "binding": bindings.get(ch, {}), "sessions": sessions}
        return {"ok": True, "provider": PROVIDER, "bindings": bindings}

    if act in ("reset", "release"):
        if not ch:
            return {"ok": False, "error": f"{act} 需要指定 channel"}
        if clear_memory:
            for stale in (_memory_file(ch, p.state_dir), _history_md_file(ch, p.state_dir)):
                try:
                    if stale.exists():
                        stale.unlink()
                except OSError:
                    pass
        if act == "reset":
            updated = p.clear_channel_binding(ch, keep_account=True)
            return {"ok": True, "provider": PROVIDER, "action": "reset", "channel": ch, "pinned_account": pin, "clear_memory": clear_memory, "binding": updated}
        prev = p.get_channel_binding(ch)
        p.clear_channel_binding(ch, keep_account=False)
        return {"ok": True, "provider": PROVIDER, "action": "release", "channel": ch, "pinned_account": pin, "clear_memory": clear_memory, "released": prev}

    return {"ok": False, "error": f"不支持的 action: {action}（可用: list / reset / release）"}


def get_channel_history(
    *,
    channel: str = DEFAULT_CHANNEL,
    limit: int = 20,
    pool: ChannelAccountPool | None = None,
) -> dict[str, Any]:
    p = pool or get_pool()
    ch = sanitize_channel(channel)
    mem_path = _memory_file(ch, p.state_dir)
    md_path = _history_md_file(ch, p.state_dir)
    recs = web_memory.load(str(mem_path))
    capped = max(1, min(int(limit or 20), 200))
    return {
        "ok": True,
        "provider": PROVIDER,
        "channel": ch,
        "total_records": len(recs),
        "records": recs[-capped:],
        "leishen_markdown_path": str(md_path),
        "markdown_preview": md_path.read_text(encoding="utf-8")[-4000:] if md_path.exists() else "",
    }


def export_all_history(*, pool: ChannelAccountPool | None = None) -> dict[str, Any]:
    p = pool or get_pool()
    mem_dir = p.state_dir / "memory"
    hist_dir = p.state_dir / "history"
    channels: set[str] = set()
    prefix = f"mcp_{PROVIDER}_"
    if mem_dir.is_dir():
        for f in mem_dir.glob(f"{prefix}*.jsonl"):
            channels.add(f.stem[len(prefix):])
    if hist_dir.is_dir():
        for f in hist_dir.glob("*.md"):
            channels.add(f.stem)
    out: dict[str, Any] = {}
    for ch in sorted(channels):
        mem_p = _memory_file(ch, p.state_dir)
        md_p = _history_md_file(ch, p.state_dir)
        out[ch] = {
            "jsonl": mem_p.read_text(encoding="utf-8") if mem_p.exists() else "",
            "markdown": md_p.read_text(encoding="utf-8") if md_p.exists() else "",
        }
    return {"ok": True, "provider": PROVIDER, "channels": out}


def health_check(pool: ChannelAccountPool | None = None, pinned_account: str = "") -> dict[str, Any]:
    p = pool or get_pool()
    gw_ok = False
    gw_detail: Any = None
    dsh_tools_ok = False
    dsh_tools_detail: Any = None
    try:
        st, data = GatewayClient(GATEWAY_URL, timeout=3.0).request("/health", method="GET")
        gw_ok = st == 200 and bool(data.get("ok"))
        gw_detail = data
        st2, data2 = GatewayClient(GATEWAY_URL, timeout=3.0).request("/v1/dsh/health", method="GET")
        dsh_tools_ok = st2 == 200 and bool(data2.get("ok"))
        dsh_tools_detail = data2
    except Exception as exc:  # noqa: BLE001
        gw_detail = gw_detail or str(exc)

    status = p.pool_status()
    avail = [row["account"] for row in status["accounts"] if row["available_for_mcp"]]
    pin = sanitize_pin(pinned_account)
    pin_info: dict[str, Any] | None = None
    if pin:
        ok, reason = p.explain_account(pin)
        pin_info = {"account": pin, "available": ok, "reason": reason}
    pool_ok = status.get("ok") is not False
    out: dict[str, Any] = {
        "ok": pool_ok,
        "provider": PROVIDER,
        "bridge": f"{PROVIDER}-mcp-bridge",
        "dsh_gateway_8791_ok": gw_ok,
        "dsh_gateway_detail": gw_detail,
        "dsh_tools_8792_ok": dsh_tools_ok,
        "dsh_tools_count": (dsh_tools_detail or {}).get("tools_count", 0) if isinstance(dsh_tools_detail, dict) else 0,
        "dsh_tools_detail": dsh_tools_detail,
        "available_accounts_count": len(avail),
        "available_accounts": avail,
        "disk_free_mb": status.get("disk_free_mb", -1),
        "cooldown_accounts": status.get("cooldown_accounts", []),
        "unavailable_summary": status.get("unavailable_summary", {}),
        "reserved_for_slack": status["reserved_for_slack"],
        "warm_browsers": status["warm_browsers"],
    }
    if not pool_ok:
        out["state"] = status.get("state", "pool_degraded")
        out["error"] = status.get("error", f"{PROVIDER} pool_status degraded")
    if pin_info is not None:
        out["pinned"] = pin_info
    return out


def _jobs_file(state_dir: pathlib.Path) -> pathlib.Path:
    return state_dir / "jobs.json"


def _prune_jobs_locked() -> None:
    if len(_JOBS) <= _MAX_FINISHED_JOBS:
        return
    finished = sorted(
        ((jid, float(rec.get("updated_at", 0.0) or 0.0)) for jid, rec in _JOBS.items() if rec.get("status") != "running"),
        key=lambda item: item[1],
    )
    overflow = len(_JOBS) - _MAX_FINISHED_JOBS
    for jid, _ in finished[:max(0, overflow)]:
        _JOBS.pop(jid, None)


def _persist_jobs_snapshot(state_dir: pathlib.Path) -> None:
    with _JOBS_LOCK:
        snap = {}
        recent = sorted(_JOBS.items(), key=lambda item: float(item[1].get("updated_at", 0.0) or 0.0))[-50:]
        for jid, rec in recent:
            snap[jid] = {
                "job_id": rec["job_id"],
                "channel": rec["channel"],
                "status": rec["status"],
                "account": rec.get("account", ""),
                "phase": rec.get("phase", ""),
                "rounds_executed": int(rec.get("rounds_executed", 0) or 0),
                "started_at": float(rec.get("started_at", 0.0) or 0.0),
                "updated_at": float(rec.get("updated_at", 0.0) or 0.0),
                "result": rec.get("result"),
            }
    path = _jobs_file(state_dir)
    tmp = path.with_suffix(".json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _load_persisted_job(state_dir: pathlib.Path, job_id: str) -> dict[str, Any] | None:
    path = _jobs_file(state_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rec = data.get(job_id) if isinstance(data, dict) else None
        return dict(rec) if isinstance(rec, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _format_running_payload(rec: dict[str, Any]) -> dict[str, Any]:
    elapsed = round(max(0.0, time.time() - float(rec.get("started_at", 0.0) or 0.0)), 1)
    rounds_exec = int(rec.get("rounds_executed", 0) or 0)
    jid = str(rec["job_id"])
    return {
        "ok": True,
        "pending": True,
        "provider": PROVIDER,
        "state": "running_async",
        "channel": rec["channel"],
        "job_id": jid,
        "account": rec.get("account", ""),
        "phase": rec.get("phase", "running"),
        "rounds_executed": rounds_exec,
        "elapsed_sec": elapsed,
        "updated_at": round(float(rec.get("updated_at") or rec.get("started_at") or 0.0), 3),
        "last_tools": list(rec.get("last_tools") or []),
        "trace_steps": list(rec.get("trace_steps") or []),
        "poll_tool": f"{PROVIDER}_job_status",
        "recommended_wait_sec": 25,
        "next_action_hint": (
            f"任务仍在雷神端持续自动执行（当前已推进 {rounds_exec} 轮 DSH 工具，耗时 {elapsed}s，phase={rec.get('phase', 'running')}）。"
            f"为避免超时已分段转入后台托管 job_id={jid}；"
            f"请立即且单独调用 `{PROVIDER}_job_status(job_id=\"{jid}\")` 继续分段等待（默认每次 25s；严禁同回合堆叠 `{PROVIDER}_pool_status`）。仅当遇本地隧道瞬断 EOF/connection refused 时重调 `{PROVIDER}_job_status` 最多重试 3 次；若遇 180s 超时/无响应，仅做 1 次 `{PROVIDER}_health` 排查后 Fail-Fast 停机汇报，严禁连环空等。"
        ),
    }


def get_job_status(
    job_id: str,
    *,
    wait_sec: int = 25,
    pool: ChannelAccountPool | None = None,
) -> dict[str, Any]:
    """Query or long-poll a background multi-round ask job without hitting client RPC timeouts."""
    p = pool or get_pool()
    jid = (job_id or "").strip()
    if not jid:
        return {"ok": False, "provider": PROVIDER, "state": "job_not_found", "job_id": "", "error": "缺少 job_id"}

    with _JOBS_LOCK:
        rec = _JOBS.get(jid)
        done_ev = rec.get("done_event") if rec else None
        status = rec.get("status") if rec else None

    if rec is None:
        persisted = _load_persisted_job(p.state_dir, jid)
        if not persisted:
            return {"ok": False, "provider": PROVIDER, "state": "job_not_found", "job_id": jid, "error": f"未找到任务 job_id={jid}"}
        if persisted.get("status") == "running":
            return {
                "ok": False,
                "provider": PROVIDER,
                "state": "job_interrupted",
                "channel": persisted.get("channel", ""),
                "job_id": jid,
                "rounds_executed": int(persisted.get("rounds_executed", 0) or 0),
                "error": f"bridge 服务已重启，后台任务 job_id={jid} 尚未完成即被中断",
            }
        res = persisted.get("result")
        if isinstance(res, dict):
            return dict(res)
        return {"ok": False, "provider": PROVIDER, "state": "job_interrupted", "job_id": jid, "error": f"任务 {jid} 缺少结果记录"}

    wait_val = int(wait_sec if wait_sec is not None else 25)
    if status == "running" and done_ev is not None and wait_val != 0:
        if wait_val < 0:
            done_ev.wait()
        else:
            done_ev.wait(timeout=min(wait_val, 170))

    with _JOBS_LOCK:
        cur = _JOBS.get(jid)
        if cur is None:
            return {"ok": False, "provider": PROVIDER, "state": "job_not_found", "job_id": jid, "error": f"任务 job_id={jid} 已清理"}
        if cur.get("status") == "running":
            return _format_running_payload(cur)
        res = cur.get("result")
        return dict(res) if isinstance(res, dict) else {"ok": False, "provider": PROVIDER, "state": "error", "job_id": jid, "error": "后台任务结果为空"}


def list_jobs(
    *,
    channel: str = "",
    running_only: bool = True,
) -> dict[str, Any]:
    """List tracked background jobs for inspection and recovery."""
    ch = sanitize_channel(channel) if channel and channel.strip() else ""
    now = time.time()
    out: list[dict[str, Any]] = []
    with _JOBS_LOCK:
        for rec in sorted(_JOBS.values(), key=lambda x: float(x.get("updated_at") or 0.0), reverse=True):
            if ch and rec.get("channel") != ch:
                continue
            if running_only and rec.get("status") != "running":
                continue
            cancel_ev = rec.get("cancel_event")
            out.append({
                "job_id": rec["job_id"],
                "channel": rec["channel"],
                "status": rec["status"],
                "cancelling": bool(cancel_ev is not None and cancel_ev.is_set() and rec.get("status") == "running"),
                "account": rec.get("account", ""),
                "phase": rec.get("phase", ""),
                "rounds_executed": int(rec.get("rounds_executed", 0) or 0),
                "elapsed_sec": round(max(0.0, now - float(rec.get("started_at", now) or now)), 1),
                "updated_at": round(float(rec.get("updated_at", 0.0) or 0.0), 3),
            })
    return {"ok": True, "provider": PROVIDER, "jobs": out}


def cancel_job(
    job_id: str = "",
    *,
    channel: str = "",
    reason: str = "cancelled_by_caller",
    wait_sec: float = 0.0,
    pool: ChannelAccountPool | None = None,
) -> dict[str, Any]:
    """Request cooperative cancellation of a running background job by job_id or channel."""
    p = pool or get_pool()
    jid = (job_id or "").strip()
    ch = sanitize_channel(channel) if (channel or "").strip() else ""
    target_recs: list[dict[str, Any]] = []
    found_finished: dict[str, Any] | None = None

    with _JOBS_LOCK:
        if jid:
            rec = _JOBS.get(jid)
            if rec is None:
                return {"ok": False, "provider": PROVIDER, "state": "job_not_found", "job_id": jid, "error": f"未找到任务 job_id={jid}"}
            if rec.get("status") != "running":
                found_finished = rec
            else:
                target_recs.append(rec)
        elif ch:
            for rec in _JOBS.values():
                if rec.get("channel") == ch and rec.get("status") == "running":
                    target_recs.append(rec)
        else:
            return {"ok": False, "provider": PROVIDER, "state": "bad_request", "error": "需要提供 job_id 或 channel"}

        now = time.time()
        for rec in target_recs:
            ev = rec.get("cancel_event")
            if ev is not None:
                ev.set()
            rec["cancel_reason"] = str(reason or "cancelled_by_caller")
            rec["phase"] = "cancelling"
            rec["updated_at"] = now
            if hasattr(p, "mark_channel_job"):
                p.mark_channel_job(
                    rec["channel"],
                    rec["job_id"],
                    account=rec.get("account", ""),
                    rounds_executed=int(rec.get("rounds_executed", 0) or 0),
                    state="cancelling",
                    started_at=float(rec.get("started_at", now) or now),
                )

    if found_finished is not None:
        return {
            "ok": True,
            "provider": PROVIDER,
            "job_id": found_finished["job_id"],
            "channel": found_finished["channel"],
            "state": found_finished.get("status", "completed"),
            "already_finished": True,
        }

    if not target_recs:
        return {"ok": True, "provider": PROVIDER, "channel": ch, "state": "already_idle", "already_idle": True}

    wait_val = max(0.0, min(float(wait_sec or 0.0), 30.0))
    if wait_val > 0.0:
        deadline = time.monotonic() + wait_val
        for rec in target_recs:
            rem = deadline - time.monotonic()
            done_ev = rec.get("done_event")
            if rem > 0 and done_ev is not None:
                done_ev.wait(timeout=rem)

    first = target_recs[0]
    with _JOBS_LOCK:
        cur = _JOBS.get(first["job_id"], first)
        cur_status = str(cur.get("status") or "running")
        done_flag = cur_status != "running"
    return {
        "ok": True,
        "provider": PROVIDER,
        "job_id": first["job_id"],
        "channel": first["channel"],
        "state": cur_status if done_flag else "cancelling",
        "cancelled": done_flag,
        "cancelling": not done_flag,
        "reason": str(reason or "cancelled_by_caller"),
    }


def ask_with_wait(
    *,
    wait_sec: int = 25,
    replace_busy: bool = False,
    pool: ChannelAccountPool | None = None,
    router: WebSessionRouter | None = None,
    **ask_kwargs: Any,
) -> dict[str, Any]:
    """Run unlimited `ask_turn` asynchronously and return early with `job_id` if exceeding `wait_sec`."""
    p = pool or get_pool()
    r = router or get_router()
    ch = sanitize_channel(str(ask_kwargs.get("channel") or ""))
    ask_kwargs["channel"] = ch
    ask_kwargs["pool"] = p
    ask_kwargs["router"] = r

    started_at = time.time()
    job_id = uuid.uuid4().hex[:12]
    done_ev = threading.Event()
    cancel_ev = threading.Event()

    for _busy_try in range(2):
        wait_cancelling_ev: threading.Event | None = None
        preempt_jid = ""
        busy_payload: dict[str, Any] | None = None
        with _JOBS_LOCK:
            existing = next(
                (item for item in _JOBS.values() if item.get("channel") == ch and item.get("status") == "running"),
                None,
            )
            if existing is None:
                _JOBS[job_id] = {
                    "job_id": job_id,
                    "channel": ch,
                    "status": "running",
                    "account": "",
                    "phase": "queued",
                    "rounds_executed": 0,
                    "last_tools": [],
                    "trace_steps": [],
                    "started_at": started_at,
                    "updated_at": started_at,
                    "done_event": done_ev,
                    "cancel_event": cancel_ev,
                    "cancel_reason": "",
                    "result": None,
                }
                _prune_jobs_locked()
                break
            ex_id = str(existing["job_id"])
            ex_cancel_ev = existing.get("cancel_event")
            if _busy_try == 0 and ex_cancel_ev is not None and ex_cancel_ev.is_set():
                wait_cancelling_ev = existing.get("done_event")
            elif _busy_try == 0 and replace_busy:
                preempt_jid = ex_id
            else:
                ex_elapsed = round(max(0.0, time.time() - float(existing.get("started_at", 0.0) or 0.0)), 1)
                busy_payload = {
                    "ok": False,
                    "provider": PROVIDER,
                    "state": "channel_busy",
                    "channel": ch,
                    "active_job_id": ex_id,
                    "account": existing.get("account", ""),
                    "rounds_executed": int(existing.get("rounds_executed", 0) or 0),
                    "elapsed_sec": ex_elapsed,
                    "cancelling": bool(ex_cancel_ev is not None and ex_cancel_ev.is_set()),
                    "poll_tool": f"{PROVIDER}_job_status",
                    "error": f"通道 `{ch}` 已有后台任务运行中（job_id={ex_id}，已跑 {existing.get('rounds_executed', 0)} 轮，耗时 {ex_elapsed}s）",
                    "next_action_hint": f"请先调用 `{PROVIDER}_job_status(job_id=\"{ex_id}\")` 获取当前任务结果，避免同通道并发冲突。",
                }
        if busy_payload is not None:
            return busy_payload
        if preempt_jid:
            cancel_job(preempt_jid, reason="replaced_by_new_request", wait_sec=8.0, pool=p)
            continue
        if wait_cancelling_ev is not None:
            wait_cancelling_ev.wait(timeout=4.0)
            continue

    if hasattr(p, "mark_channel_job"):
        p.mark_channel_job(ch, job_id, state="queued", started_at=started_at)

    def _on_progress(evt: dict[str, Any]) -> None:
        now = time.time()
        with _JOBS_LOCK:
            rec = _JOBS.get(job_id)
            if rec is not None and rec.get("status") == "running":
                if evt.get("account"):
                    rec["account"] = str(evt["account"])
                if "rounds_executed" in evt:
                    rec["rounds_executed"] = int(evt["rounds_executed"] or 0)
                if evt.get("phase"):
                    rec["phase"] = str(evt["phase"])
                if "last_tools" in evt:
                    rec["last_tools"] = list(evt.get("last_tools") or [])
                if isinstance(evt.get("trace_steps"), list):
                    rec["trace_steps"] = list(evt["trace_steps"][-40:])
                rec["updated_at"] = now
                acct_val = rec["account"]
                rnd_val = rec["rounds_executed"]
                ph_val = rec["phase"]
            else:
                acct_val = str(evt.get("account") or "")
                rnd_val = int(evt.get("rounds_executed") or 0)
                ph_val = str(evt.get("phase") or "running")
        if hasattr(p, "mark_channel_job"):
            p.mark_channel_job(
                ch,
                job_id,
                account=acct_val,
                rounds_executed=rnd_val,
                state=ph_val,
                started_at=started_at,
            )

    def _worker() -> None:
        final_status = "completed"
        final_res: dict[str, Any]
        try:
            final_res = ask_turn(**ask_kwargs, on_progress=_on_progress, cancel_event=cancel_ev)
            if isinstance(final_res, dict):
                final_res.setdefault("job_id", job_id)
                final_res.setdefault("elapsed_sec", round(max(0.0, time.time() - started_at), 1))
                if cancel_ev.is_set() or final_res.get("state") == "cancelled":
                    final_status = "cancelled"
        except Exception as exc:  # noqa: BLE001
            _log.exception("background ask_turn failed channel=%s job_id=%s", ch, job_id)
            final_status = "failed"
            with _JOBS_LOCK:
                cur_rnd = int((_JOBS.get(job_id) or {}).get("rounds_executed", 0) or 0)
            final_res = {
                "ok": False,
                "provider": PROVIDER,
                "state": f"error:{type(exc).__name__}",
                "channel": ch,
                "job_id": job_id,
                "rounds_executed": cur_rnd,
                "elapsed_sec": round(max(0.0, time.time() - started_at), 1),
                "error": f"后台任务执行异常：{exc}",
                "next_action_hint": (
                    f"【HARD STOP · 严禁未授权切回本地大脑】指定通道 `{ch}` 后台执行异常（{type(exc).__name__}: {exc}）。"
                    "请立即向用户汇报原始报错与池状态并等待指令。"
                ),
            }
        finally:
            if hasattr(p, "clear_channel_job"):
                p.clear_channel_job(ch, job_id)
        now = time.time()
        with _JOBS_LOCK:
            rec = _JOBS.get(job_id)
            if rec is not None:
                rec["status"] = final_status
                rec["updated_at"] = now
                rec["result"] = final_res
                if isinstance(final_res, dict):
                    rec["rounds_executed"] = int(final_res.get("rounds_executed", rec["rounds_executed"]) or 0)
                    if final_res.get("account"):
                        rec["account"] = str(final_res["account"])
                rec["phase"] = final_status
            _prune_jobs_locked()
        _persist_jobs_snapshot(p.state_dir)
        done_ev.set()

    th = threading.Thread(target=_worker, daemon=True, name=f"mcp-{PROVIDER}-job-{job_id}")
    th.start()

    wait_val = int(wait_sec if wait_sec is not None else 25)
    if wait_val < 0:
        done_ev.wait()
    elif wait_val > 0:
        done_ev.wait(timeout=min(wait_val, 170))
    return get_job_status(job_id, wait_sec=0, pool=p)

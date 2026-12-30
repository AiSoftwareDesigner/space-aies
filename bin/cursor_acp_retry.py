#!/usr/bin/env python3
"""Sit between OpenAB and `agent acp` (Cursor).

- One Slack thread <-> one project under bots/cursor/project-roots/<ts>/ <-> one session cwd.
- Injects rules/TEAM_RULES.md + this thread's THREAD_<ts>_MEMORY.md before every prompt.
- Timeout ladder (acp_common.Turn): Slack note at 1 and 5 min; at 10 min session/cancel,
  then a timeout reply; if the agent ignores cancel for 30 s it is killed (OpenAB respawns
  and session/loads the same Cursor session, so the thread keeps its context).
- Transient cloud/network errors (bidi_append_deadline_exceeded, PING timed out, 5xx, 429...):
  continue the same session after 5/15/45 s.
- Context full / broken session: open a new agent session, map old->new id transparently
  for OpenAB, and resend the prompt with a handoff (last 20 thread messages).
- Errors never reach Slack raw; details go to logs/cursor-adapter.log.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import slack_format  # noqa: E402

import importlib.util
import atexit
import select
import signal

def _load_cursor_runtime():
    rt = Path(__file__).resolve().parent.parent / "bots" / "cursor" / "app_runtime.py"
    spec = importlib.util.spec_from_file_location("cursor_app_runtime", rt)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

CR = None  # lazy-load AFTER EARLY_INIT_ACK

# OpenAB hard-times out waiting for initialize (~few seconds). Cold Cursor Agent
# boot pulls 4+ MCP servers and routinely exceeds that under load.
# EARLY_INIT_ACK: answer initialize on stdout WHILE Popen(node) runs in parallel.
# Spawning node first was still too slow under MCP/CPU load.
INIT_RESULT = {
    "protocolVersion": 1,
    "agentInfo": {"name": "cursor-acp", "version": "0.1.0"},
    "agentCapabilities": {
        "loadSession": True,
        "mcpCapabilities": {"http": True, "sse": True},
        "promptCapabilities": {"audio": False, "embeddedContext": False, "image": True},
        "sessionCapabilities": {"list": {}},
    },
    "authMethods": [{
        "id": "cursor_login",
        "name": "Cursor Login",
        "description": "Authenticate using existing Cursor login credentials. Run agent login first if not logged in.",
    }],
}

WS = Path(os.environ.get("BOTS_SHARED_DIR") or (ac.ROOT / "workspace"))
BOT = "cursor"
TOKEN = "cursor-bot.token"
CANCEL_GRACE = 30
RETRIABLE = ("bidi_append_deadline_exceeded", "PING timed out", "RetriableError")
CONTINUE = (
    "刚才和 Cursor 云端的连接中断了，这一轮没有传完。"
    "请从断点继续完成用户刚才的请求，把完整答复写出来。"
    "不要输出 RetriableError、deadline_exceeded 或 PING timed out。"
)


def log(msg: str) -> None:
    ac.log(msg)


def chunk_text(update: dict) -> str:
    content = update.get("content")
    try:
        import slack_image_upload as up
        return up.content_to_text(content)
    except Exception:
        if isinstance(content, dict):
            return str(content.get("text") or "")
        if isinstance(content, str):
            return content
        return ""


def is_retriable(text: str) -> bool:
    return any(marker in text for marker in RETRIABLE)


def _err_brief(msg: dict) -> str:
    err = msg.get("error") or {}
    data = err.get("data") or {}
    return str(data.get("message") or err.get("message") or err)[:120]


def _session_services_error(msg: dict) -> bool:
    """session/new 的云端抖动错误（可重试），区别于真正的参数错误。"""
    err = msg.get("error")
    if not err:
        return False
    text = json.dumps(err, ensure_ascii=False)
    return ("Failed to initialize session services" in text
            or "Internal error" in text
            or "-32603" in text)


def _err_text(msg: dict | str | None) -> str:
    if msg is None:
        return ""
    if isinstance(msg, str):
        return msg
    err = msg.get("error") if isinstance(msg, dict) else None
    if err:
        return json.dumps(err, ensure_ascii=False)
    return json.dumps(msg, ensure_ascii=False) if isinstance(msg, dict) else str(msg)


def classify_cursor_error(msg: dict | str | None) -> str:
    """Map known Cursor/ACP failures to a stable case id for adaptive handling.

    Cases (switch/case style):
      gateway_auth_invalid  - gateway accepted TCP but rejected auth / pool dead
      session_services      - -32603 Failed to initialize session services
      usage_limit           - You've hit your usage limit
      auth_required         - Authentication required / invalid stored auth
      unpaid_past_due       - unpaid invoice / past_due billing wall
      network_timeout       - TLS hang / aborted / connect timeout
      rate_limit            - 429 / rate limit
      other                 - unknown
    """
    text = _err_text(msg)
    low = text.lower()
    if any(s in text for s in (
        "stored authentication is invalid",
        "Authentication required",
        "Please run 'agent login'",
        "CURSOR_API_KEY",
    )):
        # If we are on gateway route, treat as gateway pool auth failure first.
        if (os.environ.get("CURSOR_ACTIVE_ROUTE") or "").lower() == "gateway":
            return "gateway_auth_invalid"
        return "auth_required"
    if "usage limit" in low or "upgrade your plan" in low or "get cursor pro" in low:
        return "usage_limit"
    if any(s in low for s in ("past_due", "unpaid", "payment failed", "update_payment_method", "invoice")):
        return "unpaid_past_due"
    if "429" in text or "rate limit" in low or "rate_limit" in low:
        return "rate_limit"
    if _session_services_error(msg if isinstance(msg, dict) else {"error": {"message": text}}):
        return "session_services"
    if any(s in low for s in ("timeout", "timed out", "aborted", "econnreset", "econnrefused", "socket disconnected", "ssl_error")):
        return "network_timeout"
    return "other"


def force_route_and_exit(route: str, reason: str) -> None:
    """Ask the next cursor-acp.sh spawn to flip route, then exit so OpenAB respawns."""
    root = Path(__file__).resolve().parent.parent
    path = root / "state" / "cursor" / "FORCE_ROUTE"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(route + "\n", encoding="utf-8")
    log(f"cursor adaptive: FORCE_ROUTE={route} reason={reason}; exiting for respawn")
    raise SystemExit(75)


def text_chunk(session_id, text: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": session_id,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}},
        },
    }



def merge_text_chunks(chunks: list, ctx: dict | None = None) -> list:
    """Join the turn's agent_message_chunk texts into ONE normalized chunk (placed where
    the first text chunk was) so Markdown is fixed across chunk boundaries."""
    texts, first, out = [], None, []
    for chunk in chunks:
        update = (chunk.get("params") or {}).get("update") or {}
        if update.get("sessionUpdate") == "agent_message_chunk":
            texts.append(chunk_text(update))
            if first is None:
                first = len(out)
                out.append(chunk)
            continue
        out.append(chunk)
    if first is None:
        return out
    joined = ac.quiet_slack("".join(texts), ctx=ctx)
    try:
        if joined != ac.DUP_MARKER:
            joined = ac.attach_reply_images(joined, TOKEN)
    except Exception:
        pass
    try:
        joined = slack_format.normalize(joined) if joined != ac.DUP_MARKER else joined
    except Exception:
        pass
    sid = (out[first].get("params") or {}).get("sessionId")
    out[first] = text_chunk(sid, joined)
    return out

def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: cursor_acp_retry.py <agent> [args...]")
    _BOOT_ACKED = os.environ.get("CURSOR_EARLY_INIT_DONE") == "1"
    _BOOT_LIVE_Q = os.environ.get("CURSOR_BOOT_QUEUE") == "1"
    _BOOT_QUEUE: list = []
    if _BOOT_ACKED and not _BOOT_LIVE_Q:
        qf = os.environ.get("CURSOR_EARLY_QUEUE_FILE") or ""
        if qf:
            try:
                _BOOT_QUEUE = json.loads(Path(qf).read_text(encoding="utf-8"))
                Path(qf).unlink(missing_ok=True)
            except Exception as exc:
                sys.stderr.write(f"cursor early queue load failed: {exc!r}\n")
    # Adaptive env:
    # - gateway route: strip proxy so /etc/hosts -> 127.1.1.5 is hit
    # - direct route: KEEP proxy from cursor-acp.sh (api2.cursor.sh direct dial hangs)
    env = os.environ.copy()
    route = (env.get("CURSOR_ACTIVE_ROUTE") or env.get("CURSOR_ROUTE") or "direct").strip().lower()
    if route == "gateway":
        for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env.pop(key, None)
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
    else:
        env.pop("NO_PROXY", None)
        env.pop("no_proxy", None)
        proxy = env.get("https_proxy") or env.get("HTTPS_PROXY") or env.get("BOTS_PROXY") or "http://127.0.0.1:7890"
        for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            env.setdefault(key, proxy)
        env.pop("FORCE_PROC_COMM", None)
        # Keep LD_PRELOAD only if parent set libforce_comm for gateway; strip on direct.
        lp = env.get("LD_PRELOAD") or ""
        if "libforce_comm" in lp:
            env.pop("LD_PRELOAD", None)
    # --- EARLY_INIT_ACK FIRST (before CR/workspace/Popen) ----------------------
    # OpenAB timer starts at cursor-acp.sh spawn. Under 10+ concurrent ACP boots,
    # any work before ACK loses the race → Slack "Timeout waiting for initialize".
    early_up_lock = threading.Lock()
    early_queue: list = []
    early_init_done = threading.Event()
    early_stop = threading.Event()
    proc_holder: dict = {"proc": None}

    def _early_write_up(obj: dict) -> None:
        with early_up_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def _early_read_upstream() -> None:
        while not early_stop.is_set():
            try:
                r, _, _ = select.select([sys.stdin], [], [], 0.05)
            except (ValueError, OSError):
                break
            if not r:
                continue
            line = sys.stdin.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if msg.get("method") == "initialize" and not early_init_done.is_set():
                rid = msg.get("id")
                if rid is not None:
                    _early_write_up({"jsonrpc": "2.0", "id": rid, "result": dict(INIT_RESULT)})
                early_queue.append(msg)
                early_init_done.set()
                log("cursor EARLY_INIT_ACK to OpenAB (before Popen/CR)")
                continue
            early_queue.append(msg)

    if _BOOT_ACKED or _BOOT_LIVE_Q:
        early_queue.extend(_BOOT_QUEUE)
        early_init_done.set()
        log("cursor EARLY_INIT already ACKed by boot shim")
        early_thread = None
    else:
        early_thread = threading.Thread(target=_early_read_upstream, daemon=True, name="early-init")
        early_thread.start()
        if not early_init_done.wait(timeout=8.0):
            log("cursor EARLY_INIT_ACK wait expired; continuing (OpenAB may have timed out)")

    global CR
    if CR is None:
        CR = _load_cursor_runtime()

    log(f"cursor adapter env route={route} proxy={env.get('https_proxy') or '-'} no_proxy={env.get('NO_PROXY') or '-'}")
    argv = list(sys.argv[1:])
    boot_ts = CR.resolve_thread_ts()
    boot_cwd = CR.resolve_project_cwd(thread_ts=boot_ts or "unbound")
    if "--workspace" in argv:
        i = argv.index("--workspace")
        if i + 1 < len(argv):
            argv[i + 1] = boot_cwd
    else:
        argv.extend(["--workspace", boot_cwd])
    log(f"cursor project boot workspace={boot_cwd} thread={boot_ts or 'unbound'}")

    def _spawn_agent() -> None:
        # Serialize cold node+MCP boots — concurrent storms caused init timeouts even with ACK.
        import fcntl
        lock_path = Path(__file__).resolve().parent.parent / "state" / "cursor" / "ACP_SPAWN.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = open(lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            log("cursor ACP spawn lock acquired")
            p = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=sys.stderr,
                env=env,
                bufsize=0,
                start_new_session=True,
            )
            proc_holder["proc"] = p
        finally:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                lock_fh.close()
            except Exception:
                pass

    spawn_thread = threading.Thread(target=_spawn_agent, daemon=True, name="spawn-agent")
    spawn_thread.start()
    spawn_thread.join()
    proc = proc_holder["proc"]
    assert proc is not None
    assert proc.stdin is not None and proc.stdout is not None
    # Keep early reader until init done; then hand stdin to main loop.
    if not early_init_done.is_set():
        early_init_done.wait(timeout=2.0)
    early_stop.set()
    if early_thread is not None:
        early_thread.join(timeout=1.0)

    def _kill_tree(reason: str = "") -> None:
        if proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            log(f"cursor killpg SIGTERM pid={proc.pid} {reason}".strip())
        except (ProcessLookupError, PermissionError, OSError) as exc:
            log(f"cursor killpg failed: {exc!r}")
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                pass

    atexit.register(lambda: _kill_tree("atexit"))
    def _on_sig(signum, _frame):
        _kill_tree(f"signal={signum}")
        raise SystemExit(128 + int(signum))
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, _on_sig)
        except Exception:
            pass

    agent_lock = threading.Lock()
    up_lock = threading.Lock()
    lock = threading.RLock()
    agent_ready = threading.Event()  # real agent finished initialize
    agent_init_id = {"id": None}
    pending_until_ready: list = []  # OpenAB msgs held until agent_ready

    def flush_pending_until_ready() -> None:
        while pending_until_ready and agent_ready.is_set():
            handle_upstream(pending_until_ready.pop(0))

    st = {
        "held_id": None,      # OpenAB's request id for the current prompt
        "session_id": None,   # OpenAB's session id
        "chunks": [],
        "retries": 0,
        "retry_id": None,     # id of our own follow-up prompt / session/new
        "turn": 0,
        "ladder": None,
        "timed_out": False,
        "fresh": False,
        "blocks": [],         # injected prompt blocks of the current turn
        "ctx": {},
        "ids": [],
    }
    alias: dict[str, str] = {}      # OpenAB session id -> agent session id
    reverse: dict[str, str] = {}    # agent session id -> OpenAB session id
    session_params: dict[str, dict] = {}  # OpenAB session id -> {cwd, mcpServers}
    pending_new: dict[str, str] = {}      # request id -> OpenAB session id (session/new upstream)
    pending_load: dict[str, tuple] = {}  # req id -> (orig_req_id, openab_sid, already_acked)
    pending_prompt: dict[str, dict] = {}  # openab sid -> queued session/prompt while session/new runs
    deferred_alloc: dict[str, dict] = {}  # openab sid -> session params; alloc on first prompt
    new_origin: dict[str, any] = {}       # agent request id -> upstream request id
    new_attempts: dict[str, int] = {}     # upstream request id -> session/new attempts

    def write_agent(obj: dict) -> None:
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        with agent_lock:
            proc.stdin.write(data)
            proc.stdin.flush()

    def write_up(obj: dict) -> None:
        # Prefer boot STDOUT_LOCK so initialize ACK and session/update share one mutex.
        lock_obj = up_lock
        try:
            import cursor_acp_boot as boot_mod  # type: ignore
            if getattr(boot_mod, "STDOUT_LOCK", None) is not None:
                lock_obj = boot_mod.STDOUT_LOCK
        except Exception:
            pass
        payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        with lock_obj:
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()

    def agent_sid(sid):
        return alias.get(sid, sid)

    def send_prompt(req_id: str, blocks: list) -> None:
        write_agent({"jsonrpc": "2.0", "id": req_id, "method": "session/prompt",
                     "params": {"sessionId": agent_sid(st["session_id"]), "prompt": blocks}})

    def finish_up(chunks: list, result_msg: dict) -> None:
        """Deliver the turn to OpenAB and reset state. Caller holds lock."""
        held = st["held_id"]
        ids = st["ids"]
        ctx = st.get("ctx") or {}
        st.update(held_id=None, chunks=[], retry_id=None, blocks=[], ids=[])
        if st["ladder"] is not None:
            st["ladder"].stop()
            st["ladder"] = None
        merged = merge_text_chunks(chunks, ctx=ctx)
        for chunk in merged:
            write_up(chunk)
        if any(chunk_text(((c.get("params") or {}).get("update") or {})) == ac.DUP_MARKER for c in merged):
            ac.cleanup_dup_reply(TOKEN, ctx)
        result_msg = dict(result_msg)
        result_msg["id"] = held
        result_msg.pop("error", None)
        result_msg.setdefault("result", {"stopReason": "end_turn"})
        write_up(result_msg)
        try:
            ac.mark_answered(BOT, ids)
        except OSError:
            pass

    def on_ladder_kill(turn: int) -> None:
        with lock:
            if st["turn"] != turn or st["held_id"] is None:
                return
            st["timed_out"] = True
            sid = agent_sid(st["session_id"])
        log("cursor turn hit 10 min, sending session/cancel")
        try:
            write_agent({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        except OSError:
            pass

        def hard_stop() -> None:
            with lock:
                if st["turn"] != turn or st["held_id"] is None:
                    return
                log("cursor agent ignored cancel; replying timeout and restarting agent")
                finish_up([text_chunk(st["session_id"], ac.TIMEOUT_TEXT)], {"jsonrpc": "2.0", "result": {"stopReason": "cancelled"}})
            time.sleep(1)
            proc.kill()  # OpenAB respawns the wrapper and session/loads the same Cursor session

        threading.Timer(CANCEL_GRACE, hard_stop).start()

    rules_seen: set[str] = set()

    def project_cwd_for(sid: str | None = None, ctx: dict | None = None) -> str:
        ts = CR.resolve_thread_ts(sid, ctx)
        root = CR.resolve_project_cwd(session_id=sid, ctx=ctx, thread_ts=ts or None)
        if ts and sid:
            CR.bind_session_meta(sid, ts, root, pid=proc.pid)
            CR.allocate_session(ts, lane="main")
        return root

    def session_params_for(sid: str | None, ctx: dict | None = None, mcp=None) -> dict:
        cwd = project_cwd_for(sid, ctx)
        return {"cwd": cwd, "mcpServers": list(mcp or [])}

    def inject(params: dict) -> dict:
        blocks = params.get("prompt") or []
        full = "\n".join(b.get("text") or "" for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        ctx = ac.sender_context(full)
        ts = ac.thread_ts(ctx)
        rules = ac.rules_block(ts, WS, ctx)
        sid = str(params.get("sessionId") or "")
        # Bind/refresh per-thread project on every prompt (source of truth for thread_ts).
        if ts:
            root = project_cwd_for(sid, ctx)
            prev = (session_params.get(sid) or {}).get("cwd") if sid else None
            if sid:
                session_params[sid] = {
                    "cwd": root,
                    "mcpServers": (session_params.get(sid) or {}).get("mcpServers") or [],
                }
            log(f"cursor project bind thread={ts} root={root} sid={sid or '-'} prev={prev or '-'}")
            # Rebind disabled: cold alloc is deferred until first prompt (correct cwd).
            # A second session/new here doubled the ~20s Cursor cloud cost and caused
            # soft_stall / Request Timeout storms.
        if rules:
            rules = ac.slim_rules(rules, ts, new_session=sid not in rules_seen)
            rules_seen.add(sid)
        if rules:
            params["prompt"] = [{"type": "text", "text": rules + "\n\n"}] + list(blocks)
        return ctx

    def handle_upstream(msg: dict) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        # --- Fast initialize: never make OpenAB wait on cold MCP boot ---
        if method == "initialize":
            rid = msg.get("id")
            # ALWAYS ACK initialize to OpenAB — even on retries.
            # OpenAB can re-send initialize on a wedged pooled connection; skipping
            # the second ACK produces Slack "Timeout waiting for initialize" every ~30s
            # with NO new "spawning agent" log (exact 18:20-18:33 pattern).
            if rid is not None:
                write_up({"jsonrpc": "2.0", "id": rid, "result": dict(INIT_RESULT)})
            if not early_init_done.is_set():
                early_init_done.set()
                log("cursor fast-init ACK to OpenAB; agent init in background")
            else:
                log("cursor initialize re-ACK (retry/wedge); forwarding to agent only")
            agent_init_id["id"] = "cursor-agent-init"
            try:
                fwd = dict(msg)
                fwd["id"] = "cursor-agent-init"
                write_agent(fwd)
            except Exception as exc:
                log(f"cursor fast-init forward failed: {exc!r}")
                agent_ready.set()
            return
        # NEVER block the upstream reader on agent_ready.wait().
        # Blocking here starved the boot queue and made OpenAB/succession think the
        # bot was dead, while prompts sat for ~20s behind real session/new.
        if method in ("session/prompt", "session/cancel", "session/set_config_option"):
            if not agent_ready.is_set():
                log(f"cursor queue until agent ready method={method} (non-blocking)")
                pending_until_ready.append(msg)
                return
        if method == "session/load":
            # Cursor agent acp does not support session/load. ACK OpenAB immediately and
            # defer the real agent session/new until the first prompt (same as session/new)
            # so cwd can include thread_ts from sender_context / session_meta.
            sid = params.get("sessionId")
            params.setdefault("mcpServers", [])
            sp = session_params_for(sid, mcp=params.get("mcpServers") or [])
            if sid:
                session_params[sid] = sp
                deferred_alloc[sid] = dict(sp)
            log(f"cursor session/load project cwd={sp['cwd']} sid={sid} deferred_alloc=1")
            if not msg.get("_boot_acked"):
                write_up({"jsonrpc": "2.0", "id": msg.get("id"), "result": {}})
            if sid and sid in alias:
                log(f"cursor session/load: already mapped {sid} -> {alias[sid]} (acked)")
                return
            log(f"cursor session/load: acked early; waiting for prompt to alloc sid={sid}")
            return
        if method == "session/new":
            params.setdefault("mcpServers", [])
            # ACK OpenAB instantly (boot may already have). Do NOT allocate the real
            # Cursor session yet — cwd is still unbound. First prompt carries thread_ts
            # and triggers a single alloc with the correct project root.
            rid = msg.get("id")
            openab_sid = msg.get("_boot_session_id") or uuid.uuid4().hex
            sp = session_params_for(None, mcp=params.get("mcpServers") or [])
            session_params[openab_sid] = sp
            deferred_alloc[openab_sid] = dict(sp)
            already = bool(msg.get("_boot_acked"))
            if rid is not None and not already:
                write_up({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": openab_sid}})
            log(f"cursor session/new early-ACK openab_sid={openab_sid} boot={already} deferred_alloc=1 cwd={sp['cwd']}")
            return

        def ensure_agent_alloc(openab_sid: str, ctx: dict | None = None, mcp=None) -> bool:
            """Start exactly one real agent session/new for this OpenAB sid. Returns True if still pending."""
            if not openab_sid:
                return False
            if openab_sid in alias:
                return False
            for meta in pending_load.values():
                if isinstance(meta, tuple) and len(meta) >= 2 and meta[1] == openab_sid:
                    return True
            sp = session_params_for(
                openab_sid,
                ctx=ctx,
                mcp=mcp if mcp is not None else (deferred_alloc.get(openab_sid) or {}).get("mcpServers") or [],
            )
            session_params[openab_sid] = sp
            deferred_alloc.pop(openab_sid, None)
            req_id = f"cursor-alloc-{openab_sid[:12]}"
            pending_new[req_id] = json.dumps(sp)
            pending_load[req_id] = (None, openab_sid, True)
            new_origin[req_id] = req_id
            log(f"cursor ensure_agent_alloc sid={openab_sid} cwd={sp['cwd']} req={req_id}")

            def _alloc(rid_=req_id, params_=dict(sp), ready_ev=agent_ready):
                if not ready_ev.wait(timeout=120):
                    log(f"cursor ensure_agent_alloc: agent not ready; drop {rid_}")
                    return
                try:
                    write_agent({"jsonrpc": "2.0", "id": rid_, "method": "session/new", "params": params_})
                except Exception as exc:
                    log(f"cursor ensure_agent_alloc failed: {exc!r}")

            threading.Thread(target=_alloc, daemon=True, name="defer-alloc").start()
            return True

        if method == "session/prompt":
            sid = params.get("sessionId")
            early_blocks = params.get("prompt") or []
            early_full = "\n".join(b.get("text") or "" for b in early_blocks if isinstance(b, dict))
            early_ctx = ac.sender_context(early_full)
            early_ids = ac.message_ids(early_full)
            if ac.already_answered(BOT, early_ids) or ac.side_skip(early_ids) or ac.merge_duplicate(BOT, TOKEN, early_full) \
                    or ac.naming_only(BOT, TOKEN, early_full) or ac.not_addressed(BOT, early_full):
                log(f"cursor dedup skip {early_ids}")
                write_up(text_chunk(sid, ac.DUP_MARKER))
                ac.cleanup_dup_reply(TOKEN, early_ctx)
                write_up({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"stopReason": "end_turn"}})
                return
            if sid and sid not in alias:
                ensure_agent_alloc(sid, ctx=early_ctx, mcp=(session_params.get(sid) or {}).get("mcpServers") or [])
                log(f"cursor session/prompt queued until session/new ready sid={sid}")
                pending_prompt[sid] = msg
                return
            full = early_full
            ids = early_ids
            if ac.wants_thread_call(full):
                reply = ac.serve_thread_call(TOKEN, full) or "呼叫失败：这条消息串里没有其他 bot。"
                ctx = ac.sender_context(full)
                ladder = ac.Turn(TOKEN, ctx).start()
                try:
                    write_up(text_chunk(params.get("sessionId"), reply))
                    write_up({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"stopReason": "end_turn"}})
                finally:
                    ladder.stop()
                log("cursor captain call posted without the model")
                return
            ctx = inject(params)
            with lock:
                if st["ladder"] is not None:
                    st["ladder"].stop()
                st["turn"] += 1
                turn = st["turn"]
                st.update(held_id=msg.get("id"), session_id=params.get("sessionId"), chunks=[], retries=0,
                          retry_id=None, timed_out=False, fresh=False, blocks=list(params.get("prompt") or []),
                          ctx=ctx, ids=ids)
                st["ladder"] = ac.Turn(TOKEN, ctx, on_kill=lambda t=turn: on_ladder_kill(t)).start()
        if isinstance(params, dict) and params.get("sessionId") in alias:
            params["sessionId"] = alias[params["sessionId"]]
            msg["params"] = params
        write_agent(msg)

    def read_upstream() -> None:
        use_boot_q = os.environ.get("CURSOR_BOOT_QUEUE") == "1"
        boot_mod = None
        if use_boot_q:
            try:
                import cursor_acp_boot as boot_mod  # type: ignore
            except Exception as exc:
                log(f"cursor boot queue import failed: {exc!r}")
                use_boot_q = False
        while True:
            if use_boot_q and boot_mod is not None:
                try:
                    item = boot_mod.UPSTREAM_Q.get(timeout=0.5)
                except Exception:
                    continue
                if item is None:
                    break
                try:
                    handle_upstream(item)
                except Exception as exc:
                    ac.detail_log(BOT, f"upstream handler: {exc!r}")
                continue
            line = sys.stdin.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            try:
                handle_upstream(json.loads(stripped))
            except Exception as exc:  # one bad message must not kill the bridge
                ac.detail_log(BOT, f"upstream handler: {exc!r}")
        try:
            proc.stdin.close()
        except OSError:
            pass

    def schedule(delay: float, fn) -> None:
        threading.Timer(delay, fn).start()

    def finish_turn(msg: dict) -> None:
        with lock:
            texts = []
            for chunk in st["chunks"]:
                update = (chunk.get("params") or {}).get("update") or {}
                if update.get("sessionUpdate") == "agent_message_chunk":
                    texts.append(chunk_text(update))
            joined = "".join(texts)
            err = msg.get("error")
            err_text = json.dumps(err, ensure_ascii=False) if err else ""
            if err:
                ac.detail_log(BOT, f"agent error: {err_text}")
            if st["timed_out"]:
                finish_up(list(st["chunks"]) + [text_chunk(st["session_id"], ac.TIMEOUT_TEXT)], msg)
                return
            probe = err_text  # never classify a normal answer by its words
            kind = ac.classify(probe) if probe else "ok"
            if is_retriable(joined):
                kind = "transient"
            if any(s in probe for s in ("Session not found", "sessionId", "Invalid input: expected string, received null", "Invalid params")):
                kind = "context"
            # 1) context full / session unusable -> new agent session + handoff
            if kind == "context" and not st["fresh"]:
                st["fresh"] = True
                st["chunks"] = []
                req = f"cursor-new-{st['turn']}"
                st["retry_id"] = req
                sp = session_params.get(st["session_id"]) or session_params_for(st["session_id"])
                log("cursor session unusable/context full, opening a new agent session")
                write_agent({"jsonrpc": "2.0", "id": req, "method": "session/new", "params": sp})
                return
            # 2) transient -> continue same session after backoff
            if kind == "transient" and st["retries"] < len(ac.BACKOFF):
                wait = ac.BACKOFF[st["retries"]]
                st["retries"] += 1
                st["chunks"] = []
                req = f"cursor-retry-{st['turn']}-{st['retries']}"
                st["retry_id"] = req
                blocks = [{"type": "text", "text": CONTINUE}] if not err else st["blocks"]
                turn = st["turn"]
                log(f"cursor transient error, retry {st['retries']}/{len(ac.BACKOFF)} in {wait}s")

                def go() -> None:
                    with lock:
                        if st["turn"] == turn and st["retry_id"] == req and not st["timed_out"]:
                            send_prompt(req, blocks)
                schedule(wait, go)
                return
            chunks = list(st["chunks"])
            if err or kind in ("context", "transient"):
                human_user = (st.get("ctx") or {}).get("user_id") or ""
                prefix = f"<@{human_user}> " if human_user else ""
                chunks = [text_chunk(st["session_id"], prefix + ac.friendly(probe or "other"))]
            finish_up(chunks, msg)

    def on_new_session(msg: dict) -> None:
        with lock:
            new_sid = ((msg.get("result") or {}).get("sessionId")) or ""
            if not new_sid:
                ac.detail_log(BOT, f"recovery session/new failed: {msg.get('error')}")
                finish_up([text_chunk(st["session_id"], ac.FRIENDLY["context"])], {"jsonrpc": "2.0"})
                return
            old = st["session_id"]
            alias[old] = new_sid
            reverse[new_sid] = old
            ladder = st["ladder"]
            handoff = ac.handoff_block(TOKEN, st["ctx"])
            blocks = [{"type": "text", "text": handoff + "\n\n"}] + st["blocks"]
            req = f"cursor-fresh-{st['turn']}"
            st["retry_id"] = req
            send_prompt(req, blocks)
        if ladder is not None:
            ladder.note(ac.FRESH_NOTE)

    def retry_new(msg: dict, smid: str, sp_json: str | None, load_meta=None) -> bool:
        """session/new failure switch/case.

        1) gateway_auth_invalid / auth_required on gateway -> FORCE_ROUTE=direct + exit
        2) session_services / network_timeout -> backoff retry; after exhausted on gateway -> direct
        3) usage_limit / unpaid_past_due / rate_limit -> do not flip route; let friendly error surface
        4) other -> no adaptive retry here
        """
        if not sp_json:
            return False
        # Success responses must pass through; only real errors enter the switch.
        if not isinstance(msg, dict) or "error" not in msg:
            return False
        case = classify_cursor_error(msg)
        route = (os.environ.get("CURSOR_ACTIVE_ROUTE") or "direct").lower()
        log(f"cursor session/new case={case} route={route} brief={_err_brief(msg)}")

        if case in ("gateway_auth_invalid", "auth_required") and route == "gateway":
            force_route_and_exit("direct", case)
        if case in ("usage_limit", "unpaid_past_due", "rate_limit"):
            return False
        if case not in ("session_services", "network_timeout", "other"):
            # Keep previous behaviour for unknown only when it looks like -32603 family.
            if not _session_services_error(msg):
                return False

        orig = new_origin.get(smid)
        if orig is None:
            return False
        key = str(orig)
        n = new_attempts.get(key, 0)
        if n >= len(ac.BACKOFF):
            new_attempts.pop(key, None)
            if route == "gateway":
                force_route_and_exit("direct", f"{case}-exhausted")
            return False
        n += 1
        new_attempts[key] = n
        rid = f"{smid}#r{n}"
        pending_new[rid] = sp_json
        new_origin[rid] = orig
        if load_meta is not None:
            pending_load[rid] = load_meta
        wait = ac.BACKOFF[n - 1]
        log(f"cursor session/new 失败（{_err_brief(msg)}），{wait}s 后重试 {n}/{len(ac.BACKOFF)} case={case}")
        schedule(wait, lambda: write_agent({"jsonrpc": "2.0", "id": rid, "method": "session/new",
                                            "params": json.loads(sp_json)}))
        return True

    def handle_agent(msg: dict) -> None:
        # Real agent initialize result: swallow (OpenAB already got fast-init) and unblock queue.
        if (not agent_ready.is_set()) and msg.get("id") == agent_init_id.get("id"):
            if "error" in msg:
                log(f"cursor agent initialize error (OpenAB already ACKed): {msg.get('error')}")
            else:
                log("cursor agent initialize complete (background)")
            agent_ready.set()
            flush_pending_until_ready()
            return
        if msg.get("method") == "session/update":
            params = msg.get("params") or {}
            if params.get("sessionId") in reverse:
                params["sessionId"] = reverse[params["sessionId"]]
            update = params.get("update") or {}
            kind = update.get("sessionUpdate")
            # Cursor dumps the entire skills catalog here (often 100KB-1MB+ JSON).
            # Forwarding it fills the OpenAB stdout pipe; boot cannot write initialize
            # ACK → Slack "Timeout waiting for initialize" WHILE the agent is still
            # working (exact 19:21-19:35 pattern on thread 1795339328).
            if kind == "available_commands_update":
                return
            # Cap huge tool payloads (rawOutput / content). A single edit update can be
            # 100KB-1MB+; under STDOUT_LOCK that blocks boot initialize ACK → Slack
            # "Timeout waiting for initialize" while the agent is still working.
            def _cap_str(v, lim=2048):
                if isinstance(v, str) and len(v) > lim:
                    return v[:lim] + f"...[truncated {len(v) - lim} chars]"
                return v

            def _shrink_update(u: dict) -> dict:
                if not isinstance(u, dict):
                    return u
                out = dict(u)
                for k in ("rawOutput", "rawInput", "content", "text", "newText", "oldText"):
                    if k in out:
                        val = out[k]
                        if isinstance(val, dict):
                            out[k] = {ik: _cap_str(iv, 1024) if isinstance(iv, str) else iv
                                      for ik, iv in val.items()}
                        elif isinstance(val, str):
                            out[k] = _cap_str(val, 2048)
                        elif isinstance(val, list):
                            capped = []
                            for item in val[:20]:
                                if isinstance(item, dict):
                                    capped.append({ik: _cap_str(iv, 512) if isinstance(iv, str) else iv
                                                   for ik, iv in item.items()})
                                elif isinstance(item, str):
                                    capped.append(_cap_str(item, 512))
                                else:
                                    capped.append(item)
                            if len(val) > 20:
                                capped.append({"_truncated_items": len(val) - 20})
                            out[k] = capped
                return out

            if kind in ("tool_call", "tool_call_update", "agent_thought_chunk"):
                params["update"] = _shrink_update(update)
                msg = dict(msg)
                msg["params"] = params
            with lock:
                holding = st["held_id"] is not None
                if holding and st["ladder"] is not None:
                    st["ladder"].touch("acp")  # real agent activity keeps the turn alive
                if holding and kind in ("agent_message_chunk", "agent_thought_chunk"):
                    st["chunks"].append(msg)
                    return
            write_up(msg)
            return
        if "id" in msg and "method" not in msg:
            mid = msg.get("id")
            smid = str(mid)
            if smid in pending_load:
                meta = pending_load.pop(smid)
                if len(meta) == 3:
                    orig_id, orig_sid, acked = meta
                else:
                    orig_id, orig_sid = meta[0], meta[1]
                    acked = False
                sp_json = pending_new.pop(smid, None)
                if retry_new(msg, smid, sp_json, (orig_id, orig_sid, acked)):
                    return
                new_origin.pop(smid, None)
                new_sid = ((msg.get("result") or {}).get("sessionId")) or ""
                if new_sid and orig_sid:
                    alias[orig_sid] = new_sid
                    reverse[new_sid] = orig_sid
                    log(f"cursor session/load mapped {orig_sid} -> {new_sid}")
                elif orig_sid:
                    err_detail = f"session/new failed for {orig_sid}: {msg.get('error')}"
                    log(f"cursor session/load {err_detail}")
                    ac.detail_log(BOT, err_detail)
                if not acked and orig_id is not None:
                    write_up({"jsonrpc": "2.0", "id": orig_id, "result": {}})
                queued = pending_prompt.pop(orig_sid, None) if orig_sid else None
                if queued:
                    if new_sid:
                        log(f"cursor flushing queued prompt for {orig_sid}")
                        handle_upstream(queued)
                    else:
                        qid = queued.get("id")
                        err_blob = json.dumps(msg.get("error") or "other", ensure_ascii=False)
                        ac.detail_log(BOT, f"queued prompt aborted for {orig_sid}: {err_blob}")
                        write_up(text_chunk(orig_sid, ac.friendly(err_blob)))
                        if qid is not None:
                            write_up({"jsonrpc": "2.0", "id": qid, "result": {"stopReason": "end_turn"}})
                return
            with lock:
                held, retry_id = st["held_id"], st["retry_id"]
            if held is not None and mid == retry_id and str(mid).startswith("cursor-new-"):
                on_new_session(msg)
                return
            if held is not None and (mid == retry_id or (retry_id is None and mid == held)):
                finish_turn(msg)
                return
            if held is None and str(mid).startswith("cursor-"):
                return  # late answer to a turn we already closed
            if smid in pending_new:
                sp_json = pending_new.pop(smid)
                if retry_new(msg, smid, sp_json):
                    return
                orig_id = new_origin.pop(smid, mid)
                new_attempts.pop(str(orig_id), None)
                sp = json.loads(sp_json)
                sid = (msg.get("result") or {}).get("sessionId")
                if sid:
                    session_params[sid] = sp
                    alias[sid] = sid
                    reverse[sid] = sid
                # Rebind from unbound project: map current OpenAB session to the new agent sid.
                if str(smid).startswith("cursor-rebind-") and sid:
                    openab_sid = st.get("session_id")
                    if openab_sid:
                        alias[openab_sid] = sid
                        reverse[sid] = openab_sid
                        session_params[openab_sid] = sp
                        log(f"cursor rebind mapped {openab_sid} -> {sid} cwd={sp.get('cwd')}")
                if orig_id != mid:
                    out = dict(msg)
                    out["id"] = orig_id
                    write_up(out)
                    return
        write_up(msg)

    def read_agent() -> None:
        while True:
            raw = proc.stdout.readline()
            if not raw:
                break
            stripped = raw.decode(errors="replace").strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError:
                ac.detail_log(BOT, "agent non-JSON: " + stripped[:500])
                continue
            try:
                handle_agent(msg)
            except Exception as exc:
                ac.detail_log(BOT, f"agent handler: {exc!r}")

    # Replay file-based early queue only. Live boot queue is drained by read_upstream.
    if not _BOOT_LIVE_Q:
        for _early_msg in list(early_queue):
            try:
                handle_upstream(_early_msg)
            except Exception as exc:
                log(f"cursor early_queue replay failed: {exc!r}")
        early_queue.clear()

    threading.Thread(target=read_upstream, daemon=True).start()
    downstream = threading.Thread(target=read_agent, daemon=True)
    downstream.start()
    code = proc.wait()
    _kill_tree("proc-wait")
    downstream.join(timeout=2)
    with lock:
        if st["held_id"] is not None:  # agent died mid-turn: still answer OpenAB
            ac.detail_log(BOT, f"agent exited {code} mid-turn")
            finish_up([text_chunk(st["session_id"], ac.FRIENDLY["other"])], {"jsonrpc": "2.0"})
    raise SystemExit(code)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""ACP adapter for chatgpt-codex-new: Codex CLI + App/Project/Session runtime."""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import slack_format  # noqa: E402

ac.home_guard()
os.environ["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "chatgpt-codex-new"
WS = ROOT / "workspace"
STATE = ROOT / "chatgpt-codex-new-sessions.json"
TOKEN_FILE = "chatgpt-codex-new-bot.token"
BOT = "chatgpt-codex-new"
os.environ["OPENAB_BOT"] = BOT
CODEX_BIN = os.environ.get("CODEX_BIN") or str(
    Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")) / ".local/bin/codex"
)


def _load_pkg(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"ccn_{name}", PKG / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ccn_pool from canonical: ONE account pool (chatgpt), never a fork copy
_POOL_DIR = Path(os.environ.get("CHATGPT_POOL_DIR", str(ROOT / "chatgpt"))).resolve()
def _load_pool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ccn_pool", _POOL_DIR / "pool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
AP = _load_pool()
AM = _load_pkg("memory")
AR = _load_pkg("app_runtime")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def read_message():
    while True:
        line = sys.stdin.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            log("skip non-JSON line from OpenAB")


def write_message(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def load_state() -> dict:
    return ac.load_json(STATE)


def save_mapping(session_id: str, conv) -> None:
    ac.update_json(STATE, session_id, conv)


def prompt_text(params: dict) -> str:
    try:
        import slack_attachment
        text, _ = slack_attachment.extract_acp_images_and_download(params)
        if text:
            return text
    except Exception:
        pass
    parts = []
    for block in params.get("prompt") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text") or "")
        elif isinstance(block, str):
            parts.append(block)
    return "\n".join(parts).strip()


def visible_text(text: str) -> str:
    try:
        import ide_catalog
        return ide_catalog.visible_text(text)
    except Exception:
        return ac.visible(text) if hasattr(ac, "visible") else text


def host_prefix() -> str:
    p = ROOT / "host-prefix.txt"
    if p.exists():
        return p.read_text(encoding="utf-8").strip() or "control-node-01"
    return "control-node-01"


# Transient per-account routing failure: lasts minutes, the account is not broken; other accounts work meanwhile.
NET_RE = re.compile(r"workspace routing discovery (?:failed|timed out)", re.I)
# The session outgrew the model context (compaction failed too): continue in a fresh session of the project.
CONTEXT_RE = re.compile(r"context window|contextWindowExceeded|ran out of room", re.I)


def parse_codex(raw: str) -> tuple[str, str]:
    thread_id = ""
    texts: list[str] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ = ev.get("type") or ""
        if typ == "thread.started":
            thread_id = str(ev.get("thread_id") or thread_id)
        if typ in ("agent_message", "message") or ev.get("role") == "assistant":
            content = ev.get("content") or ev.get("text") or ""
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                        texts.append(str(part.get("text") or ""))
                    elif isinstance(part, str):
                        texts.append(part)
            elif content:
                texts.append(str(content))
        if typ == "item.completed":
            item = ev.get("item") or {}
            if item.get("type") == "agent_message":
                texts.append(str(item.get("text") or ""))
        if typ in ("error", "turn.failed"):
            msg = ev.get("message") or (ev.get("error") or {}).get("message") or raw[-500:]
            raise RuntimeError(str(msg))
    body = "\n".join(t for t in texts if t).strip()
    if not body:
        raise ac.EmptyReply(thread_id or "")
    return thread_id, body


def model_ladder() -> list[str]:
    try:
        cfg = AP.load_config()
        if hasattr(AP, "model_ladder"):
            return list(AP.model_ladder(cfg))
        return [str(cfg.get("model") or "gpt-6-luna")]
    except Exception:
        return ["gpt-6-luna"]


def run_codex(session_id: str, text: str) -> str:
    ctx = ac.sender_context(text)
    ts = ac.thread_ts(ctx)
    user = visible_text(text)
    rules = ac.rules_block(ts, WS, ctx)
    prompt = (
        "你是 Slack 里的 ChatGPT-Codex-New。"
        "回复第一句写明这个名字。"
        "禁止输出任何思考过程、阅读流程独白或元话语（严禁以「我先读取」「让我核对」等开头，首句直接给出结论或状态标志）。"
        "只处理这一条消息里 @ 到你的内容。\n\n这一条消息：\n" + user
    )
    base_prompt = prompt
    try:
        if AR.sync_codex_rules():
            log("codex-new rules synced into shared AGENTS.md / skills")
    except Exception as exc:
        log(f"codex-new rules sync failed: {exc!r}")

    AR.ensure_layout()
    lane = (os.environ.get("CODEX_NEW_LANE") or "").strip()
    if not lane:
        try:
            mid = str(ac._ts(ctx.get("message_id")) or "")
        except Exception:
            mid = ""
        lane = mid if (os.environ.get("CODEX_NEW_SIDE") == "1" and mid) else "main"

    slot = AR.allocate_session(ts or session_id, lane=lane)

    def build_prompt(conv_id: str) -> tuple[str, bool]:
        r = AR.slim_rules(rules, ts, new_session=not conv_id) if rules else ""
        return ((r + "\n\n") if r else "") + base_prompt, not conv_id

    ui_proj = AR.ensure_thread_project(ts or session_id, slot)
    log(
        f"codex-new project check thread={ts or '-'} name={ui_proj['name']} "
        f"created={ui_proj['created']} legacy_session_dropped={ui_proj['legacy_session_dropped'] or '-'}"
    )
    prompt, new_session = build_prompt(slot.get("conversation_id") or "")
    prompt = AR.with_reuse_prefix(prompt, bool(slot.get("reused")))
    log(f"codex-new rules slim new_session={new_session} rules_src_chars={len(rules)} prompt_chars={len(prompt)}")
    mem = AM.path(BOT, ac.channel_id(ctx) or "nochan", ts or session_id)
    tkey = f"{ac.channel_id(ctx) or 'nochan'}:{ts}" if ts else session_id
    log(
        f"codex-new start thread={ts or '-'} project={slot['project']} ui_root={ui_proj['root']} "
        f"slot={slot['session_key']} lane={lane} reused={slot['reused']} data_root={AR.DATA_ROOT}"
    )

    if ac.wants_thread_call(text):
        turn = ac.Turn(TOKEN_FILE, ctx).start()
        try:
            return ac.serve_thread_call(TOKEN_FILE, text) or "呼叫失败。"
        finally:
            turn.stop()

    turn = ac.Turn(TOKEN_FILE, ctx).start()
    tried: list[str] = []
    context_reset = False
    last_err: Exception | None = None
    try:
        cfg = AP.load_config()
        while True:
            try:
                picked = AP.pick(tkey, cfg)
            except TypeError:
                picked = AP.pick(ts or "")
            cands = AR.usable_accounts([n for n in (picked or []) if n and n not in tried])
            if not cands:
                if cfg.get("accounts"):
                    raise RuntimeError("ChatGPT-Codex-New 账号池暂无可用账号（额度/冷却）")
                raise RuntimeError("ChatGPT-Codex-New 未配置账号")
            acct = cands[0]
            entry = ""
            try:
                with AR.run_slot(timeout=900) as run_no:
                    env, entry = AR.env_for_account(ac.apply_proxy(os.environ.copy(), "chatgpt"), acct)
                    env["CHATGPT_ACCOUNT_NAME"] = acct
                    log(f"codex-new acct={acct} run_slot={run_no} free_mb={AR.mem_available_mb()} entry={entry}")

                    conv = slot.get("conversation_id") or ""
                    current = prompt
                    if not conv and not AR.project_memory_has_entries(ui_proj["root"]) and AM.load(mem):
                        seed = (AM.seed(mem) or "").strip()
                        if seed:
                            if len(seed) > 24000:
                                seed = seed[-24000:]
                            current = seed + "\n\n【只回答下面这一条新消息。】\n\n" + prompt

                    models = model_ladder()
                    capacity_all = False
                    context_full = False
                    for model in models:
                        cmd = [
                            CODEX_BIN, "exec", "--json", "--skip-git-repo-check",
                            "--dangerously-bypass-approvals-and-sandbox",
                            "-C", ui_proj["root"], "-m", model,
                        ]
                        if conv:
                            cmd.extend(["resume", conv, "-"])
                        else:
                            cmd.append("-")
                        log(
                            f"codex-new acct={acct} model={model} resume={bool(conv)} "
                            f"project={slot['project']} lane={lane}"
                        )
                        code, out, err, timed_out = ac.run_cli(
                            cmd, cwd=str(WS), env=env, turn=turn, input_text=current
                        )
                        if timed_out:
                            raise subprocess.TimeoutExpired(CODEX_BIN, ac.KILL_SEC)
                        raw = (out or "").strip()
                        if code != 0 and not raw:
                            last_err = RuntimeError((err or "codex failed")[-2000:])
                            if conv and CONTEXT_RE.search(str(last_err)):
                                context_full = True
                                break
                            kind = AP.verdict(str(last_err)) if hasattr(AP, "verdict") else ""
                            if kind == "capacity":
                                capacity_all = True
                                log(f"codex-new acct={acct} model={model} capacity, next model")
                                continue
                            break
                        try:
                            new_id, body = parse_codex(raw)
                        except ac.EmptyReply as exc:
                            new_id = str(exc) or conv
                            if new_id and new_id != conv:
                                AR.bind_conversation(ts or session_id, slot["session_key"], new_id)
                                slot["conversation_id"] = new_id
                            raise
                        except RuntimeError as exc:
                            last_err = RuntimeError(f"{exc} {raw[-1200:]}")
                            if conv and CONTEXT_RE.search(str(last_err)):
                                context_full = True
                                break
                            kind = AP.verdict(str(last_err)) if hasattr(AP, "verdict") else ""
                            if kind == "capacity":
                                capacity_all = True
                                log(f"codex-new acct={acct} model={model} capacity, next model")
                                continue
                            break
                        if new_id:
                            AR.bind_conversation(ts or session_id, slot["session_key"], new_id)
                            key = f"{slot['project']}@{slot['session_key']}"
                            save_mapping(key, new_id)
                            save_mapping(session_id, new_id)
                        if hasattr(AP, "record_ok"):
                            AP.record_ok(acct, ts or "")
                        try:
                            AR.append_project_memory(ui_proj["root"], ts or session_id, lane, user, body)
                        except Exception as exc:
                            log(f"project memory append failed: {exc!r}")
                        try:
                            AM.add(mem, "user", user, acct=acct)
                            AM.add(mem, BOT, body, acct=acct)
                        except Exception as exc:
                            log(f"memory add failed: {exc!r}")
                        return body

                    if context_full:
                        if context_reset:
                            raise last_err
                        context_reset = True
                        AR.bind_conversation(ts or session_id, slot["session_key"], "")
                        slot["conversation_id"] = ""
                        prompt, new_session = build_prompt("")
                        log(f"codex-new session {conv} exceeded the context window; new session in project {slot['project']}")
                        continue
                    if last_err and NET_RE.search(str(last_err)):
                        if hasattr(AP, "record_error"):
                            AP.record_error(acct, str(last_err), cooldown_min=15)
                        tried.append(acct)
                        log(f"codex-new acct={acct} routing discovery failed, paused 15 min, next account")
                        continue
                    kind = AP.verdict(str(last_err or "")) if last_err and hasattr(AP, "verdict") else ""
                    if kind in ("quota", "invalid", "rate") or capacity_all:
                        if hasattr(AP, "record_error") and kind in ("quota", "invalid", "rate"):
                            AP.record_error(acct, str(last_err))
                        if kind == "invalid":
                            AR.mark_rejected(acct, str(last_err))
                        tried.append(acct)
                        log(f"codex-new acct={acct} {kind or 'capacity'}, next account")
                        continue
                    if last_err:
                        raise last_err
                    raise RuntimeError("codex-new failed with no detail")
            except TimeoutError as exc:
                last_err = exc
                log(f"codex-new run slot: {exc}")
                return (
                    f"ChatGPT-Codex-New 同时运行的对话已满（上限 {AR.MAX_RUNNING}）或内存不足，等待超时，请稍后再 @。"
                )
            finally:
                if entry:
                    try:
                        AR.writeback_auth(acct, entry)
                    except Exception as exc:
                        log(f"auth writeback failed: {exc!r}")
    finally:
        turn.stop()


def strip_monologue(text: str) -> str:
    if not text:
        return text
    # Strip leading process monologue/meta-talk like "ChatGPT-Codex-New：我先读取..." or "我先核对..."
    pat = r"^(?:ChatGPT-Codex-New[：:]\s*)?(?:我先|让我|正在)(?:读取|核对|查看|检索|阅读|学习)[^\n。！？…]*[。！？…\n\.]+\s*"
    cleaned = re.sub(pat, "", text, count=1)
    return cleaned.strip() if cleaned.strip() else text


def emit_text(session_id: str, text: str) -> None:
    if text != ac.DUP_MARKER:
        try:
            text = strip_monologue(text)
        except Exception:
            pass
        try:
            text = ac.attach_reply_images(text, TOKEN_FILE)
        except Exception:
            pass
        try:
            text = slack_format.normalize(text)
        except Exception:
            pass
    write_message(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                },
            },
        }
    )


def answer(session_id: str, raw_prompt: str) -> str:
    try:
        return run_codex(session_id, raw_prompt)
    except subprocess.TimeoutExpired:
        return ac.TIMEOUT_TEXT
    except ac.EmptyReply:
        return ac.DUP_MARKER
    except Exception as exc:
        ac.detail_log(BOT, f"turn failed: {exc!r}")
        return ac.friendly(exc)


def await_side(ids: list[str]) -> None:
    """The queued copy of a message the side lane is still running: wait for that run instead of
    answering it a second time (shared side_skip only waits 15 s)."""
    deadline = time.time() + ac.SIDE_WAIT
    while time.time() < deadline:
        running = False
        for mid in ids or []:
            found = ac._locate_side(mid)
            if found and found[1].get("status") == "running":
                running = True
        if not running:
            return
        time.sleep(2)



BC_CHANNEL_ID = os.environ.get("OPENAB_BACKCHANNEL_ID", "C0EXAMPLE001")
MAX_BC_TURNS_PER_THREAD = int(os.environ.get("CODEX_MAX_BC_TURNS_PER_THREAD", "6"))
BC_WINDOW_SEC = 6 * 3600
BC_MIN_INTERVAL_SEC = 25.0
BC_SPAM_RE = re.compile(
    r"【成员失能·踢出改派】|修理工旁路·非队长场|新队长接任执行中|【队长追问·催办】（第\s*(?:[2-9]|\d{2,})\s*次",
)


def backchannel_loop_blocked(ctx: dict, raw_prompt: str, check_only: bool = False) -> str:
    """Protect scarce Codex quota from #bot-backchannel bot-to-bot infinite loops.
    NEVER blocks human messages (is_bot=False) or human-facing channels.
    """
    if not isinstance(ctx, dict) or not ctx.get("is_bot"):
        return ""
    if ac.channel_id(ctx) != BC_CHANNEL_ID:
        return ""
    vis = visible_text(raw_prompt)
    if BC_SPAM_RE.search(vis or ""):
        return "bc_meta_spam"
    ts = str(ac.thread_ts(ctx) or ctx.get("thread_ts") or ctx.get("message_id") or "no-ts")
    state_file = Path(AR.STATE_DIR) / "backchannel-turns.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = state_file.with_suffix(".lock")
    now_ts = time.time()
    with open(lock_file, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            data = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
        except Exception:
            data = {}
        threads = data.setdefault("threads", {})
        # prune expired
        for k in list(threads.keys()):
            arr = [t for t in (threads.get(k) or []) if now_ts - float(t) < BC_WINDOW_SEC]
            if arr:
                threads[k] = arr
            else:
                del threads[k]
        hist = threads.get(ts) or []
        if len(hist) >= MAX_BC_TURNS_PER_THREAD:
            return f"bc_cap({len(hist)}>={MAX_BC_TURNS_PER_THREAD})"
        if hist and (now_ts - float(hist[-1])) < BC_MIN_INTERVAL_SEC:
            return f"bc_cooldown({now_ts - float(hist[-1]):.1f}s)"
        if not check_only:
            hist.append(now_ts)
            threads[ts] = hist
            tmp = state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, state_file)
    return ""


def handle(msg: dict) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        write_message(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": 1,
                    "agentInfo": {"name": "chatgpt-codex-new-acp", "version": "0.2.0"},
                    "agentCapabilities": {"loadSession": True},
                },
            }
        )
    elif method == "session/new":
        write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"sessionId": uuid.uuid4().hex}})
    elif method == "session/load":
        write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
    elif method == "session/prompt":
        session_id = params.get("sessionId") or ""
        raw_prompt = prompt_text(params)
        try:
            import importlib
            importlib.reload(ac)
        except Exception:
            pass
        ctx = ac.sender_context(raw_prompt)
        os.environ["OPENAB_USER_TEXT"] = ac.visible(ac.LAST_TEXT)
        ids = ac.message_ids(raw_prompt)
        await_side(ids)
        if (
            ac.already_answered(BOT, ids)
            or ac.side_skip(ids)
            or ac.merge_duplicate(BOT, TOKEN_FILE, raw_prompt)
            or ac.naming_only(BOT, TOKEN_FILE, raw_prompt)
            or ac.not_addressed(BOT, raw_prompt)
        ):
            log(f"{BOT} dedup skip {ids}")
            emit_text(session_id, ac.DUP_MARKER)
            ac.cleanup_dup_reply(TOKEN_FILE, ctx)
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
            return
        bc_reason = backchannel_loop_blocked(ctx, raw_prompt)
        if bc_reason:
            log(f"{BOT} backchannel guard skip ({bc_reason}) thread={ac.thread_ts(ctx)} ids={ids}")
            emit_text(session_id, ac.DUP_MARKER)
            ac.cleanup_dup_reply(TOKEN_FILE, ctx)
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
            return
        text = answer(session_id, raw_prompt)
        text = ac.quiet_slack(text, ctx=ctx)
        emit_text(session_id, text)
        if text == ac.DUP_MARKER:
            ac.cleanup_dup_reply(TOKEN_FILE, ac.sender_context(raw_prompt))
        try:
            ac.mark_answered(BOT, ids)
        except OSError:
            pass
        write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        return
    elif msg_id is not None:
        write_message(
            {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "method not found"}}
        )


def main() -> None:
    WS.mkdir(parents=True, exist_ok=True)
    AR.ensure_layout()
    while True:
        msg = read_message()
        if msg is None:
            break
        try:
            handle(msg)
        except Exception as exc:
            ac.detail_log(BOT, f"handler crash: {exc!r}")
            if isinstance(msg, dict) and msg.get("id") is not None:
                write_message(
                    {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": "adapter error"}}
                )


if __name__ == "__main__":
    main()

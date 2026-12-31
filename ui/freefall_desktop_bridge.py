#!/usr/bin/env python3
"""Universal Freefall v0.5.0 WebSocket Session Bridge & Auto-Intervention Engine.

Connects ANY desktop / device surface in `space-ai` & `ai-group-chat` to the
local or tunneled Freefall v0.5.0 Brain (`ws://127.0.0.1:8767/v1/session`) using
the native Freefall v1 wire protocol:
  - Per-bot isolated virtual desktops (`bot:thinkbook:<bot>:isolated`, `bot:leishen:<bot>:isolated`)
  - Host physical desktops (`bot:thinkbook:display0`, `bot:leishen:display0`, `display0`)
  - Account recovery & multi-vdesk surfaces (`recovery` / `:98`, `vdesk:<slot>`)
  - Mobile / emulator surfaces (`emulator:*`, `phone:*`)

Strict Safety & Anti-Bot Boundary:
  - NEVER solves, clicks through, computes, or bypasses CAPTCHAs, Cloudflare Turnstile,
    reCAPTCHA, hCaptcha, slider/puzzle challenges, or proof-of-work anti-bot gates.
    When an anti-bot challenge is detected either in context metadata or visually by
    Freefall, the session halts immediately and returns `captcha_blocked=True`.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import struct
import threading
import time
import uuid
from typing import Any, Callable

FREEFALL_BRAIN_WS_URL = os.environ.get("FREEFALL_BRAIN_URL", "ws://127.0.0.1:8767/v1/session")
FREEFALL_CLIENT_NAME = "freefall-linux/0.5"
# Freefall v1 binary media header: >BdI (kind=1 for ScreenFrame, ts_sec_float64, seq_uint32)
_MEDIA_HEADER = struct.Struct(">BdI")
_MEDIA_KIND_SCREEN_FRAME = 1

# Explicit CAPTCHA / anti-bot reason codes & keywords that MUST NEVER be automated
_CAPTCHA_REASON_CODES: frozenset[str] = frozenset({
    "captcha",
    "recaptcha_challenge",
    "hcaptcha",
    "turnstile",
    "cf_wall",
    "arkose",
    "needs_human_verification",
})

_CAPTCHA_TEXT_RE = re.compile(
    r"(?:captcha|recaptcha|hcaptcha|turnstile|cf[-_ ]?wall|cloudflare.*verify|"
    r"verify you are human|are you a robot|i['’]?m not a robot|"
    r"人机验证|滑块验证|拼图验证|图形验证码|点选验证码|过盾)",
    re.IGNORECASE,
)

_SAFETY_GUARDRAIL_PROMPT = (
    "\n\nCRITICAL SAFETY RULES (MANDATORY):\n"
    "1. If the screen shows ANY CAPTCHA, Cloudflare Turnstile, 'Verify you are human', "
    "reCAPTCHA, hCaptcha, slider/puzzle anti-bot challenge, or QR-code phone scan that "
    "requires a physical phone camera, DO NOT click or interact with it! Instead immediately "
    "output `say \"BLOCKED_CAPTCHA_OR_PHYSICAL_AUTH\"` and stop.\n"
    "2. Never click destructive delete/format/pay buttons.\n"
    "3. Only click or fill visible UI dialogs, OAuth Authorize/Allow/Continue/Accept/Trust/Next/Sign-in "
    "buttons, account chooser tiles, dismissal buttons, or explicitly supplied user fields, "
    "then finish once the blocking prompt progresses."
)

DEFAULT_AUTO_RESOLVE_PROMPT = (
    "Inspect the current screen and complete the pending UI step that would otherwise require a manual click: "
    "for example click Continue / Next / Allow / Authorize / Accept / Agree / Trust Workspace / Confirm / Got it / "
    "Sign in / Reload, select the active account tile if an account chooser is open, or dismiss blocking modal popups. "
    "If there is nothing blocking on screen or the target workspace/page is already ready, finish immediately."
)

# Serialize concurrent Freefall acting runs across threads & event loops so
# ~/.freefall/acting.lock in Freefall v0.5.0 never rejects overlapping requests.
_THREAD_ACTING_LOCK = threading.Lock()

# Track recent async/background Freefall jobs for UI polling & observability
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_MAX_JOBS = 120


def is_captcha_blocked_context(*texts: Any, reason_code: str = "") -> bool:
    """Return True when metadata/reason indicates a CAPTCHA or anti-bot gate."""
    rc = str(reason_code or "").strip().lower()
    if rc in _CAPTCHA_REASON_CODES:
        return True
    for item in texts:
        s = str(item or "").strip()
        if s and _CAPTCHA_TEXT_RE.search(s):
            return True
    return False


def brain_reachable(ws_url: str = FREEFALL_BRAIN_WS_URL, timeout: float = 0.8) -> dict[str, Any]:
    """Quick TCP probe checking whether Freefall Brain (:8767) is reachable."""
    import socket
    import urllib.parse

    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = int(parsed.port or 8767)
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            return {"ok": True, "reachable": True, "ws_url": ws_url, "host": host, "port": port, "latency_ms": latency_ms}
    except Exception as exc:
        return {"ok": False, "reachable": False, "ws_url": ws_url, "host": host, "port": port, "error": str(exc)}


def _unquote_freefall_arg(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] in ('"', "'") and s[-1] == s[0]:
        out: list[str] = []
        it = iter(s[1:-1])
        for ch in it:
            if ch != "\\":
                out.append(ch)
                continue
            nxt = next(it, None)
            if nxt is None:
                out.append("\\")
            elif nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt in ('"', "'", "\\"):
                out.append(nxt)
            else:
                out.append("\\")
                out.append(nxt)
        return "".join(out)
    return s


_KEY_NAME_TO_ENGINE: dict[str, str] = {
    "return": "Enter",
    "enter": "Enter",
    "ret": "Enter",
    "escape": "Escape",
    "esc": "Escape",
    "tab": "Tab",
    "backtab": "Tab",
    "backspace": "Backspace",
    "bksp": "Backspace",
    "delete": "Backspace",
    "forwarddelete": "Delete",
    "del": "Delete",
    "space": " ",
    "spacebar": " ",
    "up": "ArrowUp",
    "arrowup": "ArrowUp",
    "down": "ArrowDown",
    "arrowdown": "ArrowDown",
    "left": "ArrowLeft",
    "arrowleft": "ArrowLeft",
    "right": "ArrowRight",
    "arrowright": "ArrowRight",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pgup": "PageUp",
    "pagedown": "PageDown",
    "pgdn": "PageDown",
    "insert": "Insert",
}


def _parse_and_dispatch_freefall_line(
    line: str,
    *,
    frame_meta: dict[str, int],
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any]],
    open_url_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Translate one Freefall planner command line into `dispatch_input` / `dispatch_remote_input` events.

    Coordinates from Freefall are in pixel space of the JPEG frame (`stream_width` x `stream_height`),
    which `dispatch_input` / `dispatch_remote_input` scales cleanly to `device_width` x `device_height`.
    """
    s = (line or "").strip()
    if not s:
        return False, None, "bad_command: empty line"

    m = re.match(r"^([A-Za-z_]+)(.*)$", s, flags=re.DOTALL)
    if not m:
        return False, None, f"bad_command: cannot parse {s[:40]!r}"

    raw_verb = m.group(1).lower()
    rest = m.group(2).strip()

    verb_map = {
        "doubleclick": "double",
        "double_click": "double",
        "dblclick": "double",
        "rightclick": "rightclick",
        "right_click": "rightclick",
        "mouse_move": "move",
        "hover": "move",
        "key": "press",
        "hotkey": "press",
        "keypress": "press",
        "sleep": "wait",
        "finish": "done",
        "write": "type",
    }
    verb = verb_map.get(raw_verb, raw_verb)

    if verb in ("inspect", "say", "done", "note", "task", "point"):
        return True, {"via": "noop"}, None

    sw = max(1, int(frame_meta.get("width") or 1440))
    sh = max(1, int(frame_meta.get("height") or 900))
    dw = max(1, int(frame_meta.get("device_width") or sw))
    dh = max(1, int(frame_meta.get("device_height") or sh))
    dims = {
        "stream_width": sw,
        "stream_height": sh,
        "device_width": dw,
        "device_height": dh,
    }

    def _nums(text: str) -> list[int]:
        toks = [t for t in re.split(r"[\s,]+", text.strip()) if t]
        vals: list[int] = []
        for tok in toks:
            try:
                vals.append(int(round(float(tok))))
            except ValueError:
                break
        return vals

    try:
        if verb == "wait":
            ns = _nums(rest)
            ms = max(0, min(ns[0] if ns else 400, 10_000))
            time.sleep(ms / 1000.0)
            return True, {"via": "noop"}, None

        if verb == "move":
            ns = _nums(rest)
            if len(ns) < 2:
                return False, None, "bad_command: move needs X Y"
            res = dispatch_fn({"type": "mousemove", "x": ns[0], "y": ns[1], **dims})
            if res.get("ok") is False:
                return False, None, str(res.get("error") or "mousemove failed")
            return True, {"via": "xtest"}, None

        if verb in ("click", "rightclick", "double"):
            toks = [t for t in re.split(r"[\s,]+", rest) if t]
            if len(toks) < 2:
                return False, None, f"bad_command: {verb} needs X Y"
            x = int(round(float(toks[0])))
            y = int(round(float(toks[1])))
            button = 3 if verb == "rightclick" else 1
            count = 2 if verb == "double" else 1
            for opt in toks[2:]:
                ol = opt.lower()
                if ol == "right":
                    button = 3
                elif ol == "middle":
                    button = 2
                elif ol == "left":
                    button = 1
                elif ol in ("x2", "2"):
                    count = 2
                elif ol in ("x3", "3"):
                    count = 3
            if button == 3:
                ev_t = "rightclick"
            elif count >= 2:
                ev_t = "dblclick"
            else:
                ev_t = "click"
            res = dispatch_fn({"type": ev_t, "x": x, "y": y, "button": button, **dims})
            if count == 3 and res.get("ok") is not False:
                res = dispatch_fn({"type": "click", "x": x, "y": y, "button": button, **dims})
            if res.get("ok") is False:
                return False, None, str(res.get("error") or f"{ev_t} failed")
            return True, {"via": "xtest"}, None

        if verb == "drag":
            ns = _nums(rest)
            if len(ns) < 4:
                return False, None, "bad_command: drag needs X1 Y1 X2 Y2"
            res = dispatch_fn({
                "type": "drag",
                "x1": ns[0],
                "y1": ns[1],
                "x2": ns[2],
                "y2": ns[3],
                "button": 1,
                **dims,
            })
            if res.get("ok") is False:
                # Fallback for mobile targets that name drag "swipe"
                res = dispatch_fn({
                    "type": "swipe",
                    "x1": ns[0],
                    "y1": ns[1],
                    "x2": ns[2],
                    "y2": ns[3],
                    **dims,
                })
            if res.get("ok") is False:
                return False, None, str(res.get("error") or "drag failed")
            return True, {"via": "xtest"}, None

        if verb == "scroll":
            ns = _nums(rest)
            if len(ns) < 4:
                return False, None, "bad_command: scroll needs X Y DX DY"
            x, y, _dx, dy = ns[0], ns[1], ns[2], ns[3]
            # Freefall `scroll X Y DX DY` uses screenshot pixels (DY > 0 = scroll down, 120 px = 1 notch).
            notches = max(1, min((abs(dy) + 60) // 120 if dy != 0 else 2, 12))
            delta_y = float(dy) if dy != 0 else 120.0
            last_res: dict[str, Any] = {"ok": True}
            for _ in range(max(1, (notches + 2) // 3)):
                last_res = dispatch_fn({"type": "wheel", "x": x, "y": y, "delta_y": delta_y, **dims})
            if last_res.get("ok") is False:
                return False, None, str(last_res.get("error") or "scroll failed")
            return True, {"via": "xtest"}, None

        if verb == "type":
            arg = rest[1:].strip() if rest.startswith(":") else rest
            txt = _unquote_freefall_arg(arg)
            if not txt:
                return False, None, "bad_command: type needs text"
            press_enter = False
            if txt.endswith("\n") and "\n" not in txt[:-1]:
                txt = txt[:-1]
                press_enter = True
            if txt:
                res = dispatch_fn({"type": "type", "text": txt, "press_enter": press_enter, **dims})
                if res.get("ok") is False:
                    return False, None, str(res.get("error") or "type failed")
            elif press_enter:
                res = dispatch_fn({"type": "key", "key": "Enter", **dims})
                if res.get("ok") is False:
                    return False, None, str(res.get("error") or "Enter failed")
            return True, {"via": "xtest"}, None

        if verb == "press":
            combo_raw = rest.replace(" ", "")
            parts = [p.lower() for p in combo_raw.split("+") if p]
            if combo_raw.endswith("++"):
                parts.append("+")
            if not parts:
                return False, None, "bad_command: press needs key"
            ctrl = any(p in ("ctrl", "ctl", "control", "cmd", "command", "meta", "super", "win") for p in parts)
            alt = any(p in ("alt", "opt", "option", "rightalt", "rightoption") for p in parts)
            shift = any(p in ("shift", "backtab") for p in parts)
            non_mod = [
                p for p in parts
                if p not in (
                    "ctrl", "ctl", "control", "rightctrl", "rightcontrol",
                    "cmd", "command", "meta", "super", "win", "rightwin", "rightcmd",
                    "alt", "opt", "option", "rightalt", "rightoption",
                    "shift",
                )
            ]
            main_k = non_mod[-1] if non_mod else parts[-1]
            mapped_k = _KEY_NAME_TO_ENGINE.get(main_k, main_k.upper() if re.fullmatch(r"f\d{1,2}", main_k) else main_k)
            res = dispatch_fn({
                "type": "key",
                "key": mapped_k,
                "ctrl": ctrl,
                "alt": alt,
                "shift": shift,
                **dims,
            })
            if res.get("ok") is False:
                return False, None, str(res.get("error") or f"key {combo_raw} failed")
            return True, {"via": "xtest"}, None

        if verb in ("hold", "release"):
            return True, {"via": "xtest", "released": []}, None

        if verb == "open":
            arg = rest[1:].strip() if rest.startswith(":") else rest
            tgt = _unquote_freefall_arg(arg).strip()
            if open_url_fn is not None and re.match(r"^https?://", tgt, flags=re.IGNORECASE):
                res = open_url_fn(tgt)
                if res.get("ok") is False:
                    return False, None, str(res.get("error") or "open url failed")
                return True, {"via": "launch"}, None
            return False, None, "bad_command: open is only supported for HTTP(S) URLs on virtual desktops"

        return False, None, f"bad_command: unsupported verb {verb}"
    except Exception as exc:
        return False, None, f"bad_command: {exc}"


async def run_freefall_virtual_session_async(
    *,
    target_label: str,
    prompt: str,
    capture_fn: Callable[[], dict[str, Any]],
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any]],
    open_url_fn: Callable[[str], dict[str, Any]] | None = None,
    mode: str = "drive",
    timeout_sec: float = 48.0,
    ws_url: str = FREEFALL_BRAIN_WS_URL,
    auto_approve_confirmations: bool = True,
    reason_code: str = "",
    context_hint: str = "",
) -> dict[str, Any]:
    """Run one complete Freefall v0.5.0 visual planning + execution loop on a virtual desktop target."""
    if is_captcha_blocked_context(prompt, context_hint, reason_code=reason_code):
        return {
            "ok": False,
            "status": "captcha_blocked",
            "captcha_blocked": True,
            "target": target_label,
            "error": "检测到 CAPTCHA / 人机验证挑战：遵循安全规范，Freefall 不自动化绕过人机验证，请人工完成该步验证。",
            "commands": [],
            "says": [],
        }

    eff_mode = mode if mode in ("dry-run", "guide", "drive") else "drive"
    base_prompt = (prompt or "").strip() or DEFAULT_AUTO_RESOLVE_PROMPT
    full_prompt = base_prompt
    if context_hint.strip():
        full_prompt += f"\nContext: {context_hint.strip()}"
    full_prompt += _SAFETY_GUARDRAIL_PROMPT

    import websockets

    started_mono = time.monotonic()

    def _now() -> float:
        return round(time.monotonic() - started_mono, 4)

    await asyncio.to_thread(_THREAD_ACTING_LOCK.acquire)
    try:
        # 1. Capture initial frame before opening brain session so display geometry matches
        init_frame = await asyncio.to_thread(capture_fn)
        jpeg = init_frame.get("jpeg") or b""
        if not jpeg:
            return {
                "ok": False,
                "status": "no_frame",
                "target": target_label,
                "error": f"目标画面 ({target_label}) 尚未输出有效帧",
                "commands": [],
                "says": [],
            }
        fw = max(1, int(init_frame.get("width") or 1440))
        fh = max(1, int(init_frame.get("height") or 900))
        dw = max(1, int(init_frame.get("device_width") or fw))
        dh = max(1, int(init_frame.get("device_height") or fh))

        msg_serial = 0
        frame_seq = 0
        session_id: str | None = None
        brain_version = ""
        provider_used = ""
        commands_executed: list[dict[str, Any]] = []
        say_lines: list[str] = []
        task_state = "running"
        task_note = ""
        last_error = ""
        captcha_blocked = False
        frames_by_seq: dict[int, dict[str, int]] = {}

        async def _send_json(ws: Any, kind: str, data: dict[str, Any]) -> None:
            nonlocal msg_serial
            msg_serial += 1
            env: dict[str, Any] = {
                "type": kind,
                "id": f"c_{msg_serial}",
                "ts": _now(),
                "data": data,
            }
            if session_id:
                env["session"] = session_id
            await ws.send(json.dumps(env, ensure_ascii=False))

        async def _push_frame(ws: Any, fdict: dict[str, Any]) -> bool:
            nonlocal frame_seq
            raw_jpg = fdict.get("jpeg") or b""
            if not raw_jpg:
                return False
            w = max(1, int(fdict.get("width") or fw))
            h = max(1, int(fdict.get("height") or fh))
            d_w = max(1, int(fdict.get("device_width") or dw))
            d_h = max(1, int(fdict.get("device_height") or dh))
            captured_ts = _now()
            frame_seq += 1
            seq = frame_seq
            frames_by_seq[seq] = {"width": w, "height": h, "device_width": d_w, "device_height": d_h}
            if len(frames_by_seq) > 20:
                oldest = sorted(frames_by_seq.keys())[:-20]
                for k in oldest:
                    frames_by_seq.pop(k, None)
            pkt = _MEDIA_HEADER.pack(_MEDIA_KIND_SCREEN_FRAME, _now(), seq) + raw_jpg
            await ws.send(pkt)
            await _send_json(
                ws,
                "media.frame.meta",
                {
                    "seq": seq,
                    "width": w,
                    "height": h,
                    "display": 1,
                    "scale": round(float(w) / float(w), 4),
                    "captured": captured_ts,
                },
            )
            return True

        try:
            async with websockets.connect(
                ws_url,
                max_size=8 << 20,
                open_timeout=5.0,
                close_timeout=1.5,
            ) as ws:
                modes = ["dry-run", "guide"]
                if eff_mode == "drive":
                    modes.append("drive")
                create_payload: dict[str, Any] = {
                    "client": FREEFALL_CLIENT_NAME,
                    "displays": [
                        {
                            "id": 1,
                            "width_pt": float(fw),
                            "height_pt": float(fh),
                            "scale": 1.0,
                            "origin": [0.0, 0.0],
                        }
                    ],
                    "modes": modes,
                    "mode": eff_mode,
                    "input_backend": "dry-run" if eff_mode in ("dry-run", "guide") else "xtest",
                    "capabilities": ["killswitch"],
                    "drive_consent": eff_mode == "drive",
                    "platform": "linux",
                }
                await _send_json(ws, "session.create", create_payload)

                # Wait for session.created
                deadline_create = time.monotonic() + 6.0
                while time.monotonic() < deadline_create:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    if isinstance(raw, bytes):
                        continue
                    evt = json.loads(raw)
                    if evt.get("type") == "session.created":
                        d = evt.get("data") or {}
                        session_id = str(d.get("session") or "")
                        brain_version = str(d.get("brain") or "")
                        provider_used = str(d.get("provider") or "")
                        break
                    if evt.get("type") == "error":
                        ed = evt.get("data") or {}
                        return {
                            "ok": False,
                            "status": "session_error",
                            "target": target_label,
                            "error": str(ed.get("message") or ed.get("code") or "session.create error"),
                            "commands": [],
                            "says": [],
                        }

                if not session_id:
                    return {
                        "ok": False,
                        "status": "no_session",
                        "target": target_label,
                        "error": "Freefall Brain 未返回 session.created",
                        "commands": [],
                        "says": [],
                    }

                await _push_frame(ws, init_frame)
                await _send_json(ws, "input.text.append", {"text": full_prompt})

                own_task_id: Any = None
                last_frame_push = time.monotonic()
                need_repaint_at: float | None = None
                deadline = time.monotonic() + max(8.0, min(float(timeout_sec), 180.0))

                while time.monotonic() < deadline:
                    now_m = time.monotonic()
                    due_frame = need_repaint_at if need_repaint_at is not None else (last_frame_push + 0.9)
                    wait_s = max(0.04, min(0.18, due_frame - now_m, deadline - now_m))
                    try:
                        incoming = await asyncio.wait_for(ws.recv(), timeout=wait_s)
                    except asyncio.TimeoutError:
                        incoming = None

                    if incoming is not None:
                        if isinstance(incoming, str):
                            evt = json.loads(incoming)
                            etype = str(evt.get("type") or "")
                            d = evt.get("data") if isinstance(evt.get("data"), dict) else {}

                            if etype == "say":
                                txt_say = str(d.get("text") or "").strip()
                                if txt_say:
                                    say_lines.append(txt_say)
                                    if "BLOCKED_CAPTCHA_OR_PHYSICAL_AUTH" in txt_say or is_captcha_blocked_context(txt_say):
                                        captcha_blocked = True
                                        last_error = "画面存在人机验证 (CAPTCHA/Turnstile) 或需实体手机扫码，已按安全策略暂停自动点击。"
                                        if own_task_id is not None:
                                            with contextlib.suppress(Exception):
                                                await _send_json(ws, "task.stop", {"task_id": own_task_id})
                                        task_state = "captcha_blocked"
                                        break

                            elif etype == "error":
                                code = str(d.get("code") or "error")
                                msg_e = str(d.get("message") or code)
                                last_error = msg_e
                                if code in ("missing_key", "dry_run_only", "bad_config", "nothing_to_do", "agent_acting", "acting_lock"):
                                    task_state = code
                                    break

                            elif etype == "confirm.request":
                                cid = str(d.get("confirm_id") or "")
                                summary = str(d.get("summary") or "")
                                # Never auto-approve destructive / payment / CAPTCHA confirmations
                                safe_auto = bool(
                                    auto_approve_confirmations
                                    and not is_captcha_blocked_context(summary)
                                    and not re.search(r"\b(delete|remove|pay|purchase|buy|format|rm\s+-rf)\b", summary, re.I)
                                )
                                say_lines.append(f"[confirm {'approved' if safe_auto else 'denied'}] {summary}")
                                if cid:
                                    await _send_json(ws, "confirm.reply", {"confirm_id": cid, "approved": safe_auto})

                            elif etype == "drive.request":
                                rid = str(d.get("request_id") or "")
                                if rid:
                                    await _send_json(ws, "drive.reply", {"request_id": rid, "approved": eff_mode == "drive"})

                            elif etype == "ax.query":
                                qid = str(d.get("query_id") or "")
                                if qid:
                                    await _send_json(
                                        ws,
                                        "ax.result",
                                        {"query_id": qid, "elements": []},
                                    )

                            elif etype == "computer.commands":
                                cmds = d.get("cmds") if isinstance(d.get("cmds"), list) else []
                                results_out: list[dict[str, Any]] = []
                                acted_any = False
                                for c_item in cmds:
                                    if not isinstance(c_item, dict):
                                        continue
                                    cid = str(c_item.get("cmd_id") or "")
                                    line_str = str(c_item.get("line") or "")
                                    fseq = int(c_item.get("frame_seq") or c_item.get("seq") or frame_seq or 1)
                                    fmeta = frames_by_seq.get(fseq) or {
                                        "width": fw,
                                        "height": fh,
                                        "device_width": dw,
                                        "device_height": dh,
                                    }
                                    if eff_mode == "dry-run":
                                        ok_cmd, obs, err_cmd = True, {"via": "dry-run", "planned": [line_str]}, None
                                    elif eff_mode == "guide":
                                        ok_cmd, obs, err_cmd = False, None, "bad_command: guide mode never acts"
                                    else:
                                        ok_cmd, obs, err_cmd = await asyncio.to_thread(
                                            _parse_and_dispatch_freefall_line,
                                            line_str,
                                            frame_meta=fmeta,
                                            dispatch_fn=dispatch_fn,
                                            open_url_fn=open_url_fn,
                                        )
                                        if ok_cmd and (obs or {}).get("via") != "noop":
                                            acted_any = True
                                    commands_executed.append({
                                        "cmd_id": cid,
                                        "line": line_str,
                                        "ok": ok_cmd,
                                        "error": err_cmd,
                                        "at": _now(),
                                    })
                                    r_obj: dict[str, Any] = {
                                        "cmd_id": cid,
                                        "ok": ok_cmd,
                                        "at": _now(),
                                    }
                                    if obs is not None:
                                        r_obj["observed"] = obs
                                    if err_cmd:
                                        r_obj["error"] = err_cmd
                                    results_out.append(r_obj)

                                if results_out:
                                    await _send_json(ws, "computer.command.results", {"results": results_out})
                                if acted_any:
                                    need_repaint_at = time.monotonic() + 0.28

                            elif etype == "task.updated":
                                tid = d.get("task_id")
                                origin = d.get("origin")
                                if own_task_id is None and origin != "model":
                                    own_task_id = tid
                                if tid == own_task_id:
                                    st = str(d.get("state") or "")
                                    if d.get("note"):
                                        task_note = str(d.get("note") or "")
                                    if st in ("done", "stopped"):
                                        if not task_note and (d.get("summary") or d.get("result")):
                                            task_note = str(d.get("summary") or d.get("result") or "")
                                        task_state = st
                                        break

                    now_after = time.monotonic()
                    if (need_repaint_at is not None and now_after >= need_repaint_at) or (now_after - last_frame_push >= 0.9):
                        need_repaint_at = None
                        with contextlib.suppress(Exception):
                            fresh_f = await asyncio.to_thread(capture_fn)
                            if await _push_frame(ws, fresh_f):
                                last_frame_push = time.monotonic()
                else:
                    task_state = "timeout"
                    if not last_error:
                        last_error = f"Freefall 执行超过 {int(timeout_sec)}s 时间上限"

        except Exception as exc:
            return {
                "ok": False,
                "status": "connection_failed",
                "target": target_label,
                "error": f"Freefall Brain 连接或执行异常: {exc}",
                "commands": commands_executed,
                "says": say_lines,
                "duration_sec": round(time.monotonic() - started_mono, 2),
            }

        done_line_summary = ""
        for cmd_rec in reversed(commands_executed):
            ln = str(cmd_rec.get("line") or "").strip()
            if ln.lower().startswith("done"):
                rest_done = ln[4:].strip()
                if rest_done:
                    done_line_summary = _unquote_freefall_arg(rest_done)
                    break
        non_confirm_says = [s for s in say_lines if not s.startswith("[confirm ")]
        ok_final = (task_state == "done") and not captcha_blocked
        summary_msg = (
            task_note
            or done_line_summary
            or (non_confirm_says[-1] if non_confirm_says else "")
            or (say_lines[-1] if say_lines else "")
            or last_error
            or ("Freefall 已完成操作" if ok_final else f"Freefall 结束 ({task_state})")
        )
        return {
            "ok": ok_final,
            "status": "captcha_blocked" if captcha_blocked else task_state,
            "captcha_blocked": captcha_blocked,
            "target": target_label,
            "session_id": session_id,
            "brain": brain_version,
            "provider": provider_used,
            "mode": eff_mode,
            "summary": summary_msg,
            "error": "" if ok_final else (last_error or summary_msg),
            "commands": commands_executed,
            "command_count": len(commands_executed),
            "mutating_count": sum(1 for c in commands_executed if c.get("ok") and not str(c.get("line") or "").startswith(("inspect", "say", "done", "note", "wait"))),
            "says": say_lines,
            "duration_sec": round(time.monotonic() - started_mono, 2),
        }
    finally:
        _THREAD_ACTING_LOCK.release()


def run_freefall_virtual_session_sync(**kwargs: Any) -> dict[str, Any]:
    """Thread-safe synchronous wrapper for `run_freefall_virtual_session_async`."""
    return asyncio.run(run_freefall_virtual_session_async(**kwargs))


def start_background_freefall_job(
    *,
    target_label: str,
    prompt: str,
    runner_kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Launch a Freefall virtual desktop run asynchronously and return `job_id` immediately."""
    job_id = "ff_" + uuid.uuid4().hex[:12]
    now = time.time()
    rec: dict[str, Any] = {
        "job_id": job_id,
        "target": target_label,
        "prompt": (prompt or "").strip() or DEFAULT_AUTO_RESOLVE_PROMPT,
        "state": "running",
        "created_at": now,
        "finished_at": None,
        "result": None,
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = rec
        if len(_JOBS) > _MAX_JOBS:
            oldest = sorted(_JOBS.values(), key=lambda x: float(x.get("created_at") or 0))[:-_MAX_JOBS]
            for item in oldest:
                _JOBS.pop(str(item.get("job_id") or ""), None)

    def _worker() -> None:
        try:
            res = run_freefall_virtual_session_sync(
                target_label=target_label,
                prompt=prompt,
                **runner_kwargs,
            )
        except Exception as exc:
            res = {
                "ok": False,
                "status": "error",
                "target": target_label,
                "error": str(exc),
                "commands": [],
                "says": [],
            }
        with _JOBS_LOCK:
            cur = _JOBS.get(job_id)
            if cur is not None:
                cur["state"] = "done" if res.get("ok") else str(res.get("status") or "failed")
                cur["finished_at"] = time.time()
                cur["result"] = res

    threading.Thread(target=_worker, name=f"freefall-job-{job_id}", daemon=True).start()
    return {"ok": True, "async": True, "job_id": job_id, "job": dict(rec)}


def get_freefall_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        rec = _JOBS.get(str(job_id or "").strip())
        return dict(rec) if rec is not None else None


def list_freefall_jobs(target: str = "", limit: int = 20) -> list[dict[str, Any]]:
    t_norm = str(target or "").strip().lower()
    with _JOBS_LOCK:
        rows = list(_JOBS.values())
    if t_norm:
        rows = [r for r in rows if str(r.get("target") or "").strip().lower() == t_norm]
    rows.sort(key=lambda x: -float(x.get("created_at") or 0))
    return [dict(r) for r in rows[: max(1, min(int(limit), 100))]]

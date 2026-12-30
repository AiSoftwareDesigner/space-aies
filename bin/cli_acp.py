#!/usr/bin/env python3
"""ACP adapter for the local Claude Code CLI, Codex CLI, or CodeBuddy (WorkBuddy).

Usage: cli_acp.py claude|chatgpt|workbuddy
OpenAB clears the environment before spawn, so proxy and home are set here.
"""

from __future__ import annotations

import json
import os
import re
import time
import subprocess
import sys
import uuid
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import slack_format  # noqa: E402

ac.home_guard()
os.environ["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
ROOT = Path(__file__).resolve().parents[1]
WS = ROOT / "workspace"
KIND = sys.argv[1] if len(sys.argv) > 1 else ""
UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)
SECRET_RE = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def host_prefix() -> str:
    path = ROOT / "host-prefix.txt"
    if path.exists():
        try:
            raw = path.read_text(encoding="utf-8").strip().strip("-")
            if raw:
                return raw
        except Exception:
            pass
    raw = os.environ.get("BOTS_HOST_PREFIX", "").strip().strip("-")
    if raw:
        return raw
    try:
        import socket
        hn = socket.gethostname().lower()
        if "control-node" in hn or "leishen" in hn:
            return "control-node-01"
        if "gamepc" in hn:
            return "ubuntu-gamepc"
    except Exception:
        pass
    return "ubuntu-think-16"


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


def visible_text(text: str) -> str:
    if "</sender_context>" in text:
        text = text.split("</sender_context>", 1)[1]
    return text.strip()


def _apply_claude_account(env: dict, acct: dict) -> None:
    """Point a Claude CLI env at one pool key. Model and base URL follow the account."""
    env["ANTHROPIC_AUTH_TOKEN"] = acct["key"]
    env["ANTHROPIC_API_KEY"] = acct["key"]
    env["CLAUDE_ACCOUNT_NAME"] = acct.get("name", "")
    base = str(acct.get("base_url") or "").strip()
    if base:
        env["ANTHROPIC_BASE_URL"] = base
        host = urllib.parse.urlparse(base).hostname or ""
        if host:
            for nk in ("NO_PROXY", "no_proxy"):
                cur = env.get(nk, "")
                extra = [h for h in (host, "llm.example.invalid") if h and h not in cur]
                if extra:
                    env[nk] = (cur + "," + ",".join(extra)) if cur else ",".join(extra)
    model = str(acct.get("model") or "").strip()
    if model:
        for mk in (
            "ANTHROPIC_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "CLAUDE_CODE_SUBAGENT_MODEL",
        ):
            env[mk] = model


def claude_settings() -> dict:
    path = Path.home() / ".claude" / "settings.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def cli_env(thread_ts: str = "") -> dict:
    env = os.environ.copy()
    proxy = env.get("https_proxy") or env.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.setdefault(key, proxy)
    env.pop("OPENAI_API_KEY", None)
    # A personal API key in the parent process would bill Anthropic directly.
    env.pop("ANTHROPIC_API_KEY", None)
    if KIND == "claude":
        # Company gateway lives in the CLI settings. OpenAB clears the environment
        # before spawn, so copy that block explicitly and do not print it.
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = "4096"
        env["CLAUDE_CODE_EFFORT_LEVEL"] = "low"
        for key, value in (claude_settings().get("env") or {}).items():
            if value is not None:
                env[str(key)] = str(value)
        try:
            sys.path.insert(0, str(ROOT / "claude"))
            import pool as claude_pool
            c = claude_pool.load_config()
            acct = claude_pool.pick(thread_ts or "default", c)
            if acct and acct.get("key"):
                _apply_claude_account(env, acct)
        except Exception:
            pass
    return env


def token_file() -> str:
    if KIND == "workbuddy":
        return "workbuddy-bot.token"
    return "claude-bot.token" if KIND == "claude" else "chatgpt-bot.token"


def state_path() -> Path:
    if KIND == "workbuddy":
        name = "workbuddy-sessions.json"
    else:
        name = "claude-sessions.json" if KIND == "claude" else "chatgpt-sessions.json"
    return ROOT / name


def load_state() -> dict:
    return ac.load_json(state_path())


def save_mapping(session_id: str, conv: str) -> None:
    ac.update_json(state_path(), session_id, conv)


def recent_files(root: Path, limit: int = 8) -> list[Path]:
    found: list[tuple[float, Path]] = []
    if not root.exists():
        return []
    for path in root.rglob("*.jsonl"):
        if "memory" in path.parts or "archived_sessions" in path.parts:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        found.append((mtime, path))
    found.sort(reverse=True)
    return [path for _, path in found[:limit]]


def text_of(value) -> str:
    try:
        import slack_image_upload as up
        return up.content_to_text(value)
    except Exception:
        if isinstance(value, str):
            return value
        return ""


def claude_rows() -> list[dict]:
    rows = []
    for path in recent_files(Path.home() / ".claude" / "projects"):
        preview = ""
        try:
            blob = path.read_text(encoding="utf-8", errors="replace")[:80000]
        except OSError:
            blob = ""
        for line in blob.splitlines():
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "user":
                preview = " ".join(text_of(obj.get("message")).split())[:80]
                if preview:
                    break
        rows.append({"id": path.stem, "preview": preview, "workspace": path.parent.name})
    return rows


def chatgpt_rows() -> list[dict]:
    rows = []
    for path in recent_files(Path.home() / ".codex" / "sessions"):
        session_id = ""
        workspace = ""
        try:
            first = path.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            obj = json.loads(first)
        except (OSError, IndexError, json.JSONDecodeError):
            obj = {}
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        session_id = str(payload.get("session_id") or payload.get("id") or "")
        cwd = str(payload.get("cwd") or "")
        if not session_id:
            match = UUID_RE.search(path.name)
            session_id = match.group(0) if match else path.stem
        rows.append({"id": session_id, "preview": "", "workspace": cwd})
    return rows


def load_rows() -> list[dict]:
    if KIND == "claude":
        return claude_rows()
    if KIND == "workbuddy":
        return []  # CodeBuddy session files vary; list UI not required for Slack turns
    return chatgpt_rows()


def render(rows: list[dict]) -> str:
    if KIND == "claude":
        label = "Claude Code"
    elif KIND == "workbuddy":
        label = "CodeBuddy Code（WorkBuddy）"
    else:
        label = "ChatGPT（Codex CLI）"
    lines = [f"本机 {label} 最近的会话", ""]
    if not rows:
        lines.append("（没有找到会话）")
        return "\n".join(lines)
    for item in rows:
        lines.append(f"- 编号 {item['id']} | 项目 {item['workspace'] or '未记录'}")
        if item["preview"]:
            lines.append(f"  摘录: {item['preview']}")
    return "\n".join(lines)


def wants_list(raw: str) -> bool:
    return ("对话" in raw or "会话" in raw) and any(
        word in raw for word in ("列出", "有哪些", "哪些", "目录", "看看")
    )


def wants_resume(raw: str) -> bool:
    return any(word in raw for word in ("接上", "继续", "接着", "沿用"))


def safe_error(exc: BaseException) -> str:
    text = str(exc).split("Command [", 1)[0]
    text = SECRET_RE.sub("sk-…", text)
    text = " ".join(text.split())
    return text[:180] or "失败"


def parse_claude(raw: str) -> tuple[str, str]:
    data = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
    if not isinstance(data, dict):
        raise RuntimeError("claude 没有返回 JSON")
    if data.get("is_error"):
        raise RuntimeError(str(data.get("result") or "claude failed")[:180])
    return str(data.get("session_id") or ""), str(data.get("result") or "")


def parse_codebuddy(raw: str) -> tuple[str, str]:
    if "Authentication required. Please use /login" in raw:
        raise RuntimeError(f"CodeBuddy 鉴权失败（未登录）: {raw[:150]}")
    """Parse CodeBuddy Code (WorkBuddy) output.

    codebuddy-code --output-format json outputs a pretty-printed JSON array:
    [
      { "type": "message", ... },
      ...,
      { "type": "result", "subtype": "success", "result": "...", "session_id": "..." }
    ]
    """
    start = raw.find("[")
    end = raw.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            arr = json.loads(raw[start:end + 1])
            if isinstance(arr, list):
                session_id = ""
                result = ""
                for item in reversed(arr):
                    if isinstance(item, dict):
                        if not session_id:
                            session_id = str(item.get("session_id") or item.get("sessionId") or "")
                        if item.get("type") == "result":
                            if item.get("is_error"):
                                raise RuntimeError(str(item.get("result") or "codebuddy failed")[:180])
                            return session_id, str(item.get("result") or "")
                        if item.get("role") == "assistant" and not result:
                            for c in item.get("content") or []:
                                if isinstance(c, dict) and c.get("text"):
                                    result += c["text"]
                if result:
                    return session_id, result
        except json.JSONDecodeError:
            pass
    try:
        return parse_claude(raw)
    except Exception:
        raise RuntimeError("workbuddy 没有返回有效 JSON")


def message_text(payload: dict) -> str:
    if payload.get("type") not in (None, "message", "agent_message"):
        return ""
    role = payload.get("role")
    if role not in (None, "assistant"):
        return ""
    return text_of(payload.get("content") if "content" in payload else payload.get("text"))


def parse_codex(raw: str) -> tuple[str, str]:
    thread_id = ""
    texts: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        thread_id = str(obj.get("thread_id") or obj.get("session_id") or thread_id)
        item = obj.get("item")
        if isinstance(item, dict):
            found = message_text(item)
            if found:
                texts.append(found)
        payload = obj.get("payload")
        if isinstance(payload, dict):
            thread_id = str(payload.get("session_id") or payload.get("id") or thread_id)
            found = message_text(payload)
            if found:
                texts.append(found)
        if obj.get("type") in ("agent_message", "message"):
            found = message_text(obj)
            if found:
                texts.append(found)
    texts = [t for t in texts if t.strip()]
    if not texts:
        if '"turn.completed"' in raw:
            # Normal turn, empty answer: the model decided to stay silent. Not a broken session.
            raise ac.EmptyReply(thread_id)
        raise RuntimeError("codex 没有文字回复")
    return thread_id, texts[-1].strip()


def _claude_argv(binary: str, prompt: str, conv: str, rules: str, model: str, resume: bool, thread_ts: str = "") -> list[str]:
    cmd = [
        binary,
        "--bare",
        "--permission-mode",
        "bypassPermissions",
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
    ]
    if "【组内辩论" not in prompt:
        cmd.extend(["--add-dir", str(WS)])
    if model:
        cmd.extend(["--model", model])
    if rules and "【组内辩论" not in prompt:
        # Linux execve limits single argument to MAX_ARG_STRLEN (128 KB).
        # When rules exceed 100 KB, spill to a file and pass --append-system-prompt-file.
        if len(rules.encode("utf-8")) > 100000:
            prompt_file = ROOT / "state" / "claude" / f"system_prompt_{thread_ts or 'common'}.txt"
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(rules, encoding="utf-8")
            cmd.extend(["--append-system-prompt-file", str(prompt_file)])
        else:
            cmd.extend(["--append-system-prompt", rules])
    if resume and conv:
        cmd.extend(["--resume", conv])
    cmd.extend(["-p", prompt])
    return cmd


def run_claude(prompt: str, conv: str, turn, rules: str, thread_ts: str = "") -> tuple[str, str]:
    """Run Claude Code. Quota / auth / rate errors cool that key and try the next one."""
    real_home = Path(os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu")
    binary = os.environ.get("CLAUDE_BIN") or str(real_home / ".local/bin/claude")
    sys.path.insert(0, str(ROOT / "claude"))
    import pool as claude_pool
    cfg = claude_pool.load_config()
    enabled = [a.get("name") for a in cfg.get("accounts", []) if a.get("enabled", True) and a.get("name")]
    tried: list[str] = []
    last_err: Exception | None = None
    resume = bool(conv)
    while len(tried) < max(1, len(enabled)):
        c_env = cli_env(thread_ts)
        acct_name = c_env.get("CLAUDE_ACCOUNT_NAME", "")
        if acct_name and acct_name in tried:
            break
        if acct_name:
            tried.append(acct_name)
        model = c_env.get("ANTHROPIC_MODEL") or str(claude_settings().get("model") or "").strip()
        cmd = _claude_argv(binary, prompt, conv, rules, model, resume, thread_ts=thread_ts)
        log(f"claude acct={acct_name or '-'} model={model or '-'} resume={bool(resume and conv)}")
        code, out, err, timed_out = ac.run_cli(cmd, cwd=str(WS), env=ac.apply_proxy(c_env, KIND), turn=turn)
        if timed_out:
            if acct_name:
                try:
                    claude_pool.record_error(acct_name, "timeout")
                except Exception:
                    pass
            raise subprocess.TimeoutExpired(cmd[0], ac.KILL_SEC)
        raw = (out or "").strip()
        if code != 0 and not raw:
            last_err = RuntimeError((err or "claude failed")[-2000:])
        else:
            try:
                res = parse_claude(raw)
            except RuntimeError as exc:
                last_err = RuntimeError(f"{exc} {(err or '')[-1500:]}"[:2000])
            else:
                sid, body = res
                if not (body or "").strip() or (body or "").strip() in ("No response requested.", "NO_REPLY"):
                    last_err = RuntimeError("模型没有返回文字")
                    log(f"claude acct={acct_name or '-'} empty body, try next")
                    resume = False
                    continue
                if acct_name:
                    try:
                        claude_pool.record_ok(acct_name)
                    except Exception:
                        pass
                return sid, body
        verdict = claude_pool.verdict(str(last_err)) if acct_name else ""
        if acct_name and verdict in ("quota", "invalid", "rate"):
            try:
                claude_pool.record_error(acct_name, str(last_err))
            except Exception:
                pass
            log(f"claude acct={acct_name} {verdict}, switch next key")
            resume = False
            continue
        if resume:
            log(f"claude acct={acct_name or '-'} resume failed, retry fresh session")
            resume = False
            if acct_name and tried and tried[-1] == acct_name:
                tried.pop()
            continue
        raise last_err or RuntimeError("claude failed")
    raise last_err or RuntimeError("Claude 四个 key 都不可用或处于冷却")


def _workbuddy_transcript(conv: str, cwd: Path) -> tuple[str, str]:
    """Last completed assistant text in CodeBuddy session file for CURRENT turn only.

    CRITICAL ANTI-REPLAY GUARD: A session transcript must ONLY be returned if it was
    generated in response to the FINAL user message in the session file. If the last user
    message failed or has no completed assistant reply following it, NEVER return an older
    assistant message from a previous turn.
    """
    conv = (conv or "").strip()
    if not conv or "/" in conv or conv.startswith("."):
        return "", ""
    home = Path(os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu")
    slug = str(Path(cwd).resolve()).lstrip("/").replace("/", "-")
    path = home / ".codebuddy" / "projects" / slug / f"{conv}.jsonl"
    if not path.is_file():
        return "", ""
    try:
        entries = []
        with path.open("rb") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                    if isinstance(obj, dict):
                        entries.append(obj)
                except json.JSONDecodeError:
                    continue
        if not entries:
            return "", ""

        # Find index of the LAST user message in the session
        last_user_idx = -1
        for idx in range(len(entries) - 1, -1, -1):
            if entries[idx].get("type") == "message" and entries[idx].get("role") == "user":
                last_user_idx = idx
                break

        # If there is no user message, cannot match a reply to current prompt
        if last_user_idx == -1:
            return "", ""

        # Scan ONLY after the last user message for completed assistant text
        last_asst_text = ""
        for idx in range(last_user_idx + 1, len(entries)):
            obj = entries[idx]
            if obj.get("type") != "message" or obj.get("role") != "assistant":
                continue
            if obj.get("status") not in (None, "completed"):
                continue
            content = obj.get("content") or []
            texts: list[str] = []
            if isinstance(content, str) and content.strip():
                texts.append(content)
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") in ("output_text", "text"):
                        bit = str(block.get("text") or "")
                        if bit.strip():
                            texts.append(bit)
            if texts:
                last_asst_text = chr(10).join(texts).strip()

        if last_asst_text:
            return conv, last_asst_text
        return "", ""
    except OSError as exc:
        log(f"workbuddy transcript read failed: {exc}")
        return "", ""

_WB_EXHAUSTED_TTL = 6 * 3600
_WB_EXHAUSTED_TTLS = {
    "auth_403_illegal": 6 * 3600,
    "quota_exhausted": 3600,
    "exhausted": 300,
}
_WB_EXHAUSTED_PATH = ROOT / "bots" / "workbuddy" / "state" / "exhausted.json"


def _wb_entry_ts_reason(val) -> tuple[float, str]:
    if isinstance(val, dict):
        return float(val.get("ts") or 0), str(val.get("reason") or "exhausted")
    return float(val or 0), "exhausted"


def _wb_is_expired(val, now: float) -> bool:
    ts, reason = _wb_entry_ts_reason(val)
    ttl = _WB_EXHAUSTED_TTLS.get(reason, _WB_EXHAUSTED_TTL)
    return (now - ts) > ttl


def _workbuddy_load_exhausted() -> dict:
    try:
        data = json.loads(_WB_EXHAUSTED_PATH.read_text())
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items()}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _workbuddy_save_exhausted(marks: dict) -> None:
    try:
        _WB_EXHAUSTED_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _WB_EXHAUSTED_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(marks, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, _WB_EXHAUSTED_PATH)
    except OSError as exc:
        log(f"workbuddy exhausted save failed: {exc}")


def _workbuddy_mark_exhausted(name: str, reason: str = "exhausted") -> None:
    if not name:
        return
    now = time.time()
    marks = _workbuddy_load_exhausted()
    marks[name] = {"ts": now, "reason": reason}
    for n, val in list(marks.items()):
        if _wb_is_expired(val, now):
            marks.pop(n, None)
    _workbuddy_save_exhausted(marks)


_WB_403_PROBE_COOLDOWN_SEC = 1800  # Re-probe temporary code=11140 restrictions after 30 min.


def _workbuddy_active_account() -> str:
    try:
        cfg_p = ROOT / "bots" / "workbuddy" / "config.json"
        if cfg_p.exists():
            return str(json.loads(cfg_p.read_text(encoding="utf-8")).get("active") or "")
    except Exception:
        pass
    return ""


def _workbuddy_probe_account(name: str, homes: Path, proxy: str = "") -> tuple[bool | None, str]:
    """Lightweight /v2/chat/completions probe; returns (True, ok) / (False, reason) / (None, net_err)."""
    import urllib.error
    import urllib.request

    info_p = homes / name / "auth" / "workbuddy-desktop-ai.info"
    if not info_p.exists():
        return False, "missing_auth"
    try:
        data = json.loads(info_p.read_text(encoding="utf-8"))
        tok = str((data.get("auth") or {}).get("accessToken") or "")
        uid = str((data.get("account") or {}).get("uid") or "")
        if not tok:
            return False, "empty_token"
        px = proxy or os.environ.get("BOTS_PROXY") or os.environ.get("https_proxy") or "http://127.0.0.1:7890"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px})) if px else urllib.request.build_opener()
        rid = uuid.uuid4().hex
        headers = {
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {tok}",
            "X-User-Id": uid,
            "X-Domain": "www.workbuddy.ai",
            "X-Product": "SaaS",
            "User-Agent": "CLI/2.137.1 WorkBuddy AI/2.137.1",
            "X-Requested-With": "XMLHttpRequest",
            "x-codebuddy-request": "1",
            "X-IDE-Type": "CLI",
            "X-IDE-Name": "CLI",
            "X-IDE-Version": "2.137.1",
            "X-Request-ID": rid,
            "X-Conversation-ID": str(uuid.uuid4()),
            "X-Conversation-Request-ID": rid,
            "X-Conversation-Message-ID": rid,
            "X-Root-Request-ID": rid,
            "X-Agent-Type": "main",
            "X-Agent-Intent": "craft",
            "X-Agent-Purpose": "conversation",
            "X-Private-Data": "true",
        }
        body = json.dumps({
            "model": "hy4flash-free",
            "messages": [
                {"role": "system", "content": "You are CodeBuddy Code."},
                {"role": "user", "content": "Reply OK"},
            ],
            "stream": True,
        }).encode("utf-8")
        req = urllib.request.Request("https://www.workbuddy.ai/v2/chat/completions", data=body, headers=headers, method="POST")
        with opener.open(req, timeout=8) as r:
            if r.status == 200:
                return True, "ok"
            return False, f"http_{r.status}"
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        if exc.code in (401, 403) or "11140" in raw or "request illegal" in raw.lower():
            return False, "auth_403_illegal"
        return False, f"http_{exc.code}"
    except Exception as exc:
        return None, f"net:{exc}"


def _workbuddy_rotate_account(current_acct: str = "", reason: str = "exhausted") -> str:
    """Switch to another healthy account; re-probe cooled 403 accounts if no fresh candidate exists."""
    wb_dir = ROOT / "bots" / "workbuddy"
    if str(wb_dir) not in sys.path:
        sys.path.insert(0, str(wb_dir))
    try:
        import accounts as wb_accounts
        c = wb_accounts.load_config()
        active = c.get("active") or current_acct
        now = time.time()
        if active:
            _workbuddy_mark_exhausted(active, reason=reason)
            if reason == "auth_403_illegal":
                try:
                    st_data = wb_accounts.load_json(wb_accounts.STATUS, {"accounts": {}})
                    st_data.setdefault("accounts", {}).setdefault(active, {}).update(
                        state="auth_403_illegal",
                        detail="403 request illegal (auto-rotated)",
                        updated=now,
                    )
                    st_data["updated_at"] = now
                    wb_accounts.save_json(wb_accounts.STATUS, st_data)
                except Exception:
                    pass
        homes = wb_accounts.HOMES
        exhausted = _workbuddy_load_exhausted()
        for n, val in list(exhausted.items()):
            if _wb_is_expired(val, now):
                exhausted.pop(n, None)
        _workbuddy_save_exhausted(exhausted)
        st_data = wb_accounts.load_json(wb_accounts.STATUS, {"accounts": {}})
        st_accounts = st_data.get("accounts") or {}
        candidates = []
        healthy_fallback = []
        cooled_403 = []
        for a in c.get("accounts", []):
            name = a.get("name")
            if not a.get("enabled", True) or not name or name == active:
                continue
            auth_file = homes / name / "auth" / "workbuddy-desktop-ai.info"
            if not auth_file.exists():
                continue
            ent = st_accounts.get(name) or {}
            st_state = ent.get("state", "active")
            if st_state in ("blocked", "pending_desktop_token", "awaiting_recaptcha"):
                continue
            if st_state == "auth_403_illegal":
                updated_ts = float(ent.get("updated") or 0)
                if (now - updated_ts) >= _WB_403_PROBE_COOLDOWN_SEC:
                    cooled_403.append((updated_ts, name))
                continue
            if name in exhausted:
                healthy_fallback.append(name)
                continue
            candidates.append(name)
        prefer = ["cb-demo_pro05", "cb-demo_acct02"]

        def _cand_key(n: str):
            st_state = (st_accounts.get(n) or {}).get("state", "active")
            is_healthy = 0 if st_state in ("active", "ok", "") else 1
            return (is_healthy, 0 if n in prefer else 1, prefer.index(n) if n in prefer else 99, n)

        candidates.sort(key=_cand_key)
        if candidates:
            next_acct = candidates[0]
            wb_accounts.use(next_acct)
            log(f"workbuddy auto-rotated active account {active} -> {next_acct} reason={reason} (skipped exhausted={sorted(exhausted)})")
            return next_acct

        # Probe cooled auth_403_illegal accounts before declaring pool dead
        if cooled_403:
            cooled_403.sort(key=lambda pair: pair[0])
            for _, cname in cooled_403:
                ok_probe, detail = _workbuddy_probe_account(cname, homes)
                if ok_probe is True:
                    exhausted.pop(cname, None)
                    _workbuddy_save_exhausted(exhausted)
                    wb_accounts.use(cname)
                    log(f"workbuddy probed & recovered 403 account {active} -> {cname}")
                    return cname
                if ok_probe is False:
                    st_data.setdefault("accounts", {}).setdefault(cname, {}).update(
                        state="auth_403_illegal",
                        detail=f"probe failed ({detail})",
                        updated=now,
                    )
                    st_data["updated_at"] = now
                    wb_accounts.save_json(wb_accounts.STATUS, st_data)
                    _workbuddy_mark_exhausted(cname, reason="auth_403_illegal")

        if reason == "auth_403_illegal" and healthy_fallback:
            healthy_fallback.sort(key=lambda n: _wb_entry_ts_reason(exhausted.get(n))[0])
            next_acct = healthy_fallback[0]
            wb_accounts.use(next_acct)
            log(f"workbuddy rescued active from 403 account {active} -> {next_acct}")
            return next_acct

        log(f"workbuddy rotate: no non-exhausted healthy auth account left (active={active})")
        return ""
    except Exception as exc:
        log(f"workbuddy account rotation error: {exc}")
    return ""


def discover_workbuddy_models() -> tuple[str, str]:
    """Dynamically scan live WorkBuddy product cache for the official free model and DeepSeek model."""
    cache_dirs = [
        Path.home() / ".workbuddy-ai" / "cache",
        Path.home() / ".codebuddy" / "cache",
    ]
    free_candidates = []
    deepseek_candidates = []

    for cdir in cache_dirs:
        if not cdir.exists():
            continue
        for fpath in cdir.glob("**/*product-config*.json"):
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    d = json.load(f)
                for m in d.get("models", []):
                    mid = m.get("id", "")
                    name = m.get("name", "")
                    cred = str(m.get("credits", "")).strip().lower()
                    desc = (m.get("descriptionZh", "") or m.get("descriptionEn", "")).lower()
                    if cred in ("x0.00", "x0", "0", "0.00", "x0.0") or mid.endswith("-free") or "免费" in desc or "free" in mid.lower():
                        if mid not in free_candidates:
                            free_candidates.append(mid)
                    if "deepseek" in mid.lower() or "deepseek" in name.lower():
                        if mid not in deepseek_candidates:
                            deepseek_candidates.append(mid)
            except Exception:
                pass

    free_model = "hy4flash-free"
    for candidate in free_candidates:
        if "hy4" in candidate.lower() or "flash" in candidate.lower():
            free_model = candidate
            break

    deepseek_model = "deepseek-v4.1-flash-sg"
    for candidate in deepseek_candidates:
        if "deepseek-v4" in candidate.lower() or "flash" in candidate.lower():
            deepseek_model = candidate
            break

    return free_model, deepseek_model


def _normalize_workbuddy_model(m: str) -> str:
    m = (m or "").strip()
    if not m:
        free_m, _ = discover_workbuddy_models()
        return free_m
    if m in ("hy4", "hy4flash", "hy4-flash", "hy4flash-free", "hy4-flash-free", "free"):
        return "hy4flash-free"
    if m in ("deepseek", "deepseek-flash", "deepseek-v4", "deepseek-v4.1", "deepseek-v4.1-flash", "deepseek-v4.1-flash-sg"):
        return "deepseek-v4.1-flash-sg"
    if m.startswith("custom-local:") or m.startswith("builtin:"):
        return m
    known_native = {
        "hy4flash-free", "hy4flash", "hy4std", "deepseek-v4.1-flash-sg",
        "deepseek-v3-2-volc", "fast-model", "balanced-model", "primary-model",
        "deep-model", "gemini-3.8-flash", "glm-5.3-flash", "minimax-m3.1-flash",
        "default-model", "max-model"
    }
    if m in known_native:
        return m
    return f"custom-local:{m}"


def _is_workbuddy_quota_exhausted(combined: str) -> bool:
    low = combined.lower()
    return any(
        phrase in low
        for phrase in (
            "credits exhausted",
            "429 credits",
            "http 429",
            "quota exceeded",
            "quota exhausted",
            "insufficient quota",
            "no available credits",
            "insufficient credits",
            "not allowed for user type",
        )
    )


def _is_workbuddy_auth_dead(combined: str) -> bool:
    low = combined.lower()
    return any(
        phrase in low
        for phrase in (
            "authentication required",
            "please use /login",
            "login expired",
            "token expired",
            "unauthorized",
            "403 request illegal",
            "request illegal",
        )
    )


def _is_workbuddy_transient_net_err(combined: str) -> bool:
    """Proxy/TLS/socket glitches must NOT mark an account exhausted for 6h."""
    low = combined.lower()
    if any(
        phrase in low
        for phrase in (
            "econnrefused",
            "连接被拒绝",
            "安全连接建立失败",
            "econnreset",
            "etimedout",
            "socket hang up",
            "fetch failed",
            "network error",
            "502 bad gateway",
            "proxy ",
        )
    ):
        return True
    return bool(re.search(r"\b50[234]\b", low))


def run_workbuddy(prompt: str, conv: str, turn, rules: str, thread_ts: str = "") -> tuple[str, str]:
    """CodeBuddy Code headless path (WorkBuddy). Same JSON shape as Claude; no --bare; requires -y."""
    real_home = Path(os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu")
    unpacked = real_home / ".local/opt/WorkBuddy AI/resources/app.asar.unpacked/cli/bin/codebuddy"
    env_bin = os.environ.get("CODEBUDDY_BIN") or os.environ.get("WORKBUDDY_BIN") or ""
    # systemd Environment= without quotes truncates at the space in "WorkBuddy AI",
    # leaving a non-existent path that would otherwise override the good unpacked binary.
    if env_bin and not Path(env_bin).is_file():
        log(f"workbuddy ignoring invalid CODEBUDDY_BIN={env_bin!r}")
        env_bin = ""
    if unpacked.exists() and (not env_bin or ".npm-global" in env_bin):
        binary = str(unpacked)
    elif env_bin:
        binary = env_bin
    elif unpacked.exists():
        binary = str(unpacked)
    else:
        binary = str(real_home / ".npm-global/bin/codebuddy-code")

    # Model priority chain:
    # 1. Primary: default free model (fast-model)
    # 2. Fallback: deepseek model (custom-local:deepseek-v4-flash)
    discovered_free, discovered_deepseek = discover_workbuddy_models()
    primary_model = _normalize_workbuddy_model(
        os.environ.get("CODEBUDDY_PRIMARY_MODEL")
        or os.environ.get("WORKBUDDY_PRIMARY_MODEL")
        or discovered_free
    )
    fallback_model = _normalize_workbuddy_model(
        os.environ.get("CODEBUDDY_FALLBACK_MODEL")
        or os.environ.get("WORKBUDDY_FALLBACK_MODEL")
        or discovered_deepseek
    )
    initial_model = _normalize_workbuddy_model(os.environ.get("CODEBUDDY_MODEL") or primary_model)

    env = cli_env(thread_ts)
    extras = [
        str(real_home / ".npm-global/bin"),
        str(real_home / ".local/node/bin"),
    ]
    path_parts = [p for p in (env.get("PATH") or "").split(":") if p]
    for extra in extras:
        if extra not in path_parts:
            path_parts.insert(0, extra)
    env["PATH"] = ":".join(path_parts)

    current_model = initial_model
    max_acct_attempts = 8
    last_err_s = ""
    last_raw = ""
    last_code = 0

    for acct_attempt in range(max_acct_attempts):
        acct_name = _workbuddy_active_account()
        acct_env = ac.apply_proxy(env, KIND)
        acct_env["CLIENT_INFO_MACHINE_ID"] = str(
            uuid.uuid5(uuid.NAMESPACE_DNS, f"openab-wb-device-{acct_name or default}")
        )
        # Within current account, build candidate model list:
        # First current_model (defaults to primary free model), then fallback_model (deepseek)
        model_chain = [current_model]
        if fallback_model and fallback_model != current_model:
            model_chain.append(fallback_model)

        account_needs_rotation = False
        rotate_reason = "exhausted"

        for model_attempt, active_model in enumerate(model_chain):
            cmd = [
                binary,
                "--permission-mode",
                "bypassPermissions",
                "-y",
                "--output-format",
                "json",
            ]
            if "【组内辩论" not in prompt:
                cmd.extend(["--add-dir", str(WS)])
            if active_model:
                cmd.extend(["--model", active_model])
            if active_model == primary_model and fallback_model:
                cmd.extend(["--fallback-model", fallback_model])
            if rules and "【组内辩论" not in prompt:
                cmd.extend(["--append-system-prompt", rules])
            if conv:
                cmd.extend(["--resume", conv])
            cmd.extend(["-p", prompt])

            code, out, err, timed_out = ac.run_cli(
                cmd, cwd=str(WS), env=acct_env, turn=turn
            )
            if timed_out:
                raise subprocess.TimeoutExpired(cmd[0], ac.KILL_SEC)
            raw = (out or "").strip()
            err_s = (err or "").strip()
            combined = f"{raw}\n{err_s}"
            last_err_s = err_s
            last_raw = raw
            last_code = code
            log(f"workbuddy acct_attempt={acct_attempt} acct={acct_name} model={active_model} rc={code} stdout={len(raw)}B stderr={len(err_s)}B")

            quota_exhausted = _is_workbuddy_quota_exhausted(combined)
            auth_dead = _is_workbuddy_auth_dead(combined)
            transient_net = _is_workbuddy_transient_net_err(combined)

            if raw:
                try:
                    return parse_codebuddy(raw)
                except Exception as exc:
                    log(f"workbuddy acct_attempt={acct_attempt} model={active_model} parse_codebuddy error: {exc}")
                    if auth_dead:
                        log(f"workbuddy auth dead on {active_model}, breaking to rotate account")
                        account_needs_rotation = True
                        rotate_reason = "auth_403_illegal"
                        break
                    if quota_exhausted:
                        if model_attempt < len(model_chain) - 1:
                            next_model = model_chain[model_attempt + 1]
                            log(f"workbuddy free model ({active_model}) quota exhausted; switching to fallback model ({next_model}) on current account...")
                            continue
                        else:
                            log(f"workbuddy model ({active_model}) quota exhausted; rotating account...")
                            account_needs_rotation = True
                            rotate_reason = "quota_exhausted"
                            break
                    if transient_net:
                        log(f"workbuddy transient net/proxy error on {active_model}; keeping account without rotation")
                        account_needs_rotation = False
                        break
                    sid, body = _workbuddy_transcript(conv, WS)
                    if body:
                        log(f"workbuddy stdout unusable ({exc}); used session transcript")
                        return sid or conv, body
                    if quota_exhausted or auth_dead:
                        account_needs_rotation = True
                        rotate_reason = "auth_403_illegal" if auth_dead else "quota_exhausted"
                        break
                    if model_attempt < len(model_chain) - 1:
                        next_model = model_chain[model_attempt + 1]
                        log(f"workbuddy model {active_model} failed ({exc}); trying fallback {next_model}")
                        continue
                    raise RuntimeError(
                        f"workbuddy 输出无法解析（{exc}）；stderr={(err_s or '空')[:500]}"
                    )

            # empty stdout
            if auth_dead:
                log(f"workbuddy empty stdout auth dead ({err_s[:100]}); breaking to rotate account")
                account_needs_rotation = True
                rotate_reason = "auth_403_illegal"
                break
            if quota_exhausted:
                if model_attempt < len(model_chain) - 1:
                    next_model = model_chain[model_attempt + 1]
                    log(f"workbuddy empty stdout quota exhausted ({active_model}); switching to fallback model ({next_model})...")
                    continue
                else:
                    log(f"workbuddy empty stdout fallback model ({active_model}) also quota exhausted; rotating account...")
                    account_needs_rotation = True
                    rotate_reason = "quota_exhausted"
                    break
            if transient_net:
                log(f"workbuddy empty stdout transient net/proxy error ({err_s[:100]}); keeping account without rotation")
                account_needs_rotation = False
                break

            if code is not None and code < 0:
                log(f"workbuddy process terminated by signal rc={code}; keeping account without rotation")
                account_needs_rotation = False
                break

            if model_attempt < len(model_chain) - 1:
                next_model = model_chain[model_attempt + 1]
                log(f"workbuddy empty stdout on {active_model} rc={code}; trying fallback model {next_model}...")
                continue
            else:
                account_needs_rotation = True
                rotate_reason = "exhausted"
                break

        if not account_needs_rotation:
            break
        if acct_attempt < max_acct_attempts - 1:
            rotated = _workbuddy_rotate_account(reason=rotate_reason)
            if rotated:
                conv = ""
                current_model = primary_model  # Reset new account to free model!
                log(f"workbuddy rotated to account {rotated}; reset to free model {primary_model}")
                continue
        break

    sid, body = _workbuddy_transcript(conv, WS)
    if body:
        log(f"workbuddy rc={last_code} fallback to session transcript")
        return sid or conv, body
    raise RuntimeError(
        (last_err_s or last_raw[:500] or f"workbuddy/codebuddy failed rc={last_code} empty stdout")[-2000:]
    )


def chatgpt_pool():
    sys.path.insert(0, str(ROOT / "chatgpt"))
    import pool as cg_pool
    return cg_pool



def _rollout_in(home: Path, resume: str) -> bool:
    if not resume:
        return False
    return any(home.glob(f"sessions/**/rollout-*-{resume}.jsonl")) or any(
        home.glob(f".codex/sessions/**/rollout-*-{resume}.jsonl")
    )


def _account_holding_rollout(pool, resume: str) -> str:
    if not pool or not resume:
        return ""
    try:
        accounts = pool.load_config().get("accounts") or []
    except Exception:
        return ""
    for acct in accounts:
        name = acct.get("name") or ""
        if name and _rollout_in(Path(pool.home(name)), resume):
            return name
    return ""


def chatgpt_memory():
    """Local per-thread memory (chatgpt/memory.py), same idea as agy/memory.py."""
    sys.path.insert(0, str(ROOT / "chatgpt"))
    import memory as cg_mem
    return cg_mem


def _chatgpt_seed_prefix(thread_ts: str, ctx: dict | None = None, *, prev_home: str = "", next_home: str = "") -> str:
    """Preamble when starting a fresh Codex session / switched account (P2 handoff).

    Authority for team rules = RED_LAW + team/skills (not dumping CAPTAIN_MEMORY).
    Native Codex memories_1.sqlite MUST follow the new CODEX_HOME via native_memory_sync.
    Local Slack-thread jsonl still seeds conversational continuity.
    """
    parts = []
    # 1) Codex native memories follow account switch
    try:
        import native_memory_sync as NMS
        pool_dir = ROOT / "chatgpt"
        result = NMS.handoff(Path(prev_home) if prev_home else None, Path(next_home) if next_home else Path("."), pool_dir)
        log(f"chatgpt native memory handoff {result}")
        parts.append(
            "【切号·Codex原生记忆已跟随】已将上一账号/共享池的 memories_1.sqlite "
            f"合并进当前 CODEX_HOME（exported={result.get('exported')} imported={result.get('imported')}）。"
            "团队规则权威仍是 RED_LAW + team/skills；命中触发词必须 Read 对应 SKILL.md。"
        )
    except Exception as exc:
        log(f"chatgpt native memory handoff failed: {exc!r}")
        parts.append("【切号·Codex原生记忆】合并失败，已记日志；仍须按 RED_LAW + skills 执行。")
    # 2) Local Slack thread memory (OpenAB jsonl)
    try:
        CM = chatgpt_memory()
        ch = ac.channel_id(ctx) if ctx else ""
        mem = CM.path("chatgpt", ch or "nochan", thread_ts or "nothread")
        seeded = (CM.seed(mem) or "").strip()
        if seeded:
            parts.append(seeded)
    except Exception as exc:
        log(f"chatgpt memory seed unavailable: {exc!r}")
    return "\n\n".join(parts).strip()


def _chatgpt_remember(thread_ts: str, ctx: dict | None, user_text: str, reply: str, acct: str) -> None:
    """Append this turn to local thread memory (survives CODEX_HOME / account switch)."""
    if not (user_text or reply):
        return
    try:
        CM = chatgpt_memory()
        ch = ac.channel_id(ctx) if ctx else ""
        mem = CM.path("chatgpt", ch or "nochan", thread_ts or "nothread")
        if user_text:
            CM.add(mem, "user", user_text, acct=acct or None)
        if reply:
            CM.add(mem, "chatgpt", reply, acct=acct or None)
    except Exception as exc:
        log(f"chatgpt memory add failed: {exc!r}")
    # Export Codex native memories from active home into shared pool DB
    try:
        if acct:
            import native_memory_sync as NMS
            home = Path((chatgpt_pool().home(acct)))
            n = NMS.export_home_to_shared(home, ROOT / "chatgpt")
            if n:
                log(f"chatgpt native memory export acct={acct} rows={n}")
    except Exception as exc:
        log(f"chatgpt native memory export failed: {exc!r}")


def run_chatgpt(prompt: str, conv: str, turn, rules: str, thread_ts: str = "",
                ctx: dict | None = None, user_text: str = "") -> tuple[str, str]:
    if rules:
        prompt = rules + "\n\n" + prompt
    base_prompt = prompt
    real_home = Path(os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu")
    binary = os.environ.get("CODEX_BIN") or str(real_home / ".local/bin/codex")
    pool = None
    names = [""]
    try:
        pool = chatgpt_pool()
        pool.adopt_current_login()
        picked = pool.pick(thread_ts or "")
        if picked:
            names = picked
        else:
            cfg = pool.load_config() if pool else {}
            if cfg.get("accounts"):
                log("chatgpt pool active but all accounts exhausted / in cooldown; refusing empty fallback to ~/.codex")
                raise RuntimeError("ChatGPT账号池内所有可用账号额度均已耗尽或处于冷却中，候选池暂无可用账号，请稍后重试或扩充新账号入池")
    except RuntimeError:
        raise
    except Exception as exc:
        log(f"chatgpt pool unavailable: {exc}")
        pool = None
    # Restrict to at most max_account_attempts (default 2) to eliminate waterfall cascading
    cfg_max = 4
    if pool is not None:
        try:
            cfg_max = int(pool.load_config().get("max_account_attempts", 4) or 4)
        except Exception:
            cfg_max = 4
    names = names[: max(1, cfg_max)]
    last_err = None
    failed: set[str] = set()
    queue = list(names)
    force_pulled: set[str] = set()
    while queue:
        name = queue.pop(0)
        env = ac.apply_proxy(cli_env(), KIND)
        np = env.get("no_proxy") or ""
        if "llm.example.invalid" not in np:
            env["no_proxy"] = f"llm.example.invalid,127.0.0.1,localhost,{np}".strip(",")
            env["NO_PROXY"] = env["no_proxy"]
        if not env.get("OPENAI_API_KEY"):
            env["OPENAI_API_KEY"] = "sk-***REMOVED***"
        resume = conv
        account_home = Path(pool.home(name)) if (name and pool is not None) else (real_home / ".codex")
        if not name:
            default_auth = real_home / ".codex/auth.json"
            if not default_auth.exists():
                raise RuntimeError("默认 ~/.codex/auth.json 凭证不存在且无指定有效账号，拒绝发起无凭据裸请求")
        if name and pool is not None:
            # Dual-path: start from ECS writer state before local Codex may rewrite RT
            try:
                pool.pull_auth_from_server(name)
            except Exception as pull_exc:
                log(f"chatgpt pull_auth {name}: {pull_exc}")
            env["CODEX_HOME"] = str(account_home)
            env["CHATGPT_ACCOUNT_NAME"] = name
            owner = (pool.read_status().get("threads") or {}).get(thread_ts or "")
            if owner and owner != name:
                resume = ""  # account switch — need memory seed below
        if resume and not _rollout_in(account_home, resume):
            holder = _account_holding_rollout(pool, resume) if pool is not None else ""
            holder_blocked = bool(holder and holder in failed)
            if holder and holder != name and not holder_blocked and pool is not None:
                try:
                    holder_blocked = not pool.is_available(holder, pool.read_status(), time.time())
                except Exception:
                    holder_blocked = False
            if holder and holder != name and not holder_blocked:
                log(f"chatgpt resume={resume} is on {holder}, not {name or 'default'}; staying there")
                name = holder
                account_home = Path(pool.home(name))
                env["CODEX_HOME"] = str(account_home)
                env["CHATGPT_ACCOUNT_NAME"] = name
            elif holder and holder != name:
                log(f"chatgpt resume={resume} is on {holder}, unavailable; fresh on {name or 'default'}")
                resume = ""
            else:
                log(f"chatgpt acct={name or 'default'} resume={resume} not found on disk, fallback fresh")
                resume = ""
        # P2 handoff: fresh/switched → native memories follow + local thread seed
        prompt = base_prompt
        if not resume:
            prev_home = ""
            try:
                if pool is not None and thread_ts:
                    owner = (pool.read_status().get("threads") or {}).get(thread_ts or "")
                    if owner and owner != name:
                        prev_home = str(Path(pool.home(owner)))
            except Exception:
                prev_home = ""
            seed = _chatgpt_seed_prefix(
                thread_ts or "",
                ctx,
                prev_home=prev_home,
                next_home=str(account_home),
            )
            if seed:
                prompt = seed + "\n\n【只回答下面这一条新消息。上面的旧记录只作背景，不要改去完成旧任务。】\n\n" + base_prompt
                log(f"chatgpt acct={name or 'default'} memory-seed chars={len(seed)}")
        # High → low model ladder. Capacity switches model; true quota switches account.
        if pool is not None and hasattr(pool, "model_ladder"):
            models = pool.model_ladder(pool.load_config())
        else:
            models = [str((pool.load_config() if pool else {}).get("model") or "gpt-6-luna")]
        capacity_exhausted = False
        for model in models:
            cmd = [
                binary,
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
                "-C",
                str(WS),
                "-m",
                model,
            ]
            if resume:
                cmd.extend(["resume", resume, "-"])
            else:
                cmd.append("-")
            log(f"chatgpt acct={name or 'default'} model={model} resume={bool(resume)}")
            code, out, err, timed_out = ac.run_cli(
                cmd, cwd=str(WS), env=env, turn=turn, input_text=prompt)
            if timed_out:
                raise subprocess.TimeoutExpired(cmd[0], ac.KILL_SEC)
            raw = (out or "").strip()
            if code != 0 and not raw:
                err_text = (err or "codex failed")[-2000:]
                last_err = RuntimeError(err_text)
            else:
                try:
                    result = parse_codex(raw)
                except ac.EmptyReply:
                    raise
                except RuntimeError as exc:
                    err_text = f"{exc} {raw[-1500:]} {(err or '')[-1500:]}"
                    last_err = RuntimeError(err_text)
                else:
                    if name and pool is not None:
                        pool.record_ok(name, thread_ts or "")
                        new_conv = result[0] if isinstance(result, tuple) and result else ""
                        if new_conv and hasattr(pool, "remember_conv"):
                            pool.remember_conv(thread_ts or "", new_conv)
                    reply_txt = result[1] if isinstance(result, tuple) and len(result) > 1 else ""
                    _chatgpt_remember(thread_ts or "", ctx, user_text or "", reply_txt, name or "")
                    return result
            # Resume miss → one fresh retry on the same model
            if resume and any(k in str(last_err).lower() for k in ("no rollout found", "resume failed", "failed to resume")):
                log(f"chatgpt acct={name} model={model} resume failed ({last_err}), retrying fresh session")
                fresh_cmd = [
                    binary, "exec", "--json", "--skip-git-repo-check",
                    "--dangerously-bypass-approvals-and-sandbox",
                    "-C", str(WS), "-m", model, "-",
                ]
                code, out, err, timed_out = ac.run_cli(
                    fresh_cmd, cwd=str(WS), env=env, turn=turn, input_text=prompt)
                if not timed_out:
                    raw = (out or "").strip()
                    if code == 0 or raw:
                        try:
                            result = parse_codex(raw)
                        except Exception as exc:
                            last_err = RuntimeError(f"{exc} {raw[-1500:]}")
                        else:
                            if name and pool is not None:
                                pool.record_ok(name, thread_ts or "")
                                new_conv = result[0] if isinstance(result, tuple) and result else ""
                                if new_conv and hasattr(pool, "remember_conv"):
                                    pool.remember_conv(thread_ts or "", new_conv)
                            reply_txt = result[1] if isinstance(result, tuple) and len(result) > 1 else ""
                            _chatgpt_remember(thread_ts or "", ctx, user_text or "", reply_txt, name or "")
                            return result
                    resume = ""  # further models on this acct use fresh
            kind = pool.verdict(str(last_err)) if name and pool is not None else ""
            if kind == "capacity":
                if name and pool is not None:
                    try:
                        pool.record_error(name, str(last_err))  # state=ok, until=0
                    except Exception:
                        pass
                log(f"chatgpt acct={name} model={model} capacity, next lower model")
                capacity_exhausted = True
                continue
            break  # non-capacity → leave model loop for account-level handling
        else:
            # all models capacity on this account → try next account, not quota lock
            if capacity_exhausted:
                log(f"chatgpt acct={name} all models at capacity, next account")
                failed.add(name)
                continue
        # HARD 2026-10-27: no PC push after Codex (ECS sole RT writer)
        kind = pool.verdict(str(last_err)) if name and pool is not None else ""
        # Login revoked: pull the ECS copy before any long cooldown.
        if kind == "invalid" and name and pool is not None and name not in force_pulled:
            force_pulled.add(name)
            before = pool.auth_fingerprint(name)
            try:
                pool.pull_auth_from_server(name, force=True)
            except Exception as pull_exc:
                log(f"chatgpt force pull {name}: {pull_exc}")
            after = pool.auth_fingerprint(name)
            if after and after != before:
                log(f"chatgpt acct={name} ECS auth changed, retry without cooldown")
                queue.insert(0, name)
                continue
            log(f"chatgpt acct={name} ECS auth unchanged after force pull")
        if kind in ("quota", "invalid", "rate"):
            if kind == "invalid":
                pool.record_error(name, str(last_err), cooldown_min=2)
            else:
                pool.record_error(name, str(last_err))
            failed.add(name)
            log(f"chatgpt acct={name} {kind}, next account")
            continue
        if kind == "capacity":
            log(f"chatgpt acct={name} capacity after model ladder, next account")
            failed.add(name)
            continue
        raise last_err
    raise last_err or RuntimeError("没有可用的 ChatGPT 账号")


def display_suffix() -> str:
    path = ROOT / "bot-suffix.txt"
    if path.exists():
        try:
            val = path.read_text(encoding="utf-8").strip().strip("-")
            if val:
                return "leishen" if val in ("leishen", "leisheng") else val
        except Exception:
            pass
    raw = (os.environ.get("BOTS_NAME_SUFFIX") or "").strip().strip("-")
    if not raw:
        try:
            import socket
            hn = socket.gethostname().lower()
            if "control-node" in hn or "leishen" in hn:
                raw = "leishen"
            elif "gamepc" in hn:
                raw = "gamepc"
            elif "thinkbook" in hn:
                raw = "think16"
        except Exception:
            pass
    if raw in ("leishen", "leisheng"):
        return "leishen"
    return raw or "think16"


def build_prompt(text: str, ctx: dict | None = None, ts: str = "") -> str:
    if KIND == "claude":
        product, engine = "Claude", "本机 Claude Code"
    elif KIND == "workbuddy":
        product, engine = "WorkBuddy", "本机 CodeBuddy Code（WorkBuddy）"
    else:
        product, engine = "ChatGPT", "本机 Codex CLI（ChatGPT 桌面窗口不接这条链路）"
    suffix = display_suffix()
    host = host_prefix()
    acct_hint = ""
    if product == "ChatGPT":
        acct_hint = f"若用户询问本机账号池状态，可直接运行 python3 {ROOT}/chatgpt/accounts.py status 查看并汇报。\n"
    if "【组内辩论" in text:
        return (
            f"你是 {product}-{suffix}，引擎是{engine}。物理宿主机是 {host}。\n{acct_hint}"
            f"当前正在参与本机组内辩论。\n"
            f"工作目录是 {WS}。\n\n辩论任务：\n{visible_text(text)}\n\n"
            "【特别指示】请直接按照队长消息中的要求完成回复（如签字轮严格按签字格式回复，第一行严格只写「✅ 签字」，并附「核验：...」与依据）。"
            "台账中的历史讨论仅供核对参考，绝对不要重复或复述历史记录中的旧回复。"
            "核验产物文件时，请用 head/tail/sed/grep 精准核验关键行（输出控制在30行内），严禁大段打印多个文件全文以防上下文爆炸导致响应超时。"
        )

    v_text = visible_text(text)
    is_cap = False
    try:
        import captains
        if ts:
            is_cap = captains.is_me(ts)
        if not is_cap:
            r_id = str((ctx or {}).get("receiver_id") or "").strip()
            if not r_id:
                r_id = captains.bot_ids().get(KIND, "")
            det = captains.detect(v_text, receiver_id=r_id)
            if det and r_id and f"<@{r_id}>" in det:
                is_cap = True
        if not is_cap and re.search(r"(?:你是|你当|你来当|由你当|担任)(?:本线程的?)?(?:队长|组长)", v_text):
            is_cap = True
    except Exception:
        pass

    mention_hint = (
        "【点名确认】本条消息是人类在 Slack 中直接 @ 你本人下达的指令！"
        "（Slack 网关已自动把针对你本人的 @ 标签剥离，因此下文消息正文开头没有显示你的名字，"
        "但本条任务百分之百是指派给你本人的，绝对禁止说「没有 @ 到我」或「未被点名」！）。\n"
    )

    if is_cap:
        captain_block = (
            "【本轮身份：队长（最高优先级）】\n"
            "人类在指令中明确指定「你是队长」（或本消息串已正式任命你为队长）！你就是本串唯一队长！\n"
            "• 绝对禁止推脱队长身份！绝对禁止以「前一条消息人类任命了别人为队长」、「我不夺队长身份」等借口拒绝或沉默！\n"
            "• 人类换你当队长，就是让你全面接管并推进任务！\n"
            "• 你必须立即以队长身份全面认领任务，盘点全局进度，调遣或组建团队推进！要叫人就在回复里直接 @ 对方，明确交代任务。\n"
        )
        role_rule = (
            "你是队长，全面负责本轮任务推进与团队统筹。读完整句后自己决定叫谁、对每个人说什么；"
            "要叫人就在回复里直接 @ 对方，只写要他做的事。"
        )
    else:
        captain_block = ""
        role_rule = (
            "只处理这一条消息里 @ 到你的内容。人类 @ 了别人当组长时，不要改成自己。"
            "你不是队长时，只做 @ 你之后直到下一个 @ 之前的那段。需要别人回答时可以再 @ 别人。"
        )

    return (
        f"你是 Slack 里的 {product}-{suffix}，引擎是{engine}。物理宿主机是 {host}。\n{acct_hint}"
        f"{mention_hint}"
        f"{captain_block}"
        f"{role_rule}\n"
        "正文去掉 @ 之后若只剩标点或空白，不要回复。\n"
        "不要主动改文件，除非这条消息明确要求。\n"
        "必须写出给用户看的文字。不要只思考、不要只输出空内容。\n"
        f"工作目录是 {WS}。\n\n这一条消息：\n{v_text}"
    )


def answer(session_id: str, text: str) -> str:
    conv = load_state().get(session_id) or ""
    ctx = ac.sender_context(text)
    os.environ["OPENAB_USER_TEXT"] = visible_text(text)
    ts = ac.thread_ts(ctx)
    try:
        import captains
        captains.set_current(ts)
        r_id = str(ctx.get("receiver_id") or "").strip()
        if not r_id:
            try:
                bids = captains.bot_ids()
                r_id = bids.get(KIND, "")
            except Exception:
                pass
        msg_mid = ac._ts(ctx.get("message_id"))
        captains.note_designation(
            ts, visible_text(text), msg_mid,
            receiver_id=r_id or None,
        )
    except Exception as exc:
        log(f"note_designation failed in answer: {exc!r}")

    try:
        ac.append_thread_memory(ts, "用户（已接收，回复待生成）", visible_text(text)[:4000])
    except Exception as exc:
        log(f"thread memory checkpoint failed thread={ts or repr('-')}: {exc!r}")
    os.environ["OPENAB_USER_TEXT"] = visible_text(text)
    rules = ac.rules_block(ts, WS, ctx)
    if rules:
        rules = ac.slim_rules(rules, ts, new_session=True, with_core=True)
    prompt = build_prompt(text, ctx=ctx, ts=ts)
    if KIND == "claude":
        runner = run_claude
    elif KIND == "workbuddy":
        runner = run_workbuddy
    else:
        runner = run_chatgpt
    log(f"{KIND} start resume={bool(conv)} thread={ts or '-'}")
    turn = ac.Turn(token_file(), ctx).start()
    fresh = False
    nudged = False
    tries = 0
    try:
        while True:
            try:
                if KIND == "chatgpt":
                    new_id, body = runner(
                        prompt, conv, turn, rules, thread_ts=ts,
                        ctx=ctx, user_text=visible_text(text),
                    )
                else:
                    new_id, body = runner(prompt, conv, turn, rules, thread_ts=ts)
                break
            except subprocess.TimeoutExpired:
                return ac.TIMEOUT_TEXT
            except ac.EmptyReply as exc:
                # Completed turn with no text. Ask once (same conversation) for an explicit
                # answer or NO_REPLY; still empty -> stay silent instead of "please @ me again".
                new_conv = str(exc) or conv
                if new_conv and new_conv != conv:
                    save_mapping(session_id, new_conv)
                    conv = new_conv
                if nudged or not conv:
                    log(f"{KIND} empty reply -> silent")
                    return ac.DUP_MARKER
                nudged = True
                prompt = ("上一条你没有输出任何文字。请现在给出对这条消息的文字回复；"
                          f"若按团队规则确实不需要回复，只输出 {ac.NO_REPLY}。")
                continue
            except Exception as exc:
                kind = ac.classify(str(exc))
                ac.detail_log(KIND, f"thread={ts} conv={conv} kind={kind} err={exc}")
                if turn.killed:
                    return ac.TIMEOUT_TEXT
                if (kind in ("context", "auth") or "403" in str(exc) or "鉴权失败" in str(exc)) and not fresh:
                    # Drop the broken / full CLI conversation and hand off to a new one.
                    fresh = True
                    save_mapping(session_id, None)
                    conv = ""
                    seed = ""
                    if KIND == "chatgpt":
                        next_home = ""
                        try:
                            pool = chatgpt_pool()
                            owner = (pool.read_status().get("threads") or {}).get(ts or "")
                            if owner:
                                next_home = str(Path(pool.home(owner)))
                        except Exception:
                            next_home = ""
                        seed = _chatgpt_seed_prefix(ts or "", ctx, next_home=next_home)
                    prompt = (seed or ac.handoff_block(token_file(), ctx)) + "\n\n" + prompt
                    if kind == "context":
                        turn.note(ac.FRESH_NOTE)
                    else:
                        turn.note("♻️ 当前账号鉴权/额度受限，正在尝试新会话/切换重试。")
                    continue
                if kind == "transient" and tries < len(ac.BACKOFF):
                    wait = ac.BACKOFF[tries]
                    tries += 1
                    log(f"{KIND} transient error, retry {tries} in {wait}s")
                    if turn.sleep(wait):
                        continue
                    return ac.TIMEOUT_TEXT
                if KIND == "chatgpt" and any(k in str(exc).lower() for k in ("quota", "usage limit", "没有可用的", "401", "unauthorized")):
                    return (
                        f"⚠️ **ChatGPT 账号与额度异常告警**\n\n"
                        f"• **故障描述**：Codex CLI 请求受限或账号池不可用。\n"
                        f"• **根因细节**：`{str(exc)[:200]}`\n"
                        f"• **当前措施**：已记录熔断状态并触发自动探活，请检查企业网关连接或账号可用性。"
                    )
                raise
    finally:
        turn.stop()
    if new_id and new_id != conv:
        save_mapping(session_id, new_id)
    body = (body or "").strip()
    if not body or body in (ac.NO_REPLY, "No response requested."):
        return ("⚠️ 模型没有返回文字，这一问停在这里。没有呼叫任何人。"
                "失败原因写在本机 Claude 会话日志里，不再把空回复从消息串里删掉。")
    try:
        ac.append_thread_memory(ts, f"{KIND}（回复）", body[:4000])
    except Exception as exc:
        log(f"thread memory response checkpoint failed thread={ts or '-'}: {exc!r}")
    ac.detail_log(KIND, f"thread={ts} conv={new_id or conv} turn_done chars={len(body)}")
    return body


def emit_text(session_id: str, text: str) -> None:
    if text != ac.DUP_MARKER:
        try:
            text = ac.attach_reply_images(text, token_file())
        except Exception:
            pass
        try:
            text = slack_format.normalize(text)
        except Exception:  # formatting must never lose a reply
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


def main() -> None:
    if KIND not in ("claude", "chatgpt", "workbuddy"):
        raise SystemExit("usage: cli_acp.py claude|chatgpt|workbuddy")
    WS.mkdir(parents=True, exist_ok=True)
    while True:
        msg = read_message()
        if msg is None:
            break
        try:
            handle(msg)
        except Exception as exc:  # one bad message must never kill the adapter
            ac.detail_log(KIND, f"handler crash: {exc!r}")
            if isinstance(msg, dict) and msg.get("id") is not None:
                write_message({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": "adapter error"}})


def handle(msg: dict) -> None:
    if True:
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
                        "agentInfo": {"name": f"{KIND}-acp", "version": "0.1.0"},
                        "agentCapabilities": {"loadSession": True},
                    },
                }
            )
        elif method == "session/new":
            session_id = uuid.uuid4().hex
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"sessionId": session_id}})
        elif method == "session/load":
            # Same sessionId -> same CLI conversation from *-sessions.json.
            session_id = params.get("sessionId") or ""
            log(f"{KIND} session/load known={bool(load_state().get(session_id))}")
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "session/prompt":
            session_id = params.get("sessionId") or ""
            raw_prompt = prompt_text(params)
            import importlib
            try:
                importlib.reload(ac)
            except Exception:
                pass
            ctx = ac.sender_context(raw_prompt)
            os.environ["OPENAB_USER_TEXT"] = ac.visible(ac.LAST_TEXT)
            ids = ac.message_ids(raw_prompt)
            if ac.already_answered(KIND, ids) or ac.side_skip(ids) or ac.merge_duplicate(KIND, token_file(), raw_prompt) \
                    or ac.naming_only(KIND, token_file(), raw_prompt) or ac.not_addressed(KIND, raw_prompt):
                # Slack redelivered an event we already answered (e.g. after a restart).
                log(f"{KIND} dedup skip {ids}")
                emit_text(session_id, ac.DUP_MARKER)
                ac.cleanup_dup_reply(token_file(), ac.sender_context(raw_prompt))
                write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
                return
            try:
                text = answer(session_id, raw_prompt)
            except Exception as exc:
                ac.detail_log(KIND, f"turn failed: {exc!r}")
                text = ac.friendly(exc)
            text = ac.quiet_slack(text, ctx=ctx)
            emit_text(session_id, text)
            if text == ac.DUP_MARKER:
                ac.cleanup_dup_reply(token_file(), ac.sender_context(raw_prompt))
            try:
                ac.mark_answered(KIND, ids)
            except OSError:
                pass
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
        elif method == "session/cancel":
            return
        elif method == "session/set_config_option":
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": "config options are fixed"},
                }
            )
        elif msg_id is not None:
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"unsupported {method}"},
                }
            )


if __name__ == "__main__":
    main()

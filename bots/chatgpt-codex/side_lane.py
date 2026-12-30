"""chatgpt-codex-new side lane: a later message in a thread runs in its own session of the thread's project.

Lives here, not in bin/acp_common.py, so edits to the shared adapter file cannot roll it back.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_runtime as ccn_ar  # noqa: E402
import pool as ccn_pool  # noqa: E402

ROUTING_RE = re.compile(r"workspace routing discovery (?:failed|timed out)", re.I)
FAILED_RE = re.compile(r'"type":"turn\.failed".*')
SIDE_CAP_SEC = 600  # a side turn gets at most 10 minutes


def run(item: dict, body: str, env: dict, *, log, extract, side_wait: int) -> str:
    thread = str(item.get("thread") or "side")
    lane = str(item.get("msg") or item.get("message_id") or "side")
    slot = ccn_ar.allocate_session(thread, lane=lane)
    ui_proj = ccn_ar.ensure_thread_project(thread, slot)
    log(f"side chatgpt-codex-new project check thread={thread} created={ui_proj['created']} "
        f"legacy_session_dropped={ui_proj['legacy_session_dropped'] or '-'}")
    os.environ["CODEX_NEW_LANE"] = lane
    os.environ["CODEX_NEW_SIDE"] = "1"
    mark = body.find("这是同一条 Slack 线程里后到的新消息")
    if mark > 0:
        try:
            ccn_ar.sync_codex_rules()
        except Exception as exc:
            log(f"side chatgpt-codex-new rules sync failed: {exc!r}")
        slim = ccn_ar.slim_rules(body[:mark].strip(), thread, new_session=not slot.get("conversation_id"))
        log(f"side chatgpt-codex-new rules slim body_chars {len(body)} -> {len(slim) + len(body) - mark}")
        body = slim + "\n\n你是 Slack 里的 ChatGPT-Codex-New（旁路）。" + body[mark:]
    body2 = ccn_ar.with_reuse_prefix(body, bool(slot.get("reused")))
    cfg = ccn_pool.load_config()
    names = ccn_ar.usable_accounts(ccn_pool.pick(thread, cfg=cfg) or [])
    if not names and cfg.get("accounts"):
        raise RuntimeError("chatgpt-codex-new 账号池暂无可用账号")
    if not names:
        raise RuntimeError("chatgpt-codex-new 未配置账号")
    home_bin = Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")) / ".local/bin/codex"
    last_error = ""
    for name in names[: max(1, int(cfg.get("max_account_attempts", 4) or 4))]:
        entry = ""
        try:
            with ccn_ar.run_slot(timeout=min(300, side_wait)):
                run_env, entry = ccn_ar.env_for_account(dict(env), name)
                run_env["CHATGPT_ACCOUNT_NAME"] = name
                conv = slot.get("conversation_id") or ""
                cmd = [str(home_bin), "exec", "--json", "--skip-git-repo-check",
                       "--dangerously-bypass-approvals-and-sandbox",
                       "-C", ui_proj["root"], "-m", str(cfg.get("model") or "gpt-6-luna")]
                cmd += ["resume", conv, "-"] if conv else ["-"]
                log(f"side chatgpt-codex-new acct={name} resume={bool(conv)} thread={thread} lane={lane}")
                proc = subprocess.run(cmd, cwd=ui_proj["root"], env=run_env, input=body2,
                                      capture_output=True, text=True,
                                      timeout=min(side_wait, SIDE_CAP_SEC), start_new_session=True)
        except TimeoutError as exc:
            last_error = str(exc)
            log(f"side chatgpt-codex-new run slot: {exc}")
            break
        except subprocess.TimeoutExpired:
            last_error = f"side timeout acct={name}"
            log(last_error)
            continue
        finally:
            if entry:
                try:
                    ccn_ar.writeback_auth(name, entry)
                except Exception as exc:
                    log(f"side chatgpt-codex-new auth writeback: {exc!r}")
        raw = (proc.stdout or "").strip()
        failed = FAILED_RE.search(raw)
        if failed or (proc.returncode != 0 and not raw):
            last_error = (failed.group(0) if failed else (proc.stderr or "side failed"))[-500:]
            if ROUTING_RE.search(last_error):
                ccn_pool.record_error(name, last_error, cooldown_min=15)
                log(f"side chatgpt-codex-new acct={name} routing discovery failed, paused 15 min, next")
                continue
            v = ccn_pool.verdict(last_error) if hasattr(ccn_pool, "verdict") else ""
            if v in ("quota", "invalid", "rate"):
                ccn_pool.record_error(name, last_error)
            if v == "invalid":
                ccn_ar.mark_rejected(name, last_error)
            log(f"side chatgpt-codex-new acct={name} {v or 'error'}, next")
            continue
        result = extract(raw)
        if not result:
            last_error = "empty side text"
            continue
        try:
            for line in raw.splitlines():
                if line.startswith("{"):
                    tid = json.loads(line).get("thread_id") or ""
                    if tid:
                        ccn_ar.bind_conversation(thread, slot["session_key"], tid)
                        break
        except Exception:
            pass
        if hasattr(ccn_pool, "record_ok"):
            ccn_pool.record_ok(name, thread)
        try:
            ccn_ar.append_project_memory(ui_proj["root"], thread, lane, str(item.get("text") or ""), result)
        except Exception as exc:
            log(f"side chatgpt-codex-new project memory: {exc!r}")
        return result
    raise RuntimeError(last_error or "chatgpt-codex-new 旁路失败")

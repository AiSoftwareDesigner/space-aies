#!/usr/bin/env python3
"""Newline JSON-RPC ACP adapter that runs the local agy CLI."""

import contextlib
import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acp_common as ac  # noqa: E402
import slack_format  # noqa: E402

ac.home_guard()
os.environ["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
import ide_catalog  # noqa: E402

WS = Path("/home/ubuntu/ai-group-chat/workspace")
AGY = "/home/ubuntu/.local/bin/agy"
STATE = Path("/home/ubuntu/ai-group-chat/agy-sessions.json")
BOT_NAME = "Antigravity-" + (os.environ.get("BOTS_NAME_SUFFIX") or "leishen")


def _load_agy_mod(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location("agy_" + name, Path(__file__).resolve().parent.parent / "agy" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AP = _load_agy_mod("pool")      # account pool (agy/pool.py)
AM = _load_agy_mod("memory")    # local per-thread memory (agy/memory.py)
MP = _load_agy_mod("model_policy")  # Opus first; Gemini only on explicit quota
AR = _load_agy_mod("app_runtime")  # single App data root + project/session slots


def _pool_detail(text: str, limit: int = 800) -> str:
    """Keep enough of the error for quota Resets-in / UNAUTHENTICATED classification."""
    return (text or '')[:limit]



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



def identity_fast(user: str) -> bool:
    """Short Slack identity / exact-token prompts must not tool-wander under TEAM_RULES."""
    u = (user or "").strip()
    if len(u) > 280:
        return False
    markers = (
        "只回复", "只回：", "只回:", "五个字符", "五个字",
        "_OK", "CURSOR_OK", "CLAUDE_OK", "AGY_OK", "CG_OK", "GEM_OK", "GROK_OK",
    )
    return any(m in u for m in markers)


def agy_env() -> dict:
    env = os.environ.copy()
    proxy = env.get("https_proxy") or env.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.setdefault(key, proxy)
    return env


def project_turn_rules(ts: str, ctx: dict) -> str:
    """Team rules live in the project's GEMINI.md (re-synced before every turn); the prompt carries only the short live part."""
    full = ac.rules_block(ts, WS, ctx)  # also refreshes captain / debate state for this turn
    if not ts or "【团队辩论合作】" in (ac.LAST_TEXT or ""):
        return ac.slim_rules(full, ts, new_session=False, with_core=True) if full else ""
    AR.sync_project_rules(ts, ac.slim_rules(full, ts, new_session=True, with_core=True))
    lines = [f"当前线程 thread_ts={ts}。团队规则和本线程记忆在本项目目录的 GEMINI.md 里，按它执行；只谈这条线程的任务。"]
    try:
        import captains
        cap = captains.rules_line(ts)
        if cap:
            lines.append(cap)
    except Exception as exc:
        log(f"captain line failed: {exc!r}")
    return "\n".join(lines)


def run_agy(session_id: str, text: str) -> str:
    global AP, AM, MP, AR
    try:
        AP = _load_agy_mod("pool")
        AM = _load_agy_mod("memory")
        MP = _load_agy_mod("model_policy")
        AR = _load_agy_mod("app_runtime")
    except Exception:
        pass
    state = load_state()
    conv = state.get(session_id) or ""
    user = ide_catalog.visible_text(text)
    ctx = ac.sender_context(text)
    ts = ac.thread_ts(ctx)
    fast = identity_fast(user)
    rules = "" if fast else project_turn_rules(ts, ctx)
    if fast:
        prompt = (
            "你是 Slack 里的 " + BOT_NAME + "。"
            "这是短身份/固定口令题：禁止调用任何工具（含 shell、读文件、grep、ls、写文件）。"
            "不要读 GEMINI.md / TEAM_RULES / MEMORY / 日志。"
            "直接用纯文字按用户要求回复；若要求固定口令（如 AGY_OK），正文必须包含该口令。"
            "第一句可写 " + BOT_NAME + "，然后立刻给出口令。\n\n这一条消息：\n"
            + user
        )
    else:
        prompt = (
            "你是 Slack 里的 " + BOT_NAME + "。回复第一句写明这个名字。"
            "只处理这一条消息里 @ 到你的内容。人类 @ 了别人当组长时，不要改成自己。"
            "正文去掉 @ 之后若只剩标点或空白，不要回复。"
            "不要改成罗列本机 IDE 对话目录。"
            "执行过程中不要输出英文进度旁白（如 I will wait...），最终只给一段完整中文回复。\n\n这一条消息：\n"
            + user
        )
    if rules:
        prompt = rules + "\n\n" + prompt
    cmd = [
        AGY,
        "--input-format",
        "text",
        "--output-format",
        "stream-json",  # live step events -> activity log (progress bar 动态); final "result" == old json
        "--model",
        MP.PRIMARY,  # claude-opus-4-6-thinking; Gemini only via model_policy quota fallback
        "--print-timeout",
        "125m",  # outer cap; the adapter's Turn stops true stalls (10 min idle) / 2 h cap
        "--mode",
        "accept-edits",  # plan has no effect with --disable-slash-commands
        # NOTE: do NOT pass --effort; model id already encodes effort (…-high) and conflicts.
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
    ]
    if fast:
        # Skip workspace GEMINI.md (~42KB) — identity prompts must not tool-wander or pay rule tax.
        empty = Path("/tmp/agy-identity-empty")
        empty.mkdir(exist_ok=True)
        cmd += ["--add-dir", str(empty)]
    else:
        cmd += ["--add-dir", str(WS)]
        if ts:
            cmd += ["--add-dir", AR.project_workspace_dir(ts)]
    # Single App: one shared data root; project name = Slack thread_ts.
    AR.ensure_layout()
    cmd += AR.project_argv(ts)
    slot = AR.allocate_session(ts or session_id, lane="main")
    c = AP.load_config()
    mem = AM.path("agy", ac.channel_id(ctx) or "nochan", ts or session_id)
    tkey = f"{ac.channel_id(ctx) or 'nochan'}:{ts}" if ts else session_id
    log(f"agy start resume={bool(conv)} thread={ts or '-'} fast={fast} project={slot['project']} slot={slot['session_key']} reused={slot['reused']}")
    turn = ac.Turn("agy-bot.token", ctx).start()
    turn.app_thread = ts or session_id
    turn.app_slot = slot["session_key"]
    tried: list[str] = []
    reasons: list[str] = []
    base_prompt = AR.with_reuse_prefix(prompt, slot.get("reused"))
    model_attempts = 0
    import uuid
    switch_trace = uuid.uuid4().hex
    AP.switch_event("selection-start", attempt_id=switch_trace, accounts=AP.pool_snapshot(c))
    held_lease = None
    try:
        while True:
            cands = [n for n in AP.pick(tkey, c) if n not in tried]
            if not cands:
                AP.refresh_table(c)
                occ = AP.occupied_skip_message(tkey, c)
                if occ:
                    return occ
                return AP.unavailable_message(c, tried, model_attempts)
            acct = cands[0]
            attempt_id = f"{switch_trace}:{len(tried) + 1}"
            AP.switch_event("selected", acct, attempt_id=attempt_id, order=len(tried) + 1)
            # 管理员：占用租约——已被其它线程占用的号，pick 已排除；这里再抢一次作双保险
            ok_lease, why_lease = AP.acquire_lease(acct, tkey)
            if not ok_lease:
                log(f"agy lease busy {acct}: {why_lease}; try next")
                tried.append(acct)
                reasons.append("occupied")
                continue
            held_lease = acct
            turn.held_lease = held_lease
            turn.tkey = tkey
            ready, why = AP.prepare_account(acct, c, attempt_id=attempt_id)
            if not ready:
                failure = "sync" if why.startswith("pull-failed") else ("quota" if why.startswith("all-models-quota") else "ticket")
                log(f"agy {failure} {acct} rejected before use: {AP.safe_error(why)}")
                if failure == "sync" or AP.ticket_hard(why):
                    AP.record(acct, failure, AP.safe_error(why)[:150], c=c, set_current=False)
                AP.release_lease(acct, tkey)
                held_lease = None
                turn.held_lease = None
                tried.append(acct)
                reasons.append(failure)
                continue
            # 恢复一账号一 HOME 并行：不再冷装到全局唯一票槽、不再因票锁对用户说「请稍后再@」
            model = MP.choose(acct)
            fell_back = model != MP.PRIMARY
            key = f"{slot['project']}@{slot['session_key']}@{acct}@{model or 'default'}"
            conv = slot.get("conversation_id") or load_state().get(key) or ""
            current_prompt = base_prompt
            if not conv and (tried or AM.load(mem)):
                seed = AM.seed(mem) or ac.handoff_block("agy-bot.token", ctx)
                current_prompt = seed + "\n\n" + base_prompt
            env = AP.env_for(acct, ac.apply_proxy(agy_env(), "agy"), c)
            try:
                AR.ensure_account_sees_projects(env.get("HOME") or AP.home(acct, c))
            except Exception as exc:
                log(f"agy project link warn: {exc!r}")
            fresh = False
            same_tries = 0
            switch = ""
            tried_models = {model}
            log(f"agy acct={acct} model={model} home={env.get('HOME')} lease=held")
            while True:
                full_cmd = MP.set_model(cmd, model)
                # Resume only this model's own conversation. Legacy keys are Gemini;
                # Opus uses a separate key so it never continues a Gemini session.
                full = full_cmd[:1] + ["--conversation", conv] + full_cmd[1:] if conv else list(full_cmd)
                try:
                    model_attempts += 1
                    AP.switch_event("model-call", acct, attempt_id=attempt_id, model=model, call=model_attempts)
                    response = agy_once(key, full, conv, turn, env, input_text=current_prompt)
                except subprocess.TimeoutExpired:
                    return ac.TIMEOUT_TEXT
                except CallHung as exc:
                    # One 8-minute stall is enough. Do not burn this account's quota cooldown,
                    # and do not hang a second time on the same account.
                    ac.detail_log("agy", f"thread={ts} acct={acct} conv={conv} HUNG: {exc}")
                    AP.record(acct, "hang", str(exc)[:150], c=c, set_current=False)
                    switch = "hang"
                    break
                except Exception as exc:
                    text = str(exc)
                    if getattr(exc, "errno", None) == 7 or "argument list too long" in text.lower():
                        ac.detail_log("agy", f"thread={ts} acct={acct} argv too long")
                        return "这一轮失败：发给模型的内容过长，换账号也一样。请把任务拆短后再 @ 我。"
                    if turn.killed:
                        return ac.TIMEOUT_TEXT
                    if not getattr(turn, "saw_tool", False) and MP.explicit_quota_exhausted(text):
                        nxt_m = MP.next_after_quota(acct, model, text, c=c, tried=tried_models)
                        if nxt_m:
                            ac.detail_log("agy", f"thread={ts} acct={acct} model={model} explicit quota; ladder -> {nxt_m}")
                            model = nxt_m
                            tried_models.add(model)
                            fell_back = True
                            key = f"{slot['project']}@{slot['session_key']}@{model or 'default'}"
                            conv = load_state().get(key) or ""
                            current_prompt = base_prompt
                            if not conv and (tried or AM.load(mem)):
                                seed = AM.seed(mem) or ac.handoff_block("agy-bot.token", ctx)
                                current_prompt = seed + "\n\n" + base_prompt
                            log(f"agy acct={acct} model={model} after explicit quota")
                            continue
                    v = AP.verdict(text)
                    kind = ac.classify(text)
                    ac.detail_log("agy", f"thread={ts} acct={acct} conv={conv} verdict={v} kind={kind} err={exc}")
                    perm_block = AP.permanent_block_reason(text) if hasattr(AP, "permanent_block_reason") else ""
                    if perm_block == "tos_violation":
                        switch = "tos"
                        ac.detail_log("agy", f"thread={ts} acct={acct} TOS_VIOLATION permanent ban; quarantining & switching")
                        AP.record(acct, "invalid", _pool_detail(text), c=c)
                        break
                    if perm_block == "subscription_required":
                        switch = "subscription"
                        ac.detail_log("agy", f"thread={ts} acct={acct} SUBSCRIPTION_REQUIRED; quarantining & switching")
                        AP.record(acct, "invalid", _pool_detail(text), c=c)
                        break
                    low = text.lower()
                    is_acct_ineligible = ("not eligible for antigravity" in low
                                          or "not eligible for gemini code assist" in low
                                          or "not currently available in your location" in low
                                          or "subscription_required" in low
                                          or "valid license of this product" in low)
                    is_global_location = ("unsupported_location" in low
                                          or "user location is not supported" in low
                                          or "location is not supported for the api" in low
                                          or "detected location: cn" in low)
                    if is_acct_ineligible and not is_global_location:
                        switch = "eligibility"
                        ac.detail_log("agy", f"thread={ts} acct={acct} single-account ineligible, cooling 24h & switching")
                        AP.record(acct, "invalid", "account not eligible in location (24h skip)", c=c)
                        break

                    if is_global_location:
                        # Shared egress/geo: 真实出口地区受限是网络问题，触发节点自愈
                        switch = "location"
                        ac.detail_log("agy", f"thread={ts} acct={acct} global location hit, triggering sync egress heal...")
                        turn.note("♻️ Antigravity 遇到出口地区受限，正在自动自愈切换节点...")
                        try:
                            heal_res = subprocess.run(
                                ["/usr/bin/python3", "/home/ubuntu/ai-group-chat/bin/agy_egress_heal.py", "--force"],
                                capture_output=True, text=True, timeout=90
                            )
                            # 严格成功：rc=0 + 可解析 JSON + status=healed + 同轮 egress.ok
                            # + US + 非空 IP；probe_ok_egress_unverified / failed / 缺字段一律未恢复。
                            heal_ok = False
                            heal_doc = {}
                            try:
                                raw_out = (heal_res.stdout or "").strip()
                                last_line = raw_out.splitlines()[-1] if raw_out else ""
                                heal_doc = json.loads(last_line) if last_line else {}
                                if not isinstance(heal_doc, dict):
                                    heal_doc = {}
                            except Exception:
                                heal_doc = {}
                            eg = heal_doc.get("egress") if isinstance(heal_doc.get("egress"), dict) else {}
                            st = str(heal_doc.get("status") or "")
                            if st == "probe_ok_egress_unverified":
                                heal_ok = False
                            elif (
                                heal_res.returncode == 0
                                and st == "healed"
                                and eg.get("ok") is True
                                and str(eg.get("country") or "").upper() == "US"
                                and bool(str(eg.get("ip") or "").strip())
                            ):
                                heal_ok = True
                            if heal_ok:
                                log(f"egress healed successfully on location hit: {heal_res.stdout.strip()}")
                                turn.note("♻️ 出口已成功自愈切到可用美国节点，正在继续处理本轮提问...")
                                continue
                            log(
                                "egress heal not fully verified; "
                                f"rc={heal_res.returncode} out={(heal_res.stdout or '').strip()[:200]} "
                                f"err={(heal_res.stderr or '').strip()[:200]}"
                            )
                            turn.note("⚠️ 出口自愈未完成验证（节点可能已切，但出口/地区资格未证实），禁止当作已恢复。")
                        except Exception as e:
                            log(f"egress heal execution failed: {e}")
                        break
                    if v in ("quota", "invalid"):
                        switch = v
                        AP.record(acct, v, _pool_detail(text), c=c)
                        # Next loop iteration installs another account's ticket (cold switch).
                        break
                    if v == "rate":
                        if same_tries < 1:
                            same_tries += 1
                            log(f"agy rate limit on {acct}, one retry")
                            if turn.sleep(ac.BACKOFF[0]):
                                continue
                            return ac.TIMEOUT_TEXT
                        switch = "rate"
                        AP.record(acct, "rate", text[:150], c=c)
                        break
                    if kind == "context" and not fresh:
                        fresh = True
                        save_mapping(key, None)
                        conv = ""
                        seed = AM.seed(mem) or ac.handoff_block("agy-bot.token", ctx)
                        current_prompt = seed + "\n\n" + base_prompt
                        turn.note(ac.FRESH_NOTE)
                        continue
                    if kind == "context":
                        switch = "context"
                        AP.record(acct, "transient", "fresh session still failed", c=c, set_current=False)
                        break
                    if kind == "transient":
                        if same_tries < 1:
                            same_tries += 1
                            log(f"agy transient on {acct}, one retry")
                            if turn.sleep(ac.BACKOFF[0]):
                                continue
                            return ac.TIMEOUT_TEXT
                        switch = "transient"
                        AP.record(acct, "transient", text[:150], c=c, set_current=False)
                        break
                    switch = "other"
                    AP.record(acct, "transient", text[:150], c=c, set_current=False)
                    break
                if not (response or "").strip() or response.strip() == "（没有文字回复）":
                    AP.record(acct, "transient", "empty reply", c=c, set_current=False)
                    switch = "empty"
                    break
                MP.note_primary_ok(acct, model=model)
                AP.record(acct, "ok", c=c, thread=tkey)
                try:
                    AM.add(mem, "user", user, acct=acct)
                    AM.add(mem, "agy", response, acct=acct)
                except OSError:
                    pass
                if held_lease:
                    AP.release_lease(held_lease, tkey)
                    held_lease = None
                    turn.held_lease = None
                return response
            if held_lease:
                AP.release_lease(held_lease, tkey)
                held_lease = None
                turn.held_lease = None
            tried.append(acct)
            reasons.append(switch)
            # A dead proxy or a bug that hits every account should stop after two tries,
            # not walk the whole pool and cool healthy logins.
            if reasons.count("transient") >= 2:
                return ac.FRIENDLY["transient"]
            if reasons.count("hang") >= 2:
                return HUNG_TEXT
            if reasons.count("other") + reasons.count("empty") >= 2:
                return ac.FRIENDLY["other"]
            if reasons.count("location") >= 2:
                return (
                    "当前所有出口代理节点均被 Google 限制地区访问。后台自愈扫描全量候选节点后仍未通过资格检验。"
                    "请更新 Clash 订阅节点或由存活 Bot 执行 antigravity-healer 技能进行网络修复。"
                )
            nxt = [n for n in AP.pick(tkey, c) if n not in tried]
            why = {
                "quota": "额度用尽", "invalid": "需要重新登录", "rate": "被限流",
                "hang": "调用卡住", "transient": "网络失败", "context": "会话失效",
                "other": "调用失败", "empty": "没有文字回复",
                "location": "出口地区受限",
                "eligibility": "账号资格未通过",
                "tos": "账号 ToS 被封禁（已隔离）",
                "subscription": "账号订阅已失效（free-tier/无许可证）",
                "occupied": "账号占用中",
            }.get(switch, "调用失败")
            log(f"agy account {acct} {switch}; switching to {nxt[:1]}")
            if switch not in ("eligibility", "location"):
                turn.note(f"♻️ Antigravity 账号 {acct} {why}，" +
                          (f"自动切换到 {nxt[0]} 重试这条消息（已带上本线程本地记忆）。" if nxt else "没有其他可用账号。"))
    finally:
        if held_lease:
            try:
                AP.release_lease(held_lease, tkey)
            except Exception:
                pass
            held_lease = None
            turn.held_lease = None
        turn.stop()


def skey(session_id: str, acct: str, c=None, model: str | None = None) -> str:
    """agy conversations live in the account's HOME, so the mapping is per account.
    The keyring (system) account keeps the old plain key for backward compatibility.
    Legacy values were Gemini sessions. Opus keeps a separate suffix so a model
    switch never resumes the other model's conversation."""
    a = AP.account(c or AP.load_config(), acct) or {}
    base = session_id if a.get("mode") == "system" else f"{session_id}@{acct}"
    if model and model != MP.FALLBACK:
        return f"{base}@{model}"
    return base


class CallHung(RuntimeError):
    pass


HUNG_TEXT = ("⏱ 这一轮已停止：两个账号都卡住了（每个约 {m} 分钟没有进展）。"
             "请稍后在本线程再 @ 我一次。").format(m=ac.CALL_IDLE_SEC // 60)


TOOL_LABELS = {
    "view_file": "阅读", "list_dir": "查看目录", "grep_search": "搜索代码", "find_by_name": "查找文件",
    "run_command": "执行命令", "command_status": "查看命令输出", "send_command_input": "命令输入",
    "write_to_file": "写入文件", "replace_file_content": "修改文件", "multi_replace_file_content": "修改文件",
    "sed_file": "修改文件", "notebook_edit": "编辑 notebook", "notebook_execution": "运行 notebook",
    "read_url_content": "读取网页", "search_web": "网页搜索", "open_browser_url": "打开网页",
    "read_browser_page": "读取网页", "browser_subagent": "浏览器子任务", "invoke_subagent": "子代理执行",
    "call_mcp_tool": "调用 MCP 工具", "generate_image": "生成图片", "manage_task": "更新任务",
    "run_workflow": "运行工作流", "wait": "等待", "wait_5_seconds": "等待",
}
_QUIET_TOOLS = {"finish", "ask_permission", "ask_custom_permission", "list_permissions", "wait_5_seconds"}
_TARGET_KEYS = ("AbsolutePath", "TargetFile", "FilePath", "File", "DirectoryPath", "SearchPath",
                "SearchDirectory", "Path", "Url", "URL", "Query", "CommandLine", "Command", "Pattern")


def _short(v: str) -> str:
    v = " ".join(str(v).split())
    if v.startswith("/"):
        ws = str(WS) + "/"
        v = v[len(ws):] if v.startswith(ws) else "/".join(v.rstrip("/").split("/")[-2:])
    return v[:70] + ("…" if len(v) > 70 else "")


def describe_tool(info: dict) -> str:
    """One readable Chinese line for an agy tool step, e.g. "阅读 bin/progress_bar.py"."""
    name = str(info.get("name") or "")
    if not name or name in _QUIET_TOOLS or name.startswith("browser_") and name != "browser_subagent":
        return ""
    params = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
    target = next((params[k] for k in _TARGET_KEYS if isinstance(params.get(k), str) and params[k].strip()), "")
    if not target:
        target = next((v for v in params.values() if isinstance(v, str) and 0 < len(v.strip()) <= 200), "")
    label = TOOL_LABELS.get(name, name)
    return f"{label} {_short(target)}".strip() if target else label


def run_stream(cmd: list, *, cwd: str, env: dict, turn, input_text: str = "") -> tuple:
    """Like ac.run_cli, but reads agy's stream-json live: every tool step becomes an activity event
    (progress bar 动态) and keeps the turn's stall timer fresh. Returns (rc, out, err, timed_out) where
    out is the final "result" object as JSON (same shape as --output-format json)."""
    if turn.killed:
        return -9, "", "", True
    ts = getattr(turn, "ts", "") or ""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if input_text else subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
    if input_text:
        try:
            proc.stdin.write(input_text)
            proc.stdin.close()
        except Exception:
            pass
    turn.hung = False
    turn.saw_tool = False
    turn.proc = proc
    err_buf: list[str] = []
    reader = threading.Thread(target=lambda: err_buf.append(proc.stderr.read() or ""), daemon=True)
    reader.start()
    result = None
    other: list[str] = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                other.append(line)
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("event")
            if kind == "result":
                result = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                continue
            if kind != "step_update":
                if kind not in ("init",):
                    other.append(line)
                continue
            su = ev.get("step_update") or {}
            try:
                turn.touch("agy step")
                if getattr(turn, "held_lease", None) and getattr(turn, "tkey", None):
                    try:
                        AP.refresh_lease(turn.held_lease, turn.tkey)
                    except Exception:
                        pass
                if su.get("step_type") == "tool":
                    if su.get("state") in ("ACTIVE", "DONE"):
                        turn.saw_tool = True
                    desc = describe_tool(su.get("tool_info") or {"name": su.get("tool_name")})
                    if desc and su.get("state") == "ACTIVE":
                        ac.set_current(ts, desc)
                    elif desc and su.get("state") == "DONE":
                        ac.note_event(ts, desc)
                    elif su.get("state") not in ("ACTIVE", "DONE"):
                        ac.set_current(ts, "")
                elif su.get("step_type") == "agent_response" and su.get("state") == "ACTIVE" and su.get("text_delta"):
                    ac.set_current(ts, "整理回复")
            except Exception as exc:  # activity logging must never break a turn
                log(f"agy stream event error: {exc!r}")
        proc.wait()
        reader.join(5)
    finally:
        turn.proc = None
        try:
            ac.set_current(ts, "")
        except Exception:
            pass
    out = json.dumps(result, ensure_ascii=False) if result is not None else "\n".join(other)
    return proc.returncode, out, "".join(err_buf), turn.killed


def agy_once(session_id: str, cmd: list, conv: str, turn, env=None, input_text: str = "") -> str:
    cwd = AR.DATA_ROOT if env and env.get("HOME") == AR.DATA_ROOT else str(WS)
    code, out, err, timed_out = run_stream(cmd, cwd=cwd, env=env or ac.apply_proxy(agy_env(), "agy"), turn=turn, input_text=input_text)
    if getattr(turn, "hung", False) and not turn.killed:
        raise CallHung(f"no CPU for {ac.CALL_IDLE_SEC}s")
    if timed_out:
        raise subprocess.TimeoutExpired("agy", ac.KILL_SEC)
    raw = (out or "").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        detail = (err or raw or "agy 没有输出").strip()[-1500:]
        # With a stored conversation a non-JSON answer means the conversation is unusable.
        raise RuntimeError(("JSONDecodeError " if conv else "") + detail) from None
    if data.get("conversation_id") and data["conversation_id"] != conv:
        save_mapping(session_id, data["conversation_id"])
        thread = getattr(turn, "app_thread", None)
        slot_key = getattr(turn, "app_slot", None)
        if thread and slot_key:
            try:
                AR.bind_conversation(thread, slot_key, data["conversation_id"])
            except Exception as exc:
                log(f"agy bind_conversation warn: {exc!r}")
    response = ac.strip_narration(str(data.get("response") or ""))
    status = data.get("status")
    # Non-SUCCESS often still carries the full reply (tool error after the answer).
    # Deliver that text whole.
    if response:
        if status not in (None, "SUCCESS"):
            log(f"agy status {status}; delivering full response ({len(response)} chars)")
        return response
    if status not in (None, "SUCCESS"):
        err_msg = str(data.get("error") or status or "agy 返回失败")
        tail = ac.NOISE_RE.sub("", err or "").strip()[-600:]
        raise RuntimeError((err_msg[:800] + (" | " + tail if tail else "")))
    return "（没有文字回复）"


def emit_text(session_id: str, text: str) -> None:
    if text != ac.DUP_MARKER:
        try:
            text = ac.attach_reply_images(text, "agy-bot.token")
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


def main() -> None:
    WS.mkdir(parents=True, exist_ok=True)
    while True:
        msg = read_message()
        if msg is None:
            break
        try:
            handle(msg)
        except Exception as exc:  # one bad message must never kill the adapter
            ac.detail_log("agy", f"handler crash: {exc!r}")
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
                        "agentInfo": {"name": "agy-acp", "version": "0.1.0"},
                        "agentCapabilities": {"loadSession": True},
                    },
                }
            )
        elif method == "session/new":
            session_id = uuid.uuid4().hex
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"sessionId": session_id},
                }
            )
        elif method == "session/load":
            # Same sessionId -> same agy conversation from agy-sessions.json.
            session_id = params.get("sessionId") or ""
            log(f"agy session/load known={bool(load_state().get(session_id))}")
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
            if ac.already_answered("agy", ids) or ac.side_skip(ids) or ac.merge_duplicate("agy", "agy-bot.token", raw_prompt) \
                    or ac.naming_only("agy", "agy-bot.token", raw_prompt) or ac.not_addressed("agy", raw_prompt):
                log(f"agy dedup skip {ids}")
                emit_text(session_id, ac.DUP_MARKER)
                ac.cleanup_dup_reply("agy-bot.token", ac.sender_context(raw_prompt))
                write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
                return
            try:
                text = run_agy(session_id, raw_prompt)
            except Exception as exc:
                import traceback
                ac.detail_log("agy", f"turn failed: {exc!r}\n{traceback.format_exc()}")
                text = ac.friendly(exc)
            text = ac.quiet_slack(text, ctx=ctx)
            emit_text(session_id, text)
            if text == ac.DUP_MARKER:
                ac.cleanup_dup_reply("agy-bot.token", ac.sender_context(raw_prompt))
            try:
                ac.mark_answered("agy", ids)
            except OSError:
                pass
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"stopReason": "end_turn"},
                }
            )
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

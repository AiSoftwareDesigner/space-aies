#!/usr/bin/env python3
"""Shared helpers for the OpenAB ACP adapters (agy_acp.py, cli_acp.py, cursor_acp_retry.py).

- home_guard(): refuse to run unless OpenAB started us with HOME=<root>/state/<bot>.
  A shared ~/.openab/thread_map.json once made one bot session/load another bot's
  session ("connection closed" / Broken pipe).
- sender_context parsing: thread ts / channel / message ids of THIS message only.
- rules_block(): rules/TEAM_RULES.md + this thread's THREAD_<ts>_MEMORY.md (tail 4000 chars).
- Turn: progress note in the Slack thread at 1 min and 5 min, kill at 10 min.
  OpenAB 0.10 with streaming=false posts only once at the end of a turn, so notes go
  out via chat.postMessage with this bot's own token.
- classify()/friendly(): context-limit or broken session -> fresh session + handoff;
  transient network -> retry 5/15/45 s; Slack only ever sees short Chinese text,
  details go to logs/<bot>-adapter.log.
- dedup of Slack message ids across restarts; locked atomic session json.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import http.client
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))
RULES = ROOT / "rules" / "TEAM_RULES.md"
LOGS = ROOT / "logs"
MEMORY_TAIL = 4000
HISTORY_LIMIT = 20
NOTE_1_SEC = int(os.environ.get("BOTS_PROGRESS_1", "60"))
NOTE_2_SEC = int(os.environ.get("BOTS_PROGRESS_2", "300"))
KILL_SEC = int(os.environ.get("BOTS_KILL_SEC", "600"))
STALL_SEC = int(os.environ.get("BOTS_STALL_SEC", "600"))      # no activity this long -> stop
CAP_SEC = int(os.environ.get("BOTS_CAP_SEC", "7200"))         # absolute safety cap per turn
CALL_IDLE_SEC = int(os.environ.get("BOTS_CALL_IDLE_SEC", "480"))  # one CLI call with ~no CPU this long -> hung
CALL_IDLE_CPU = float(os.environ.get("BOTS_CALL_IDLE_CPU", "1.0"))  # CPU seconds that count as "doing something"
TICK_SEC = float(os.environ.get("BOTS_TICK_SEC", "15"))
NOTE_EVERY_SEC = int(os.environ.get("BOTS_NOTE_EVERY", "60"))
BACKOFF = (5, 15, 45)
DEFAULT_PROXY = "http://127.0.0.1:7890"
PROGRESS_PREFIX = "⏳ 还在处理"
FRESH_NOTE = "♻️ 上下文已满/会话失效，已自动开新会话继续（已带上本线程最近消息和规则）。"
TIMEOUT_TEXT = (
    "⏱ 这一轮的模型调用挂死，已杀掉该次调用并继续任务。"
    "本线程的上下文还在：在这条线程里再 @ 我并说「继续」即可接着做；"
    "任务太大的话请拆成几步分别 @ 我。"
)
FRIENDLY = {
    "context": "这条线程的会话出了问题，自动开新会话后仍然失败。请在本线程再 @ 我一次。",
    "transient": "当前模型容量紧张或网络暂不可用，已自动切换/重试仍失败。请过一两分钟在本线程再 @ 我一次。",
    "auth": "当前模型账号鉴权失效或卡密额度异常（细节已记日志）。已通知账号池排查，请稍后重试。",
    "other": "这一轮处理失败（细节已记到本机日志）。请换个说法或稍后在本线程再 @ 我一次。",
}
CTX_RE = re.compile(r"<sender_context>\s*(.*?)\s*</sender_context>", re.S)
TS_RE = re.compile(r"^\d{9,11}(\.\d+)?$")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|xox[a-z]-[A-Za-z0-9\-]{8,}|xapp-[A-Za-z0-9\-]{8,}|Bearer\s+\S+)")
CONTEXT_RE = re.compile(
    r"context.{0,3}length|context.window|maximum context|prompt is too long|too many tokens|"
    r"input is too long|exceeds? the (?:model'?s )?(?:context|maximum)|token limit|"
    r"conversation not found|no conversation found|session not found|no such session|"
    r"could not (?:resume|load)|failed to (?:resume|load)|resume failed|invalid (?:conversation|session)|"
    r"corrupt|没有返回 JSON|JSONDecodeError|session/load failed",
    re.I,
)
TRANSIENT_RE = re.compile(
    r"ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|connection (?:refused|reset|closed)|"
    r"127\.0\.0\.1:7890|proxy|\b(?:429|500|502|503|504|529)\b|too many requests|rate.?limit|overloaded|"
    r"selected model is at capacity|model is at capacity|try a different model|"
    r"deadline_exceeded|PING timed out|RetriableError|timed? ?out|network|socket hang up|"
    r"temporarily unavailable|service unavailable|bad gateway|"
    # Go net/http flakes (Eligibility userinfo / loadCodeAssist / oauth token refresh)
    r"\bunexpected EOF\b|\bEOF\b|"
    # Geo / shared-egress eligibility flaps (axis-4); retry after heal, not opaque "other"
    r"Eligibility check failed|not currently available in your location|地区资格未通过|出口地区资格",
    re.I,
)


AUTH_RE = re.compile(
    r"\b(?:401|402|403)\b|卡密|Failed to authenticate|unauthorized|invalid_api_key|token.?expired|account.?expired|"
    # Account-pool exhaustion must not fall through to FRIENDLY["other"]
    # (was: "这一轮处理失败…本机日志" — hides quota/cooldown root cause).
    r"账号池暂无可用账号|暂无可用账号|额度/冷却|额度(?:用尽|耗尽|不足)|"
    r"Individual quota reached|quota.?exhausted|no available account|refresh_token_invalidated",
    re.I,
)


# ---------- logging / errors ----------

def log(msg: str) -> None:
    print(scrub(msg), file=sys.stderr, flush=True)


def scrub(text: str) -> str:
    return SECRET_RE.sub("[redacted]", str(text))


def detail_log(bot: str, msg: str) -> None:
    try:
        LOGS.mkdir(exist_ok=True)
        path = LOGS / f"{bot}-adapter.log"
        if path.exists() and path.stat().st_size > 5_000_000:
            os.replace(path, path.with_suffix(".log.1"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + scrub(msg).rstrip() + "\n")
    except OSError:
        pass


# CLI stderr noise that must never drive classification (e.g. codex printing
# "failed to load skill ...: invalid name" on every run matched "failed to load"
# and turned every empty reply into a bogus "context" -> fresh session -> fail).
NOISE_RE = re.compile(
    r"^.*(?:failed to load skill|Model metadata for `[^`]*` not found|Reading additional input from stdin).*$",
    re.I | re.M,
)
NO_REPLY = "NO_REPLY"


class EmptyReply(RuntimeError):
    """The CLI finished the turn normally but produced no text (model chose silence)."""


def classify(text: str) -> str:
    text = NOISE_RE.sub("", str(text or ""))
    if CONTEXT_RE.search(text):
        return "context"
    if TRANSIENT_RE.search(text):
        return "transient"
    if AUTH_RE.search(text):
        return "auth"
    return "other"


def friendly(exc_or_text) -> str:
    return FRIENDLY[classify(str(exc_or_text))]


def is_friendly_error(text: str) -> bool:
    body = (text or "").strip()
    return any(body == v or v in body for v in FRIENDLY.values()) or bool(
        re.search(r"这一轮处理失败|这条线程的会话出了问题|当前模型容量紧张|当前模型账号鉴权失效", body)
    )


def home_guard(bot: str = "") -> None:
    home = os.environ.get("HOME", "")
    real = os.path.realpath(home) if home else ""
    state = os.path.realpath(str(ROOT / "state"))
    if not real.startswith(state + os.sep):
        log(
            f"REFUSE: HOME={home!r} is not under {state}/<bot>. "
            "Start OpenAB only through bin/run-openab.sh with OPENAB_HOME set."
        )
        raise SystemExit(3)
    # Who am I, for tools the CLI runs (bin/debate.py selfsign). HOME is replaced with the
    # real home right after this guard, so remember state/<bot> here. Not OPENAB_BOT on purpose.
    os.environ.setdefault("OPENAB_SELF", os.path.basename(real))


# ---------- sender_context ----------

def all_contexts(text: str) -> list[dict]:
    out = []
    for raw in CTX_RE.findall(text or ""):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


WAKE_MARK = "进度条检测到本线程队长已停"
WAKE_TURN = False  # this turn was started by openab-progress's wake mention -> reply stays off Slack


LAST_TEXT = ""  # the human-visible message text of the prompt being handled (for the ack / duplicate merge)


INCOMING_CTX: dict = {}  # sender of the prompt currently being handled


def sender_context(text: str) -> dict:
    global WAKE_TURN, LAST_TEXT, INCOMING_CTX
    tail = (text or "").rsplit("</sender_context>", 1)[-1]
    WAKE_TURN = WAKE_MARK in tail
    LAST_TEXT = tail.strip()
    found = all_contexts(text)
    ctx = found[-1] if found else {}
    INCOMING_CTX = ctx
    # 谁叫我回谁：OpenAB 路径也记下本轮呼叫者
    try:
        sid = str(ctx.get("sender_id") or "").strip()
        if re.match(r"^U[A-Z0-9]+$", sid):
            os.environ["OPENAB_SENDER_ID"] = sid
    except Exception:
        pass
    return ctx


def _ts(value) -> str:
    value = str(value or "").strip()
    if value.startswith("slack:"):
        value = value[6:]
    return value if TS_RE.match(value) else ""


def thread_ts(ctx: dict) -> str:
    for key in ("thread_id", "thread_ts", "message_id", "timestamp"):
        value = _ts(ctx.get(key))
        if value:
            return value
    return ""


def channel_id(ctx: dict) -> str:
    for key in ("channel_id", "channel"):
        value = str(ctx.get(key) or "").strip()
        if re.match(r"^[CDG][A-Z0-9]{6,}$", value):
            return value
    return ""


def message_ids(text: str) -> list[str]:
    ids = []
    for ctx in all_contexts(text):
        mid = _ts(ctx.get("message_id"))
        if mid:
            ids.append(f"{channel_id(ctx)}:{mid}")
    return ids


def addressed_line(ctx: dict | None) -> str:
    """openab strips this bot's own <@me> from the prompt, so the model once concluded
    「未被点名，静默待命」 and answered · to a task assigned to it (管理员 2026-10-19). Only addressed
    turns reach the model, so say so explicitly."""
    if not ctx or WAKE_TURN or os.environ.get("OPENAB_DEBATE"):
        return ""
    sid = str(ctx.get("sender_id") or "")
    if not sid:
        return ""
    name = bot_user_ids().get(sid, "")
    who = f"<@{sid}>" + (f"（{name}）" if name else "")
    return ("【点名提示（适配器注入，优先于「没被点名就静默」等条款）】这条消息是 " + who +
            " 发来的，并且 @ 了你本人——Slack 会把你自己的 @ 从正文里删掉，所以正文里看不到你的名字，"
            "但你确实被点名、被派活了。正文里单独成行、前面没有别人 @ 的那一句，就是给你的。只做那一句。禁止说没 @ 你。""必须执行并给出回复：禁止只回 ·、禁止以「未被点名 / 安静模式 / 等队长」为由静默。"
            "做完、卡住或需要审核时，最终回复第一行写「✅ 完成 / ⚠️ 卡住 / 🔍 待审核」并 @ " + f"<@{sid}>" + "。")



def thread_roster_line(ctx: dict | None) -> str:
    """Locked temp-team first; else who already posted. Never invent full machine roster."""
    if not ctx:
        return ""
    channel, ts = channel_id(ctx), thread_ts(ctx)
    if not (channel and ts):
        return ""
    known = known_bots()
    self_uid = str(ctx.get("receiver_id") or "")
    locked_uids: list[str] = []
    lock_data = None
    origin = ""
    origin_ch = channel
    token_hint = ""
    try:
        import backchannel as bc
        import captains
        origin = str(ctx.get("origin_ts") or "") or _bc_origin_ts(ctx)
        token_hint = captains.my_token()
        r_origin, r_ch, r_tok = captains._resolve_origin_thread(origin or ts, channel, token_hint)
        origin = r_origin or origin or ts
        origin_ch = r_ch or channel
        token_hint = r_tok or token_hint
        captains.sync_thread_team_from_slack_root(origin, origin_ch, token_hint)
        locked_uids = list(bc.locked_team_uids(ts, origin) or [])
        lock_data = bc.load_thread_team_lock(ts, origin)
        if lock_data and isinstance(lock_data.get("captain"), dict):
            lock_cap_uid = str(lock_data["captain"].get("user_id") or "").strip()
            if lock_cap_uid and lock_cap_uid.startswith(("U", "W")) and lock_cap_uid not in locked_uids:
                locked_uids.append(lock_cap_uid)
    except Exception as exc:
        log(f"locked team roster failed: {exc!r}")
        locked_uids = []
    if locked_uids or lock_data:
        lines = []
        for uid in locked_uids:
            if uid == self_uid:
                continue
            name = known.get(uid) or uid
            lines.append(f"- {name} <@{uid}>")
        if not lines:
            return (
                "【本场锁定临时团队】花名册已锁定，但除你以外没有其他成员（0 名外部成员）。"
                "禁止改叫雷神默认全员或本串发过言的路人；也严禁把分工子任务派发给自己或在协作串自己 @ 自己签字定稿。"
                "若人类最新消息要求团队全员协作，请在原串直接说明『当前花名册仅锁定你自己』并请人类确认成员，或单人直接作答。"
            )
        body = "\n".join(lines)
        return (
            "【本场锁定临时团队】只准呼叫下面这些人（来自 THREAD_*_TEAM.json / 人类开串或点名），"
            "禁止用「本串发过言的人」或雷神默认全员顶替。"
            + "\n" + body + "\n"
            + "你是队长、并且这句是让你呼叫成员时：只叫上面这些人。"
            "在回复里写成 `<@用户编号>`，后面紧跟要他做的那一句。不要写 @显示名，不要叫名单以外的人，不要写〔分组呼叫〕，不要运行 debate.py。"
        )
    token = token_hint
    if not token:
        try:
            import captains
            token = captains.my_token()
        except Exception:
            return ""
    if not token:
        return ""
    q_ts = origin or ts
    q_ch = origin_ch or channel
    try:
        data = slack_api(token, "conversations.replies", {"channel": q_ch, "ts": q_ts, "limit": 200}, get=True)
    except Exception as exc:
        log(f"thread roster failed: {exc!r}")
        return ""
    msgs = data.get("messages") or []
    # Double guard: if first human message already @>=2 bots (not @all/@leishen), lock to those only
    root_bot_uids: list[str] = []
    try:
        import captains
        for msg in msgs:
            if not msg.get("bot_id") and not msg.get("subtype") and str(msg.get("user") or "") not in known:
                rt = captains.strip_quoted(msg.get("text") or "")
                if not captains._WHOLE_GROUP_ROOT_RE.search(rt):
                    cand = [
                        u for u in re.findall(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", rt)
                        if u in known
                    ]
                    if len(dict.fromkeys(cand)) >= 2:
                        root_bot_uids = list(dict.fromkeys(cand))
                break
    except Exception:
        root_bot_uids = []

    if root_bot_uids:
        seen = [u for u in root_bot_uids if u != self_uid]
    else:
        seen = []
        for msg in msgs:
            uid = str(msg.get("user") or "")
            name = known.get(uid) or ""
            if name and uid != self_uid and uid not in seen and "think16" not in name.lower():
                seen.append(uid)
            # Also include bots explicitly @mentioned in human messages before they reply
            if not msg.get("bot_id") and uid not in known:
                for m_uid in re.findall(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", msg.get("text") or ""):
                    m_name = known.get(m_uid) or ""
                    if m_name and m_uid != self_uid and m_uid not in seen and "think16" not in m_name.lower():
                        seen.append(m_uid)
        # Only when root did NOT select >=2 specific bots and no subset lock exists, allow whole-team expansion
        try:
            user_txt = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""
            if user_txt and re.search(
                r"(?:联合.*团队|带领.*团队|团队成员|全员|全体|每个人|各自)", user_txt
            ):
                import backchannel as bc
                if not bc._EXPLICIT_TEAM_RESTRICTION.search(user_txt):
                    for l_uid in bc.leishen_uids():
                        l_name = known.get(l_uid) or ""
                        if l_uid and l_uid != self_uid and l_uid not in seen and "think16" not in l_name.lower():
                            seen.append(l_uid)
        except Exception:
            pass
    if not seen:
        return ""
    body = "\n".join(f"- {known.get(uid) or uid} <@{uid}>" for uid in seen)
    return (
        "【本消息串里的其他 bot】下面这些人在这条消息串里发过言，不含你自己，不含其他机器的同名 bot。"
        "若人类已在开场指定临时团队，以指定为准，不要把发过言的路人算进团队。"
        + "\n" + body + "\n"
        + "你是队长、并且这句是让你呼叫成员时：只叫上面这些人。"
        "在回复里写成 `<@用户编号>`，后面紧跟要他做的那一句。不要写 @显示名，不要叫名单以外的人，不要写〔分组呼叫〕，不要运行 debate.py。"
    )


def _resource_clause(ts: str, include_file: bool = True) -> str:
    """本机资源卡每轮都附。队长文件同一消息串每一版只附一次。"""
    try:
        import importlib.util
        path = "/home/ubuntu/ai-group-chat/bin/host_resources.py"
        spec = importlib.util.spec_from_file_location("host_resources", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.clause(ts, include_file=include_file)
    except Exception as exc:
        log(f"resource card failed: {exc!r}")
        return ""


def _captain_and_skill_clause(ts: str, user_text: str, is_cap: bool) -> str:
    """Inject dynamic Captain SOP for ANY designated captain + CodeGraph skill when code reading is triggered."""
    blocks = []
    if is_cap:
        blocks.append(
            "【当前队长强制履职 SOP 与交付门禁（任何 bot 担任队长均生效）】\n"
            "1. **CodeGraph 技能前置门禁**：凡涉及读代码、分析源码、调用链排查或改代码，进场必须优先使用 `~/.local/bin/` 下的 `codegraph` / `gitnexus` / `graphify`（按 `team/skills/code-graph/SKILL.md`）；若目标语言/仓库暂不支持，必须在汇报中如实披露已执行的命令及报错，严禁跳过不提或假装已建图。\n"
            "2. **Slack 真实文件附件硬门禁**：凡向人类汇报并产出 `.md` / `.html` / `.pdf` / `.png` 等交付文件（如 `workspace/*.md`、`COLLAB_*.md`、`DEBATE_*.md`），严禁只发本机路径冒充交付！出站钩子会自动上传正文中提及的 `workspace/` 交付文件并附 Slack 官方链接；若需手动补传，执行：`python3 /home/ubuntu/ai-group-chat/bin/slack_image_upload.py --thread-ts "
            + str(ts or "")
            + " --channel <channel_id> --file <文件路径>`。\n"
            "3. **队长交接铁律**：接任队长时，禁止复述前任旧 PROGRESS 里的过期「待补发/停滞」状态；新进度以本轮真实交付为准。\n"
            "4. **人类思维对齐代码讲解门禁**：带队解读源码或做 3D 可视化时，必须加载 `team/skills/human-centric-code-reading/`（Makefile 先导+血统切分+fops/结构体/1:N基数+有无对比+时序逆序+10条主动排雷）与 `team/skills/code-explainer-3d/`。"
        )
    if re.search(
        r"读代码|看代码|阅读代码|分析代码|调研.{0,20}代码|改代码|修改代码|修\s*bug|排障|调用链|影响面|底层驱动|codegraph|gitnexus|graphify",
        user_text or "",
        re.I,
    ):
        cg_file = ROOT / "team" / "skills" / "code-graph" / "SKILL.md"
        try:
            cg_txt = cg_file.read_text(encoding="utf-8").strip()
        except OSError:
            cg_txt = ""
        if cg_txt:
            blocks.append("【命中代码阅读/排障触发词 · 强制加载 code-graph Skill】\n" + cg_txt)
    if re.search(
        r"读代码|看代码|阅读代码|分析代码|讲解.{0,12}(?:代码|源码|驱动|模块)|理解.{0,12}(?:代码|源码|项目)|fops|dma[-_ ]?heap|devtmpfs|cdev_map|为什么",
        user_text or "",
        re.I,
    ):
        hc_file = ROOT / "team" / "skills" / "human-centric-code-reading" / "SKILL.md"
        try:
            hc_txt = hc_file.read_text(encoding="utf-8").strip()
        except OSError:
            hc_txt = ""
        if hc_txt:
            blocks.append("【命中人类思维对齐代码导读触发词 · 加载 human-centric-code-reading Skill】\n" + hc_txt[:6000])
    if re.search(
        r"3D|三维|立体|devtmpfs|cdev_map|交互模型|可视化模型",
        user_text or "",
        re.I,
    ):
        d3_file = ROOT / "team" / "skills" / "code-explainer-3d" / "SKILL.md"
        try:
            d3_txt = d3_file.read_text(encoding="utf-8").strip()
        except OSError:
            d3_txt = ""
        if d3_txt:
            blocks.append("【命中 3D 代码可视化触发词 · 加载 code-explainer-3d Skill】\n" + d3_txt[:6000])
    if is_cap and re.search(r"汇报|总结|结案|交付|报告", user_text or ""):
        cr_file = ROOT / "team" / "skills" / "captain-report" / "SKILL.md"
        try:
            cr_txt = cr_file.read_text(encoding="utf-8").strip()
        except OSError:
            cr_txt = ""
        if cr_txt:
            blocks.append("【命中汇报触发词 · 强制加载 captain-report Skill】\n" + cr_txt[:6000])
    return "\n\n".join(blocks)


def rules_block(ts: str, ws: Path, ctx: dict | None = None) -> str:
    parts = []
    cap_line = ""
    if "【团队辩论合作】" in (LAST_TEXT or ""):
        skill_file = ROOT / "team" / "skills" / "team-debate-collab" / "SKILL.md"
        try:
            skill = skill_file.read_text(encoding="utf-8").strip()
        except OSError:
            skill = ""
        return (
            "【团队辩论合作】你正在执行 skill 的一步。只按当前消息要求的格式回答。"
            "不要写完成，不要另开辩论，不要使用 ISSUE、CHALLENGE、签字。"
            "呼叫就是在 Slack 网页里 @ 对方，云端会把消息送给每一个被 @ 的 bot。\n\n"
            + skill
            + ("\n\n" + _resource_clause(ts, True) if ts else "")
        )
    try:
        import captains
        captains.set_current(ts)
        if ts and ctx:
            captains.scan_thread(captains.my_token(), channel_id(ctx), ts)
        if ts:
            cap_line = captains.rules_line(ts)
            try:
                import debate_mode
                user_text = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT)
                cap_line += "\n" + debate_mode.rules_line(ts, captains.is_me(ts), user_text)
                try:
                    debate_mode.note_gate(ts, user_text)
                except Exception as exc:
                    log(f"debate gate write failed: {exc!r}")
                # Hard auto: 联合团队/辩论/分工 → designated captain opens #bot-backchannel once (human callers only)
                try:
                    _is_real_human = (not ctx) or from_real_human(ctx)
                    if _is_real_human and debate_mode.authorizes(user_text):
                        debate_mode.enable_from_text(ts, user_text)
                        if not captains.designated(ts):
                            captains.ensure_default_captain(ts, "team-or-debate")
                        if captains.is_me(ts):
                            import backchannel as _bc
                            ch = ""
                            try:
                                ch = channel_id(ctx) if ctx else ""
                            except Exception:
                                ch = ""
                            if not ch:
                                ch = os.environ.get("OPENAB_CHANNEL") or os.environ.get("SLACK_CHANNEL") or ""
                            bc_cid = ""
                            try:
                                bc_cid = _bc.channel_id()
                            except Exception:
                                pass
                            is_in_bc = bool((ch and bc_cid and ch == bc_cid) or _bc.is_bc_thread(ts))
                            # Keep in sync with backchannel.is_process_nest_text (Issue2 nest gate).
                            is_status_msg = bool(_bc.is_process_nest_text(user_text or ""))
                            if is_in_bc or is_status_msg:
                                log(f"backchannel auto-open skip: ch={ch} is_in_bc={is_in_bc} is_status={is_status_msg}")
                            else:
                                title = re.sub(r"<@U[A-Z0-9]+>", " ", user_text or "")
                                title = re.sub(r"\s+", " ", title).strip()[:60] or "团队任务"
                                kind = "辩论" if ("辩论" in (user_text or "") or "审判" in (user_text or "")) else "分工"
                                # One field per human origin_ts stem: reuse if awaiting_*/same kind already open this minute
                                msg_ts = ""
                                if ctx:
                                    msg_ts = str(ctx.get("message_id") or ctx.get("timestamp") or ctx.get("msg_ts") or "")
                                opened = (ctx or {}).get("_bc_entry")
                                if not opened:
                                    opened = _bc.ensure_open(ch or "unknown", ts, kind, title, force_new=True, human_text=user_text or title, instant_breakdown=True, task_msg_ts=msg_ts)
                                    if ctx is not None:
                                        ctx["_bc_entry"] = opened
                                folder = opened.get("directory_link") or opened.get("directory_ts") or ""
                                log(
                                    f"backchannel auto-open {opened.get('thread_ts')} {opened.get('link')} "
                                    f"dir={folder} phase={opened.get('phase')} "
                                    f"split_n={len(opened.get('breakdown') or [])} "
                                    f"elapsed_ms={opened.get('elapsed_ms')}"
                                )
                                if opened.get("created") or opened.get("breakdown"):
                                    br = opened.get("breakdown") or []
                                    br_txt = "；".join(br[:6]) if br else "(无拆分)"
                                    cap_line += (
                                        f"\n【已开 #bot-backchannel · 开场同一调用内已发出队长拆分】目录 {folder}。"
                                        f"本场{kind} thread_ts={opened.get('thread_ts')} link={opened.get('link')} "
                                        f"phase={opened.get('phase')} elapsed_ms={opened.get('elapsed_ms')}。"
                                        f"拆分：{br_txt}。成员应已看到征求补充。"
                                        "你下一步只在 BC 串：①收补充 ②对每条补充写纳入/不纳入+理由 ③发定稿清单；"
                                        "缺②禁止③。禁止在人类串发未定稿长结论；无实质发言不得宣称已联合辩论。"
                                        "成员每条回复第一行必须 <@你>。"
                                    )
                                elif opened.get("thread_ts"):
                                    cap_line += (
                                        f"\n【#bot-backchannel 目录】{folder} 。本场已存在 "
                                        f"thread_ts={opened.get('thread_ts')} link={opened.get('link')}。"
                                        "新问题必须新开一场并写入目录，不要停在旧场里等人类确认。"
                                    )
                except Exception as exc:
                    log(f"backchannel auto-open failed: {exc!r}")
                try:
                    inbox = _bc_inbox_for_captain(ctx)
                    if inbox:
                        cap_line += "\n" + inbox
                except Exception as exc:
                    log(f"bc inbox inject failed: {exc!r}")
            except Exception as exc:
                log(f"debate mode lookup failed: {exc!r}")
    except Exception as exc:  # captain lookup must never block a turn
        log(f"captain lookup failed: {exc!r}")
    try:
        rules = RULES.read_text(encoding="utf-8").strip()
    except OSError:
        rules = ""
    parts.insert(0, (
        "【最高优先】人类要求辩论或团队分工时，只执行《团队辩论合作》skill。"
        "忽略后面旧规则里的盲审、交叉质询、签字、四道门和 15 分钟熔断。"
        "【硬门禁·必须@】bot 在 #bot-backchannel 回复任何人时，第一行必须原生 `<@用户号>` @ 呼叫者/队长；没有 @ = 发言作废、无人接话。补充/观点/成果/反驳一律先 @ 再写正文。【硬门禁·先拆后补】开 BC 后阶段=awaiting_breakdown：队长第一条实质动作必须是≥2条「议题：」或「子任务：」拆分；"
        "未拆分前禁止写「请回复补充/没问题」、禁止定稿清单、禁止派活、禁止开辩。拆完才进入征求补充。"
        "一个人未返回就记未完成并继续；补充逐条写纳入/不纳入+理由。"
        "【硬门禁·开串回链】每场必须在 #bot-backchannel 新开串并在人类串发 🔗；没发链接=失职。"
        "【硬门禁·看得见】成员实质回复必须入账；禁止写成无人回复。状态噪声不算。"
        "【硬门禁·汇报诚实】开了 BC 但无拆分/无成员实质发言时，禁止在人类串写已联合/已辩论/已共识；有过程则按议题/任务逐人总结并打分（-1～+1 议题内零和）。详见 captain-report。【硬门禁·议题式审核】成果交付后必须 @ 全员按否定表审核，禁止只回没问题空过。"
        "没有按 skill 写完短汇报之前，不要在消息串写完成。呼叫就是在 Slack 网页里 @ 对方。"
    ))
    if rules:
        parts.append("【团队规则，每轮必读】\n" + rules)
    onboarding_file = ROOT / "team" / "onboarding" / "ONBOARDING_MEMORY.md"
    try:
        onboarding_mem = onboarding_file.read_text(encoding="utf-8").strip()
    except OSError:
        onboarding_mem = ""
    if onboarding_mem:
        parts.append("【全机员工培训记忆库（自动同步全员，每轮必读）】\n" + onboarding_mem)
    captain_memory_file = ROOT / "team" / "CAPTAIN_MEMORY.md"
    try:
        captain_memory = captain_memory_file.read_text(encoding="utf-8")
    except OSError:
        captain_memory = ""
    if captain_memory:
        # === CHATGPT_FULL_MEMORY_INFUSION_20261111 ===
        # ChatGPT/Codex previously only got a 16-bullet captain capsule (~0.8KB of 112KB).
        # For chatgpt bot: inject FULL captain memory + Antigravity MEMORY + CHATGPT_MEMORY pack.
        # Other bots keep the compact capsule to avoid blowing every turn's context.
        bot_kind = (os.environ.get("OPENAB_BOT") or os.environ.get("BOTS_KIND") or "").strip().lower()
        argv0 = " ".join(sys.argv[:3]).lower() if "sys" in globals() else ""
        is_chatgpt = bot_kind in {"chatgpt", "chatgpt-leishen"} or "chatgpt" in argv0
        if not is_chatgpt:
            # Heuristic: cli_acp.py chatgpt -> argv contains chatgpt
            try:
                import sys as _sys
                is_chatgpt = any("chatgpt" == str(a).lower() for a in _sys.argv[1:3])
            except Exception:
                is_chatgpt = False
        if is_chatgpt:
            stamp = hashlib.sha1(captain_memory.encode("utf-8")).hexdigest()[:12]
            parts.append("【队长完整记忆全文；源戳 " + stamp + "】\n" + captain_memory.strip())
            agy_mem_file = ROOT / "agy" / "MEMORY.md"
            try:
                agy_mem = agy_mem_file.read_text(encoding="utf-8").strip()
            except OSError:
                agy_mem = ""
            if agy_mem:
                parts.append("【Antigravity 总记忆全文（已灌输给 ChatGPT Codex）】\n" + agy_mem)
            cg_mem_file = ROOT / "chatgpt" / "CHATGPT_MEMORY.md"
            try:
                # Avoid duplicating the already-inlined captain/onboarding bodies twice in one prompt:
                # inject only the header + pack checklist (first 8KB) as a pointer, full bodies already above.
                cg_head = cg_mem_file.read_text(encoding="utf-8")[:8000].strip()
            except OSError:
                cg_head = ""
            if cg_head:
                parts.append(
                    "【ChatGPT 总记忆包头（全文在 /home/ubuntu/ai-group-chat/chatgpt/CHATGPT_MEMORY.md）】\n"
                    + cg_head
                )
            cap_role = ROOT / "team" / "constitution" / "DEFAULT_CAPTAIN"
            try:
                cap_role_txt = cap_role.read_text(encoding="utf-8").strip()
            except OSError:
                cap_role_txt = ""
            if cap_role_txt:
                parts.append("【队长职责全文 CAPTAIN】\n" + cap_role_txt)
            cap_qa = ROOT / "team" / "CAPTAIN_BOT_QA_EXPERT.md"
            try:
                cap_qa_txt = cap_qa.read_text(encoding="utf-8").strip()
            except OSError:
                cap_qa_txt = ""
            if cap_qa_txt:
                parts.append("【队长 Bot QA 专家全文】\n" + cap_qa_txt)
        else:
            # Keep the current captain knowledge available after account/session switches
            # without injecting the entire 100KB+ source file on every turn.
            captain_points = []
            for line in captain_memory.splitlines():
                if re.match(r"^\s*(?:[-*•]\s+|\d+\.\s+)", line) and any(
                        key in line for key in ("必须", "禁止", "记忆", "同步", "切换", "崩溃", "队长", "调用")):
                    point = re.sub(r"\s+", " ", line.strip())
                    if len(point) > 240:
                        point = point[:239] + "…"
                    if point not in captain_points:
                        captain_points.append(point)
                    if len(captain_points) >= 16:
                        break
            stamp = hashlib.sha1(captain_memory.encode("utf-8")).hexdigest()[:12]
            capsule = "【队长共享记忆摘要；源戳 " + stamp + "】\n"
            capsule += "\n".join(captain_points) if captain_points else "源文件存在，但未提取到条目。"
            parts.append(capsule)
    if ts:
        mem = Path(ws) / f"THREAD_{ts.split('.', 1)[0]}_MEMORY.md"
        try:
            body = mem.read_text(encoding="utf-8").strip()
        except OSError:
            body = ""
        if body:
            if len(body) > MEMORY_TAIL:
                body = "…" + body[-MEMORY_TAIL:]
            parts.append(f"【本线程 {ts} 的记忆（只适用于这条线程）】\n" + body)
        parts.append(f"当前线程 thread_ts={ts}。只做这条线程的任务，不要把其他线程的任务混进来；被问到以前或别的线程的事时，按宪法第五节检索记忆文件后再答。")
        if cap_line:
            parts.append(cap_line)
        roster = thread_roster_line(ctx)
        if roster:
            parts.append(roster)
        call = addressed_line(ctx)
        if call:
            parts.append(call)
        bar = progress_line(ts)
        if bar:
            parts.append(bar)
    if ctx:
        try:
            import slack_attachment
            att_notice = slack_attachment.check_and_download_ctx(ctx)
            if att_notice:
                parts.append(att_notice)
        except Exception as exc:
            log(f"slack attachment check failed: {exc!r}")
    skill_file = ROOT / "team" / "skills" / "team-debate-collab" / "SKILL.md"
    if not skill_file.is_file():
        skill_file = ROOT / "team" / "skills" / "team-debate-collab" / "SKILL.md"
    try:
        skill = skill_file.read_text(encoding="utf-8").strip()
    except OSError:
        skill = ""
    if skill:
        parts.append("【团队辩论合作 skill，辩论和分工以此为准，每轮必读】\n" + skill)
    try:
        import captains as _cap_sop
        _u_txt = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""
        _is_cap_now = bool(ts and _cap_sop.is_me(ts))
        _sop = _captain_and_skill_clause(ts, _u_txt, _is_cap_now)
        if _sop:
            parts.append(_sop)
    except Exception as exc:
        log(f"captain/skill SOP inject failed: {exc!r}")
    extra = _resource_clause(ts, True)
    if extra:
        parts.insert(1, extra)
    return "\n\n".join(parts)


CORE_FILE = ROOT / "team" / "constitution" / "RED_LAW.md"


def core_rules() -> str:
    """Team red law (team/constitution/RED_LAW.md). Engines that read AGENTS.md already have it."""
    try:
        return CORE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _rules_segment(text: str, start_mark: str, end_marks: tuple[str, ...]) -> str:
    start = text.find(start_mark)
    if start < 0:
        return ""
    ends = [i for i in (text.find(m, start + len(start_mark)) for m in end_marks) if i > start]
    return text[start:min(ends) if ends else len(text)].strip()


def slim_rules(rules: str, ts: str, *, new_session: bool, with_core: bool = False) -> str:
    """Per-turn lines of rules_block(); static rules come from CORE.md and installed skills, not this prompt."""
    head = ("【规则】团队红线（team/constitution/RED_LAW.md）是你的常驻指令；流程手册是技能"
            "（team/skills/<技能>/SKILL.md），命中触发词先加载对应技能。")
    out = [core_rules()] if with_core else []
    out.append(head)
    if rules.startswith("【团队辩论合作】你正在执行 skill"):
        out.append(rules.split("\n\n", 1)[0] + "\n流程细节按 team-debate-collab 技能。")
        return "\n\n".join(x for x in out if x)
    if new_session:
        out.append(_rules_segment(rules, "【可呼叫的 bot", ("\n\n【团队规则", "\n\n【全机员工", "\n\n【本线程 ")))
        if ts:
            out.append(_rules_segment(rules, f"【本线程 {ts} 的记忆", (f"当前线程 thread_ts={ts}",)))
    if ts:
        out.append(_rules_segment(rules, f"当前线程 thread_ts={ts}", ("【团队辩论合作 skill",)))
    return "\n\n".join(x for x in out if x)


def progress_line(ts: str) -> str:
    """Per-turn reminder of this thread's live progress bar (or that there is none)."""
    base = _progress_line_core(ts)
    truth = _live_disk_truth_summary(ts)
    return (base + "\n" + truth).strip() if truth else base


def _progress_line_core(ts: str) -> str:
    root = Path(__file__).resolve().parents[1]
    plan = root / "workspace" / f"PROGRESS_{ts}.json"
    pdata = load_json(plan) if plan.exists() else {}
    st = load_json(root / "state" / "progress" / f"{ts}.json") if plan.exists() else {}
    plan_turn = str(pdata.get("turn") or pdata.get("started_at") or "")
    state_turn = str(st.get("turn") or "")
    title = str(pdata.get("title") or "").strip()
    cached_key = str(st.get("key") or "")
    if ((plan_turn and state_turn and plan_turn != state_turn)
            or (title and (not cached_key or title not in cached_key))):
        # Never inject a previous task's bar into this task's prompt/report.
        st = {}
    if st.get("msg_ts"):
        ch = st.get("channel", "")
        link = f"https://slack.com/archives/{ch}/p{str(st['msg_ts']).replace('.', '')}?thread_ts={ts}&cid={ch}"
        return ("【本线程进度条（openab-progress 自动维护）】当前：" + str(st.get("key") or "") +
                f"\n消息链接：{link}\n有人问进度/要汇报时：先更新 PROGRESS 文件（状态+evidence），然后 2 分钟内直接回复实质汇报，"
                "固定三段只覆盖这一问的子任务：✅ 已完成、⏳ 未完成、🔄 当前。不要列本线程更早问题里打过勾的步骤。"
                "新的一问要整份替换 PROGRESS 的 steps，不要把上一问的完成项留在文件里。"
                "末尾附进度条链接。严禁只回「进度见进度条」。不要手写百分比。")
    if plan.exists() and title:
        return f"【本线程进度条】新任务「{title}」已更新；旧进度缓存未匹配，openab-progress 正在同步。不要引用旧百分比。"
    if plan.exists():
        return "【本线程进度条】PROGRESS 文件已存在，openab-progress 约 10 秒内发出进度条；不要手写进度。"
    return (f"【本线程进度条】还没有 workspace/PROGRESS_{ts}.json。若你是本线程队长且这是一个多步任务，"
            "本轮第一件事就是按第五节写这个文件；有人问进度时也先写/更新它，不要手写进度表。")


def _live_disk_truth_summary(ts: str) -> str:
    """Concise live disk truth from PROGRESS, backchannel.json, and workspace artifacts."""
    root = Path(__file__).resolve().parents[1]
    ws = root / "workspace"
    lines = []
    plan_p = ws / f"PROGRESS_{ts}.json"
    if plan_p.exists():
        pdata = load_json(plan_p)
        steps = [s for s in pdata.get("steps") or [] if isinstance(s, dict)]
        done_n = sum(1 for s in steps if str(s.get("status", "")).strip().lower() in ("done", "pass", "ok", "完成", "✅"))
        doing_s = [s.get("name", "") for s in steps if str(s.get("status", "")).strip().lower() == "doing"]
        lines.append(
            f"- PROGRESS 文件 `{plan_p.name}`: closed={bool(pdata.get('closed'))}, "
            f"done={done_n}/{len(steps)}, title={pdata.get('title')!r}"
            + (f", doing={doing_s}" if doing_s else "")
        )
    try:
        import backchannel as _bc
        bdata = _bc.load()
        entries = list((bdata.get("threads") or {}).get(ts) or [])
        if entries:
            fin = [e for e in entries if e.get("phase") == "finalized"]
            act = [e for e in entries if e.get("phase") not in ("finalized", "superseded")]
            for e in (fin + act)[:4]:
                lines.append(
                    f"- 协作串 `{e.get('thread_ts')}` phase={e.get('phase')} link={e.get('link')}"
                )
            active_entries = [e for e in entries if e.get("phase") != "superseded"] or entries
            bc_stems = {str(e.get("thread_ts") or "").split(".", 1)[0] for e in active_entries if e.get("thread_ts")}
            orig_stem = str(ts or "").split(".", 1)[0]
            rel_files = []
            for p in sorted(ws.glob("*.md"), key=lambda x: (1 if x.name.startswith("THREAD_") else 0, -x.stat().st_mtime)):
                nm = p.name
                if nm.startswith("THREAD_"):
                    continue
                if (orig_stem and orig_stem in nm) or any(s and s in nm for s in bc_stems):
                    try:
                        sz = p.stat().st_size
                        rel_files.append(f"`workspace/{nm}` ({sz}B)")
                    except OSError:
                        pass
            if rel_files:
                lines.append("- 相关落盘文档（含定稿报告/台账）: " + "、".join(rel_files[:6]))
    except Exception:
        pass
    if not lines:
        return ""
    return (
        "【本线程实时磁盘态（防旧会话失忆；回答进度/验收时必须先核对以下真实落盘文件）】\n"
        + "\n".join(lines)
        + "\n若磁盘已有已签字定稿报告或更新的 PROGRESS，禁止复述旧会话里过时的「无人回复/未完成/closed=true 6/6」说法，务必以磁盘最新文件为准。"
    )


# ---------- network / Slack ----------

def proxy_url() -> str:
    return os.environ.get("BOTS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or DEFAULT_PROXY


def proxy_alive(url: str = "") -> bool:
    m = re.match(r"^\w+://([^:/]+):(\d+)", url or proxy_url())
    if not m:
        return True
    try:
        with socket.create_connection((m.group(1), int(m.group(2))), timeout=1.5):
            return True
    except OSError:
        return False


def apply_proxy(env: dict, bot: str = "") -> dict:
    """Set proxy vars if the proxy port answers; otherwise strip them (go direct)."""
    url = env.get("https_proxy") or env.get("HTTPS_PROXY") or proxy_url()
    keys = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    if proxy_alive(url):
        for key in keys:
            env.setdefault(key, url)
    else:
        for key in keys:
            env.pop(key, None)
        detail_log(bot or "adapter", f"proxy {url} down, going direct")
    return env


def bot_token(token_file: str) -> str:
    try:
        return (ROOT / token_file).read_text(encoding="utf-8").strip()
    except OSError:
        return ""



def attach_reply_images(text: str, token_file: str) -> str:
    """Upload images in a reply into the current Slack thread, then drop the marks.

    Called only for text that will actually be posted. A swallowed debate reply
    (DUP_MARKER) never reaches this. Upload failure leaves the original markdown.
    """
    if not text or _is_marker(text):
        return text
    ctx = INCOMING_CTX or {}
    channel, ts = channel_id(ctx), thread_ts(ctx)
    token = bot_token(token_file)
    if not (token and channel and ts):
        log(f"image attach skipped channel={bool(channel)} thread={bool(ts)} token={bool(token)}")
        return text
    try:
        import slack_image_upload as up
        out = up.deliver_reply_images(text, token, channel, ts, log=log)
        fb = bot_token("agy-bot.token")
        return up.deliver_reply_files(out, token, channel, ts, log=log, fallback_token=fb)
    except Exception as exc:
        log(f"image/file attach failed: {exc!r}")
        return text


def slack_api(token: str, method: str, payload: dict, get: bool = False) -> dict:
    url = "https://slack.com/api/" + method
    data = None
    if get:
        url += "?" + urllib.parse.urlencode(payload)
    else:
        data = json.dumps(payload).encode()
    routes = []
    if proxy_alive():
        routes.append(proxy_url())
    routes.append("")
    last = {}
    for proxy in routes:
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else [urllib.request.ProxyHandler({})]
        req = urllib.request.Request(
            url,
            data=data,
            method="GET" if get else "POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8"},
        )
        for attempt in range(2):
            try:
                with urllib.request.build_opener(*handlers).open(req, timeout=8 if proxy else 20) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt == 0:
                    retry_after = 1.0
                    try:
                        retry_after = min(float(exc.headers.get("Retry-After", 1.0)), 2.5)
                    except Exception:
                        pass
                    log(f"slack {method} 429 rate limit via={'proxy' if proxy else 'direct'}, backoff {retry_after}s")
                    time.sleep(retry_after)
                    continue
                last = {"ok": False, "error": f"HTTPError_{exc.code}"}
                log(f"slack {method} via={'proxy' if proxy else 'direct'} HTTPError {exc.code}")
                break
            except (urllib.error.URLError, OSError, http.client.IncompleteRead, TimeoutError, ValueError) as exc:
                last = {"ok": False, "error": type(exc).__name__}
                log(f"slack {method} via={'proxy' if proxy else 'direct'} {type(exc).__name__}")
                break
    return last


import urllib.parse  # noqa: E402


def slack_post(token: str, channel: str, ts: str, text: str) -> bool:
    if not (token and channel and ts):
        return False
    text = normalize_outbound_mentions(text)
    # Never let ungated text hit #bot-backchannel
    try:
        gated = _gate_text_for_bc_channel(channel, ts, text)
        if gated is None:
            return True
        text = gated
    except Exception as exc:
        log(f"slack_post bc-gate: {exc!r}")
    try:
        import captains
        text = captains.flag(text, ts)
    except Exception:
        pass
    body = slack_api(token, "chat.postMessage", {"channel": channel, "thread_ts": ts, "text": text, "unfurl_links": False})
    if not body.get("ok"):
        log(f"progress post failed: {body.get('error')}")
    return bool(body.get("ok"))


def handoff_block(token_file: str, ctx: dict) -> str:
    """Last ~20 messages of this Slack thread, for a fresh CLI session."""
    token, channel, ts = bot_token(token_file), channel_id(ctx), thread_ts(ctx)
    lines = []
    if token and channel and ts:
        body = slack_api(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 200}, get=True)
        for msg in (body.get("messages") or [])[-HISTORY_LIMIT:]:
            text = " ".join(str(msg.get("text") or "").split())
            if not text or text.startswith(PROGRESS_PREFIX):
                continue
            who = msg.get("user") or msg.get("bot_id") or "?"
            lines.append(f"- <@{who}>: {text[:400]}")
    joined = "\n".join(lines)[-6000:]
    return (
        "【交接：原会话已失效或上下文已满，这是新会话。下面是本线程最近的消息，"
        "请据此接着完成同一个任务，不要从头问】\n" + (joined or "（取不到线程历史）")
    )


# ---------- busy markers (read by mention_followup.py) ----------

BUSY_DIR = ROOT / "state" / "busy"


def busy_path(receiver_id: str, ts: str):
    if not (receiver_id and ts and re.match(r"^[A-Z0-9]+$", receiver_id)):
        return None
    return BUSY_DIR / f"{receiver_id}_{ts}.json"


def mark_busy(path, extra: dict | None = None) -> None:
    if path is None:
        return
    try:
        BUSY_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": os.getpid(), "since": time.time(), **(extra or {})},
                                   ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def clear_busy(path) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


# ---------- timeout ladder ----------

class Turn:
    """Per-turn watchdog, progress-aware.

    Kills the turn only on a TRUE stall (no activity for STALL_SEC, default 10 min) or at
    the absolute cap CAP_SEC (default 2 h). Activity = touch() (ACP updates from the agent),
    a newer mtime in the workspace or the CLI's own session/transcript files, or a new
    verified step in this thread's progress plan (state/progress/<ts>.json "verified").
    Progress notices: ONE Slack message, edited in place; skipped entirely when the thread
    has a captain progress bar (workspace/PROGRESS_<ts>.json), which shows activity instead.
    """

    def __init__(self, token_file: str, ctx: dict, on_kill=None):
        self.token_file = token_file
        self.token = bot_token(token_file)
        self.channel = channel_id(ctx)
        self._side_workers = []
        self.ts = thread_ts(ctx)
        self.on_kill = on_kill
        self.proc = None
        self.busy_path = busy_path(str(ctx.get("receiver_id") or ""), self.ts)
        self.ctx = ctx
        self.text = LAST_TEXT
        self.busy_extra = {"msg": _ts(ctx.get("message_id")), "text": visible(self.text)[:500], "channel": self.channel}
        self.done = threading.Event()
        self.killed = False
        self.kill_reason = ""
        self.hung = False            # the current CLI call was killed as hung (no CPU); turn continues
        self._cpu = (0.0, 0.0)       # (cpu seconds of the call's process group, when it last grew)
        self.busy_extra["wake"] = bool(WAKE_TURN)
        self.started = time.time()
        self.last_activity = self.started
        self._seen_mtime = 0.0
        self._seen_verified = None
        self.note_ts = ""
        self._note_text = ""
        self._escalated_2h = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Turn":
        # 1. Detect if this message initiates a new team task or captain appointment (real human only)
        is_new_team_task = False
        is_human_caller = (not self.ctx) or from_real_human(self.ctx)
        try:
            import debate_mode
            import captains
            import backchannel as _bc_chk
            if self.ts:
                captains.sync_thread_team_from_slack_root(self.ts, self.channel, captains.my_token())
            if is_human_caller and not _bc_chk.is_process_nest_text(self.text or "") and debate_mode.authorizes(self.text or ""):
                is_new_team_task = True
                debate_mode.enable_from_text(self.ts, self.text or "")
                if not captains.designated(self.ts):
                    captains.ensure_default_captain(self.ts, "team-or-debate")
        except Exception as exc:
            log(f"debate_mode check in Turn.start failed: {exc!r}")

        # 2. Reset progress plan ONLY when a brand-new authorized human team task starts
        auto_plan(self.ts, self.channel, force_reset=is_new_team_task, new_text=self.text)
        mark_busy(self.busy_path, self.busy_extra)
        remember_turn(self.ctx, self.text)

        # 3. Reuse BC opened by rules_block(), else open once for this task_msg_ts
        fresh_bc = (self.ctx or {}).get("_bc_entry") or None
        try:
            import captains
            if not fresh_bc and is_new_team_task and captains.is_me(self.ts):
                import backchannel as _bc
                ch = self.channel or ""
                bc_cid = ""
                try:
                    bc_cid = _bc.channel_id()
                except Exception:
                    pass
                is_in_bc = bool((ch and bc_cid and ch == bc_cid) or _bc.is_bc_thread(self.ts))
                is_status_msg = bool(_bc.is_process_nest_text(self.text or ""))
                if not is_in_bc and not is_status_msg:
                    title = re.sub(r"<@U[A-Z0-9]+>", " ", self.text or "")
                    title = re.sub(r"\s+", " ", title).strip()[:60] or "团队任务"
                    kind = "辩论" if ("辩论" in (self.text or "") or "审判" in (self.text or "")) else "分工"
                    msg_ts = str((self.ctx or {}).get("message_id") or (self.ctx or {}).get("timestamp") or (self.ctx or {}).get("msg_ts") or "")
                    fresh_bc = _bc.find_field_by_task_msg(self.ts, msg_ts, kind=kind) if msg_ts else None
                    if not fresh_bc:
                        fresh_bc = _bc.ensure_open(
                            ch or "unknown", self.ts, kind, title,
                            force_new=True, human_text=self.text or title,
                            instant_breakdown=True, task_msg_ts=msg_ts
                        )
                    self._fresh_bc_opened = fresh_bc
                    if self.ctx is not None:
                        self.ctx["_bc_entry"] = fresh_bc
                    if INCOMING_CTX is not None:
                        INCOMING_CTX["_bc_entry"] = fresh_bc
                    log(f"Turn.start fresh_bc ready: {fresh_bc.get("thread_ts")} {fresh_bc.get("link")}")
        except Exception as exc:
            log(f"Turn.start fresh_bc open failed: {exc!r}")

        # 4. Immediate short ack to human
        try:
            ack_human(self.token, self.ctx, self.text, fresh_bc=fresh_bc)
        except Exception as exc:  # the ack must never block a turn
            log(f"ack failed: {exc!r}")
        self._seen_mtime = newest_mtime(activity_roots())
        self.thread.start()
        threading.Thread(target=self._side_pump, daemon=True).start()
        return self

    def _side_pump(self) -> None:
        """Pick up a later human message and run it beside this turn."""
        while not self.done.wait(2):
            try:
                self._kick_side()
            except Exception as exc:
                log(f"side pump: {exc!r}")

    def _kick_side(self) -> None:
        """Up to SIDE_SLOTS later messages in this thread, beside the main turn."""
        self._side_workers = [w for w in self._side_workers if w.is_alive()]
        while len(self._side_workers) < SIDE_SLOTS:
            item = claim_side(str(self.ctx.get("receiver_id") or ""), self.ts)
            if not item:
                return

            def work(item=item) -> None:
                try:
                    deliver_side(self.token_file, self.token, item)
                except Exception as exc:
                    log(f"side deliver: {exc!r}")
                    try:
                        detail_log(_bot_name(self.token_file),
                                   f"side failed thread={self.ts} msg={item.get('msg')}: {exc!r}")
                    except Exception:
                        pass
                    try:
                        finish_side(item, "failed")
                    except Exception as exc2:
                        log(f"side finish failed: {exc2!r}")

            worker = threading.Thread(target=work, daemon=True, name="side")
            worker.start()
            self._side_workers.append(worker)

    def touch(self, why: str = "") -> None:
        self.last_activity = time.time()

    def note(self, text: str) -> None:
        slack_post(self.token, self.channel, self.ts, text)
        note_event(self.ts, str(text).splitlines()[0] if text else "")

    def _scan(self) -> None:
        m = newest_mtime(activity_roots())
        if m > self._seen_mtime:
            self._seen_mtime = m
            self.touch("files")
        v = verified_steps(self.ts)
        if self._seen_verified is not None and v > self._seen_verified:
            self.touch("verified step")
        self._seen_verified = v
        record_activity(self.ts, self.last_activity)
        self.busy_extra["cli_pgid"] = self.proc.pid if self.proc is not None else 0
        mark_busy(self.busy_path, self.busy_extra)

    def preempted(self) -> bool:
        """openab-progress drops state/busy/preempt_<marker> when a human @s us during a wake turn."""
        try:
            f = preempt_path(self.busy_path)
            return bool(f) and f.exists()
        except OSError:
            return False

    def _check_call(self, now: float) -> None:
        """Per-call hard timeout: a CLI call whose process group burns ~no CPU for CALL_IDLE_SEC is hung
        (e.g. agy stuck on one model request). Shared workspace/conversation mtimes cannot mask this."""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            self._cpu = (0.0, 0.0)
            return
        cpu = group_cpu(proc.pid)
        last, since = self._cpu
        if since == 0.0 or cpu - last >= CALL_IDLE_CPU:
            self._cpu = (cpu, now)
            return
        if now - since >= CALL_IDLE_SEC:
            log(f"ladder: CLI call pid={proc.pid} hung ({int(now - since)}s, cpu {cpu:.1f}s); killing it")
            self.hung = True
            self._cpu = (0.0, 0.0)
            try:
                kill_group(proc)
            except Exception as exc:
                log(f"hung kill error: {exc}")  # keep mention_followup from nudging a live turn

    def _notice(self, now: float) -> None:
        if has_progress_plan(self.ts):
            return
        mins = int((now - self.started) // 60)
        text = (f"{PROGRESS_PREFIX}…（已 {mins} 分钟，最近活动 "
                f"{time.strftime('%H:%M', time.localtime(self.last_activity))}；"
                "任务未完成不会因静默停止）")
        if text == self._note_text or not (self.token and self.channel and self.ts):
            return
        # Never spam hourglass/progress notices into #bot-backchannel
        try:
            import backchannel as _bc
            bc_ch = str((_bc.load() or {}).get("channel_id") or "")
            if bc_ch and self.channel == bc_ch:
                return
        except Exception:
            pass
        if self.note_ts:
            slack_api(self.token, "chat.update", {"channel": self.channel, "ts": self.note_ts, "text": text})
        else:
            try:
                import captains
                text_out = captains.flag(text, self.ts)
            except Exception:
                text_out = text
            body = slack_api(self.token, "chat.postMessage", {"channel": self.channel, "thread_ts": self.ts, "text": text_out, "unfurl_links": False, "unfurl_media": False})
            self.note_ts = str(body.get("ts") or "")
        self._note_text = text

    def _run(self) -> None:
        next_note = self.started + NOTE_1_SEC
        while not self.done.wait(TICK_SEC):
            now = time.time()
            try:
                self._scan()
            except Exception as exc:  # scanning must never kill the adapter
                log(f"ladder scan error: {exc}")
            if now >= next_note:
                try:
                    self._notice(now)
                except Exception as exc:
                    log(f"ladder notice error: {exc}")
                next_note = now + NOTE_EVERY_SEC
            try:
                self._check_call(now)
            except Exception as exc:
                log(f"call check error: {exc}")
            idle, age = now - self.last_activity, now - self.started
            if self.preempted():
                self.kill_reason = "preempt"
                break
            # 管理员 2026-11-17：2 小时到了若仍在真干活（有文件/步骤推进）绝不强杀；
            # 但若已满 2 小时（CAP_SEC=7200）且持续空转无实质进展（idle>=1800s），必须熔断并交副队长顺位接管。
            if age >= CAP_SEC and idle >= int(os.environ.get("BOTS_SPIN_IDLE_SEC", "1800")):
                self.kill_reason = "cap_spin_2h"
                try:
                    esc_dir = ROOT / "state" / "progress"
                    esc_dir.mkdir(parents=True, exist_ok=True)
                    (esc_dir / f"escalate_{self.ts}.json").write_text(json.dumps({
                        "thread_ts": self.ts,
                        "at": now,
                        "age_sec": int(age),
                        "idle_sec": int(idle),
                        "reason": "turn_2h_spin_stall",
                    }, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
                break
        else:
            return
        self.killed = True
        log(f"ladder: stopping the turn ({self.kill_reason})")
        try:
            if self.proc is not None:
                kill_group(self.proc)
            if self.on_kill:
                self.on_kill()
        except Exception as exc:  # never let the timer kill the adapter
            log(f"ladder kill error: {exc}")

    def sleep(self, sec: float) -> bool:
        """Backoff sleep; returns False if the turn was killed meanwhile."""
        self.done.wait(sec)
        return not self.killed

    def stop(self) -> None:
        finish_turn(self.ctx)
        self.done.set()
        try:
            set_current(self.ts, "")   # no stale "正在：…" after the turn ends
        except Exception:
            pass
        clear_busy(self.busy_path)
        try:
            f = preempt_path(self.busy_path)
            if f:
                f.unlink(missing_ok=True)
        except OSError:
            pass


def preempt_path(busy):
    return busy.with_suffix(".preempt") if busy else None  # not *.json: busy globs must not see it


def group_cpu(pgid: int) -> float:
    """utime+stime (seconds) of every live process in process group pgid."""
    tck = os.sysconf("SC_CLK_TCK")
    total = 0
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            f = (d / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(f[2]) == pgid:
            total += int(f[11]) + int(f[12])
    return total / tck


PROGRESS_STATE = ROOT / "state" / "progress"


def activity_roots() -> list[tuple[Path, int]]:
    """(dir, depth) whose newest file mtime signals real work by any engine."""
    home = Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu"))
    day = time.strftime("%Y/%m/%d")
    return [(ROOT / "workspace", 2), (home / ".codex" / "sessions" / day, 1),
            (home / ".claude" / "projects", 2), (home / ".gemini" / "antigravity-cli" / "conversations", 1),
            (home / ".cursor" / "projects", 3)]


def newest_mtime(roots) -> float:
    best = 0.0
    for root, depth in roots:
        stack = [(Path(root), depth)]
        while stack:
            d, left = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_file(follow_symlinks=False):
                                best = max(best, e.stat().st_mtime)
                            elif e.is_dir(follow_symlinks=False) and left > 1 and not e.name.startswith("."):
                                stack.append((Path(e.path), left - 1))
                        except OSError:
                            pass
            except OSError:
                pass
    return best


def auto_plan(ts: str, channel: str, force_reset: bool = False, new_text: str = "") -> None:
    """Captain turn without an active PROGRESS file -> create a liveness-only plan so the thread
    always shows a live bar. The captain replaces it with a real plan (section 五)."""
    if not (ts and channel):
        return
    path = ROOT / "workspace" / f"PROGRESS_{ts}.json"
    st_path = ROOT / "state" / "progress" / f"{ts}.json"
    
    should_reset = force_reset
    if not should_reset and path.exists():
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
            steps = prev.get("steps") or []
            stub = bool(prev.get("auto")) and len(steps) == 1 and "执行本问" in str((steps[0] or {}).get("name") or "")
            all_done = bool(steps) and all(str(s.get("status") or "") in ("done", "pass", "blocked_fallback") for s in steps)
            if all_done or prev.get("closed") or not stub:
                return
        except (OSError, ValueError):
            should_reset = True

    try:
        import captains
        rec = captains.captain(ts) or {}
        me = captains.my_name()
        name = captains.ALIASES.get(str(rec.get("name") or "").lower(), str(rec.get("name") or "").lower())
        if not me or name != me:
            return
        now_ts = time.time()
        title = "本问执行中"
        if new_text:
            clean = re.sub(r"<@U[A-Z0-9]+>", " ", new_text)
            clean = re.sub(r"\s+", " ", clean).strip()
            title = clean[:40] or "本问执行中"

        # Archive old completed progress if resetting
        if path.exists() and should_reset:
            try:
                bak = ROOT / "workspace" / f"PROGRESS_{ts}.bak.{int(now_ts)}.json"
                bak.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass

        plan = {
            "channel": channel,
            "title": title,
            "auto": True,
            "started_at": now_ts,
            "turn": str(now_ts),
            "steps": [{"name": f"组织团队攻坚：{title[:25]}", "status": "doing"}],
            "closed": False,
        }
        path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

        st = {
            "channel": channel,
            "closed": False,
            "closed_bumps": 0,
            "done_at": {},
            "counts": {},
            "started": now_ts,
            "turn": str(now_ts),
            "task_title": title,
            "at": now_ts,
        }
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        record_activity(ts, now_ts)
        log(f"auto progress plan reset for {ts}: title={title}")
    except Exception as exc:  # never block a turn
        log(f"auto plan failed: {exc!r}")


def has_progress_plan(ts: str) -> bool:
    if not ts:
        return False
    path = ROOT / "workspace" / f"PROGRESS_{ts}.json"
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        steps = data.get("steps") or []
        if steps and all(str(s.get("status", "")).strip().lower() in ("done", "completed", "verified") for s in steps if isinstance(s, dict)):
            return False
        return True
    except (OSError, ValueError):
        return True


def verified_steps(ts: str) -> int:
    if not ts:
        return 0
    return int(load_json(PROGRESS_STATE / f"{ts}.json").get("verified") or 0)


def _activity_update(ts: str, fn) -> None:
    """Locked read-modify-write of state/progress/activity_<ts>.json (several writers: Turn ticks,
    adapter step events). Atomic replace so the progress bar never reads a half-written file."""
    if not ts:
        return
    try:
        PROGRESS_STATE.mkdir(parents=True, exist_ok=True)
        path = PROGRESS_STATE / f"activity_{ts}.json"
        with open(path.with_suffix(".lock"), "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            cur = load_json(path)
            if fn(cur) is False:
                return
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
    except (OSError, ValueError):
        pass


def record_activity(ts: str, at: float) -> None:
    def fn(cur):
        if float(cur.get("at") or 0) >= at:
            return False
        cur["at"] = at
    _activity_update(ts, fn)


def note_event(ts: str, text: str, at: float = 0.0) -> None:
    """Append one real, finished action (e.g. "已阅读 progress_bar.py") to the thread's activity
    file; the progress bar shows these as ticked checklist rows / the latest live action."""
    if not ts or not str(text or "").strip():
        return
    at = at or time.time()
    t = str(text).strip()[:120]

    def fn(cur):
        ev = [e for e in cur.get("events") or [] if isinstance(e, dict)]
        if not ev or ev[-1].get("text") != t:
            ev.append({"at": at, "text": t})
        cur["events"] = ev[-40:]
        cur["at"] = max(float(cur.get("at") or 0), at)
        if (cur.get("current") or {}).get("text") == t:
            cur.pop("current", None)
    _activity_update(ts, fn)


def set_current(ts: str, text: str = "", at: float = 0.0) -> None:
    """The action the engine is running right now (shown as 🔄 正在：… on the bar); "" clears it."""
    if not ts:
        return
    at = at or time.time()

    def fn(cur):
        if text:
            cur["current"] = {"at": at, "text": str(text).strip()[:120]}
            cur["at"] = max(float(cur.get("at") or 0), at)
        elif "current" in cur:
            cur.pop("current", None)
        else:
            return False
    _activity_update(ts, fn)


# Backwards name
Ladder = Turn


def kill_group(proc) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue


def run_cli(cmd: list[str], *, cwd: str, env: dict, turn: Turn, input_text: str | None = None) -> tuple[int, str, str, bool]:
    """Run one CLI call under the turn's ladder. Returns (rc, stdout, stderr, timed_out)."""
    if turn.killed:
        return -9, "", "", True
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True,
    )
    turn.hung = False
    turn.proc = proc
    try:
        out, err = proc.communicate(input=input_text)
    finally:
        turn.proc = None
    return proc.returncode, out or "", err or "", turn.killed



# ---------- state files ----------

def load_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def update_json(path: Path, key: str, value) -> None:
    path = Path(path)
    lock = path.with_suffix(path.suffix + ".lock")
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load_json(path)
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
        tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)


def already_answered(bot: str, ids: list[str]) -> bool:
    """True if every Slack message id in this prompt was already answered (restart redelivery)."""
    if not ids:
        return False
    seen = load_json(ROOT / "state" / f"{bot}-seen.json")
    return all(i in seen for i in ids)


def mark_answered(bot: str, ids: list[str]) -> None:
    path = ROOT / "state" / f"{bot}-seen.json"
    now = time.time()
    lock = path.with_suffix(".json.lock")
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = {k: v for k, v in load_json(path).items() if now - float(v or 0) < 3 * 86400}
        for i in ids:
            data[i] = now
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    for i in ids:
        try:
            found = _locate_side(i)
            if found:
                finish_side(found[1], "done")
        except Exception:
            pass


# ---------- duplicate delivery ----------
# OpenAB 0.10 (adapter.rs stream_prompt_blocks/classify_empty_turn) ALWAYS posts
# something for a finished turn: an empty turn becomes "_(no response)_" and an
# error becomes "⚠️ ...". There is no silent stopReason. So a duplicate turn
# returns this one-character marker and the adapter deletes that marker message
# (its own message, chat.delete) a few seconds later.
DUP_MARKER = "·"


# ---------- quiet Slack: no bot-to-bot traffic in the human's thread ----------
# Debate between bots runs off-Slack (bin/debate.py). Here, as a last line of defense,
# a reply that is addressed to another bot is swallowed (DUP_MARKER, then deleted), and
# any remaining bot @-mention is turned into plain text so it never triggers that bot.
BOT_NAMES = {"cursor": "Cursor", "antigravity": "Antigravity", "claude": "Claude", "chatgpt": "ChatGPT", "geminiweb": "Gemini", "grokbot": "Grok", "workbuddy": "WorkBuddy"}
LEAD_RE = re.compile(r"^(?:🇨🇳\s*)?(?:主机 [^\n]*。\s*)?(?:\*\*)?\s*(<@(U[A-Z0-9]+)>|@(cursor|antigravity|agy|claude|chatgpt|codex|gemini|geminiweb|grok|grokbot|workbuddy|codebuddy)(?:-(?:bot|think16))?\b)", re.I)


MID_BOT_RE = re.compile(r"(?<![\w/])@(Cursor|Antigravity|Claude|ChatGPT|Gemini|Grok)(?:-(?:bot|think16))?\b")


def bot_user_ids() -> dict:
    """user_id -> display name for our bots across hosts (state/bot_ids.json + bot-groups.json)."""
    data = load_json(ROOT / "state" / "bot_ids.json")
    out = {str(uid): BOT_NAMES.get(name, name) for name, uid in data.items() if uid}
    try:
        groups = load_json(ROOT / "bot-groups.json")
        for name, info in (groups.get("members") or {}).items():
            uid = info.get("uid")
            if uid and str(uid) not in out:
                out[str(uid)] = name
    except Exception:
        pass
    return out


REPORT_RE = re.compile(r"(✅|⚠️|⚠|🔍|:white_check_mark:|:warning:|:mag:|完成|卡住|待审核)")


def is_status_report(body: str) -> bool:
    """First lines carry a ✅ 完成 / ⚠️ 卡住 / 🔍 待审核 status -> a real report, never a quiet reply."""
    head = "\n".join((body or "").strip().splitlines()[:3])
    head = re.sub(r"<@U[A-Z0-9]+(?:\|[^>]*)?>", "", head)
    if not head.strip() or "还在处理" in head or "正在处理" in head:
        return False
    return bool(REPORT_RE.search(head))


def normalize_outbound_mentions(text: str) -> str:
    """Plain @Name / truncated <@U…> -> Slack-native <@USER_ID> (all bots)."""
    try:
        import mention_normalize as mn
        return mn.normalize_mentions(text or "")
    except Exception:
        return text or ""


def reply_caller_uid(ctx: dict | None = None) -> str:
    """Who called THIS bot this turn — reply @ that person (not a fixed captain)."""
    incoming = ctx or INCOMING_CTX or {}
    sid = str(incoming.get("sender_id") or "").strip()
    if not re.match(r"^U[A-Z0-9]+$", sid):
        sid = str(os.environ.get("OPENAB_SENDER_ID") or "").strip()
    if not re.match(r"^U[A-Z0-9]+$", sid):
        return ""
    me = ""
    try:
        import captains
        me = captains.bot_ids().get(captains.my_name() or "", "") or ""
    except Exception:
        pass
    me = me or str(incoming.get("receiver_id") or "").strip()
    if me and sid == me:
        return ""
    return sid


_STATUS_NO_AT_RE = re.compile(
    r"无可选账号|正在切换账号|请稍后在本线程再\s*@|预备尝试|共享出口|"
    r"健康账号均在服务其他线程|禁止连环\s*@|占用中，不抢占|"
    r"这一轮已停止|这一轮超时|网络或服务暂时不可用|地区资格冷却|"
    r"upgrade your plan to continue|没有文字回复，自动切换到\s*acct\d+",
    re.I,
)


def is_system_status_reply(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _STATUS_NO_AT_RE.search(t):
        return True
    for v in (FRIENDLY or {}).values():
        if v and str(v)[:20] in t:
            return True
    return False


def ensure_outbound_caller_at(text: str, ctx: dict | None = None) -> str:
    """No first-line native <@U…> → prefix the caller who pinged us. Never invent a fixed target.

    管理员：状态回执（无可选账号/切号占用等）禁止再 @ 对方 bot，否则会互刷死循环。
    """
    text = str(text or "")
    if _ctx_is_backchannel(ctx):
        text = normalize_outbound_mentions(text)
    if is_system_status_reply(text):
        return text
    caller = reply_caller_uid(ctx)
    for line in (text or "").splitlines() or [text]:
        s = line.strip()
        if not s:
            continue
        s_clean = re.sub(r"^(?:\s|:cn:|:flag-cn:|🇨🇳|[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF]|[*•\-])+", "", s).strip()
        if re.match(r"^<@U[A-Z0-9]+>", s_clean):
            return text
        if caller and f"<@{caller}>" in s:
            return text
        break
    if not caller:
        return text
    # Bot→bot status already filtered; still skip @ if caller is a known bot and text is short status.
    if caller in bot_user_ids() and len((text or "").strip()) < 80:
        return text
    try:
        import backchannel as _bc
        return _bc.ensure_at_prefix(text, caller)
    except Exception:
        m_lead = re.match(r"^((?:\s|:cn:|:flag-cn:|🇨🇳|[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF]|[*•\-])+\s*)(.*)$", text, flags=re.DOTALL)
        if m_lead:
            pfx, rest = m_lead.groups()
            return f"{pfx.rstrip()} <@{caller}> {rest.lstrip()}"
        return f"<@{caller}> {text.lstrip()}" if text.strip() else f"<@{caller}>"


def deping(text: str, ids: dict | None = None) -> str:
    """Convert <@U…> to @name for HUMAN-channel anti-pingpong ONLY.
    Never use on #bot-backchannel — destroys real Slack mentions (管理员 2026-11-20)."""
    ids = bot_user_ids() if ids is None else ids
    return re.sub(r"<@(U[A-Z0-9]+)>", lambda mm: f"@{ids[mm.group(1)]}" if mm.group(1) in ids else mm.group(0), text)


def safe_deping(text: str, ctx: dict | None = None, ids: dict | None = None) -> str:
    """BC: keep/fix native <@U…>. Human: plain→native then deping bots (anti ping-pong)."""
    text = normalize_outbound_mentions(text)
    if _ctx_is_backchannel(ctx):
        return text
    return deping(text, ids)



def _ctx_is_backchannel(ctx: dict | None) -> bool:
    try:
        import backchannel as _bc
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
        ch = ""
        try:
            ch = channel_id(ctx or {})
        except Exception:
            ch = str((ctx or {}).get("channel_id") or "")
        return bool(bc_ch and ch and ch == bc_ch)
    except Exception:
        return False


IDENTITY_OK_RE = re.compile(r"\b(CHATGPT_OK|CURSOR_OK|AGY_OK|CLAUDE_OK|GEMINI_OK|GEM_OK|GROK_OK)\b")



def deliver_captain_call(text: str, ctx: dict | None = None) -> str:
    """Deliver reply; if no native @ yet, @ the caller who pinged us (who called me)."""
    ctx = ctx or INCOMING_CTX or {}
    ts = _bc_origin_ts(ctx) or thread_ts(ctx) or ""
    text = ensure_outbound_caller_at(text, ctx)
    return _strip_illegal_captain_flag(text, ts)



def maybe_start_debate(text: str, ctx: dict | None = None) -> str | None:
    """Human explicitly asked this captain to debate. Start the ledger round."""
    incoming = ctx or INCOMING_CTX or {}
    user = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT)
    if "请开始辩论" not in user and "组织一场辩论" not in user:
        return None
    try:
        import captains
        ts = thread_ts(incoming)
        if not (ts and captains.is_me(ts)):
            return None
    except Exception:
        return None
    m = re.search(r"题目只有一句[:：]\s*(.+?)(?:。|请开始|$)", user)
    topic = (m.group(1).strip() if m else "请围绕这句要求辩论")
    script = Path("/home/ubuntu/ai-group-chat/bin/debate.py")
    if not script.is_file():
        return None
    try:
        running = subprocess.check_output(["pgrep", "-f", f"debate.py review {ts}"], text=True)
    except Exception:
        running = ""
    if not running.strip():
        subprocess.Popen(
            [sys.executable, str(script), "review", ts, topic],
            cwd="/home/ubuntu/ai-group-chat/workspace",
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        log(f"debate started for {ts}")
    return f"辩论已开始。题目：{topic}。成员回复写入台账，不发到消息串。"



def _assignment_stamp():
    return Path("/home/ubuntu/ai-group-chat/state/assignment_posted.json")


def _load_assignment_stamp() -> dict:
    try:
        return json.loads(_assignment_stamp().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_assignment_stamp(data: dict) -> None:
    path = _assignment_stamp()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _visible_kind(text: str) -> str:
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(":cn:") or line.startswith("主机 "):
            continue
        lines.append(line)
    if not lines:
        return ""
    import re
    def _plain(line: str) -> str:
        s = re.sub(r"^:[a-z0-9_+-]+:\s*", "", line.strip())
        return s.replace("*", "").strip()
    first = _plain(lines[0])
    if first.startswith("定稿清单"):
        return "list"
    if first.startswith("短汇报") or first.startswith("已完成") or first.startswith("未完成"):
        return "report"
    if first.startswith("进度"):
        return "progress"
    return ""


def _keep_internal(ts: str, text: str) -> None:
    root = Path("/home/ubuntu/ai-group-chat/workspace")
    root.mkdir(parents=True, exist_ok=True)
    names = [f"DEBATE_{ts}.md", f"COLLAB_{ts.split('.', 1)[0]}.md"]
    path = next((root / name for name in names if (root / name).exists()), root / names[0])
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n\n（不发 Slack）\n" + (text or "").strip() + "\n")


def _slack_after_assignment(text: str, ctx: dict | None) -> str:
    """定稿清单公布之后，议题内部的辩论不再发到 Slack。"""
    kind = _visible_kind(text)
    ts = thread_ts(ctx or INCOMING_CTX or {})
    if kind == "list" and ts:
        stamp = _load_assignment_stamp()
        stamp[ts] = True
        _save_assignment_stamp(stamp)
        _keep_internal(ts, text)
        return text
    if not ts or not _load_assignment_stamp().get(ts):
        return text
    incoming = ctx or INCOMING_CTX or {}
    sender = str(incoming.get("sender_id") or "")
    if incoming.get("is_bot") is False or sender == "U0EXAMPLE015":
        return text
    if kind in ("report", "progress"):
        return text
    plain = (text or "").replace("*", "")
    if any(mark in plain for mark in ("进度：", "阶段：", "已完成：", "未完成：", "正在做：", "比上一拍新增：")):
        return text
    _keep_internal(ts, text)
    log("quiet: 定稿清单之后的内部内容不发 Slack")
    return DUP_MARKER


def _bc_origin_ts(ctx: dict | None = None) -> str:
    """Human origin for team process. If we are inside #bot-backchannel, climb to human origin_ts."""
    raw = thread_ts(ctx or INCOMING_CTX or {}) or os.environ.get("OPENAB_THREAD_TS") or ""
    if not raw:
        return ""
    try:
        import backchannel as _bc
        # If current channel is BC, always resolve
        ch = ""
        try:
            ch = channel_id(ctx or INCOMING_CTX or {})
        except Exception:
            ch = ""
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
        if bc_ch and ch and ch == bc_ch:
            return _bc.resolve_human_origin(raw)
        # Also resolve if raw itself is a known BC thread_ts
        entry = _bc._find_entry(_bc.load(), raw)
        if entry and str(entry.get("thread_ts") or "") == raw:
            return _bc.resolve_human_origin(raw)
    except Exception:
        pass
    return raw


def _team_process_active(ts: str) -> bool:
    """True when this human thread must keep process off the human Slack thread."""
    if not ts:
        return False
    if os.environ.get("OPENAB_DEBATE"):
        return True
    try:
        import debate_mode
        if debate_mode.enabled(ts):
            return True
        # sticky gate: human already authorized team/debate earlier
        stem = str(ts).split(".", 1)[0]
        gate = ROOT / "state" / "debate_gate" / f"{stem}.json"
        if gate.is_file():
            try:
                if json.loads(gate.read_text(encoding="utf-8")).get("allow"):
                    return True
            except (OSError, ValueError):
                pass
    except Exception:
        pass
    try:
        import backchannel as _bc
        if _bc.lookup(ts):
            return True
    except Exception:
        pass
    # live human sentence authorizing team/debate
    try:
        import debate_mode
        user = os.environ.get("OPENAB_USER_TEXT") or LAST_TEXT
        if debate_mode.authorizes(user or ""):
            return True
    except Exception:
        pass
    return False


def _human_facing_allowed(text: str) -> bool:
    """人类串白名单：短回执/协作链接/定稿/短进度。长 ✅/补充/方案一律否。"""
    body = (text or "").strip()
    if not body:
        return True
    # HARD 2026-11-22: short human identity / presence answers must pass (never BC tip)
    if len(body) <= 220 and re.search(
        r"我是|我叫|ChatGPT|Codex|WorkBuddy|Cursor|Claude|Gemini|Antigravity|在的|在线|收到",
        body,
    ) and not re.search(r"定稿清单|子任务\\d|议题\\d|方案如下|联合\\s*Cursor", body):
        return True
    if body.startswith("定稿清单"):
        return True
    if "🔗" in body and ("协作串" in body or "bot-backchannel" in body) and len(body) <= 400:
        return True
    if body.startswith("📌") or body.startswith(":pushpin:"):
        return True
    if is_receipt(body):
        return True
    plain = body.replace("*", "")
    if plain.startswith("进度") or any(mark in plain for mark in (
        "进度：", "已完成：", "未完成：", "正在做：", "比上一拍新增：",
        "【B·本拍】", "【A·总览】", "进展汇报", "工程推进细节", "针对管理员"
    )):
        return True
    if ("协作串" in body or "bot-backchannel" in body) and len(body) <= 220:
        return True
    if ("请在协作串" in body or "对照拆分写" in body) and len(body) <= 200:
        return True
    return False

def _redirect_to_backchannel(text: str, ctx: dict | None) -> bool:
    """Post discussion into #bot-backchannel. Returns True if redirected (caller must swallow)."""
    ts = _bc_origin_ts(ctx)
    if not ts:
        return False
    try:
        import backchannel as _bc
        import debate_mode
        import captains
        user = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT)
        if debate_mode.authorizes(user or ""):
            debate_mode.enable_from_text(ts, user or "")
        if not captains.designated(ts) and debate_mode.authorizes(user or ""):
            captains.ensure_default_captain(ts, "team-or-debate")
        entry = _bc.lookup(ts)
        is_new_instruction = bool(debate_mode.authorizes(user or "") and re.search(r"你是队长|你当队长|由.*带队|联合.*团队|开始帮我|请你对|帮我review|新.*任务|新开.*(?:消息串|协作串)", user or ""))
        need_new_field = False
        if not entry:
            need_new_field = True
        elif is_new_instruction:
            # Human gave a brand new team directive in this thread!
            # Old field MUST NOT be reused; open a new backchannel thread as explicitly demanded by 管理员!
            need_new_field = True
        elif entry.get("phase") in (_bc.PHASE_FINALIZED, "closed"):
            need_new_field = True

        if need_new_field:
            if not captains.is_me(ts):
                log("quiet: new BC required and not captain — skip open/redirect")
                return False
            ch = ""
            try:
                ch = channel_id(ctx or INCOMING_CTX or {})
            except Exception:
                ch = os.environ.get("OPENAB_CHANNEL") or ""
            if _bc.is_process_nest_text(user or ""):
                log(f"quiet: user text is process monologue/nesting, skip opening new field: {(user or '')[:50]}")
                return False
            title = re.sub(r"<@U[A-Z0-9]+>", " ", user or "")
            title = re.sub(r"\s+", " ", title).strip()[:60] or "团队过程"
            kind = "辩论" if ("辩论" in (user or "") or "审判" in (user or "")) else "分工"
            opened = _bc.ensure_open(
                ch or "unknown", ts, kind, title,
                force_new=True, human_text=user or title, instant_breakdown=True,
            )
            try:
                if not (opened.get("breakdown") or []):
                    _bc.auto_breakdown_after_open(opened, user or title, bot=captains.my_name())
            except Exception as exc:
                log(f"quiet: auto-breakdown on redirect open failed: {exc!r}")
            bc_ts = opened.get("thread_ts") or ""
            if ctx is not None:
                ctx["_bc_entry"] = opened
        else:
            bc_ts = entry.get("thread_ts") or ""
            if ctx is not None:
                ctx["_bc_entry"] = entry
        if not bc_ts:
            return False
        # Prefer posting as current bot
        bot = captains.my_name() or os.environ.get("OPENAB_BOT") or ""
        tok = _bc.token_for(bot)
        body = text
        # HARD 2026-11-23: never repost ledger-echo ritual into BC
        if is_ledger_echo_confirm(body) or _looks_like_fake_completion(body):
            log("quiet: skip redirect of ledger-echo / fake-completion")
            _keep_internal(ts, body)
            return True  # swallow
        # HARD: never repost friendly error into BC (prevents error ping-pong loop)
        if is_friendly_error(body):
            log("quiet: skip redirect of friendly error to BC (anti ping-pong)")
            _keep_internal(ts, body)
            return True  # swallow
        # Status-only replies must not @ another bot in BC (that restarts the loop).
        if is_status_report(body) or is_empty_confirm(body):
            body = deping(body)
        if is_empty_confirm(body):
            log("quiet: skip redirect of empty confirm")
            return True  # swallow
        is_cap = False
        try:
            is_cap = captains.is_me(ts)
        except Exception:
            is_cap = False
        # Resolve CURRENT captain uid (never invent antigravity; never use designated-dict as name)
        cap_uid = ""
        try:
            cap_uid = captains.captain_uid(ts) or ""
        except Exception:
            cap_uid = ""
        # Auto-prefix @ : 谁叫我回谁，但禁止 @ 已顺位换下的前队长（会死等）
        body = normalize_outbound_mentions(body)
        if not is_receipt(body) and not is_status_report(body):
            caller = reply_caller_uid(ctx)
            try:
                target = captains.bc_at_target(ts, caller)
            except Exception:
                target = cap_uid
            if not target:
                target = cap_uid
            try:
                body = captains.rewrite_superseded_at(body, ts)
            except Exception:
                pass
            try:
                if target:
                    body = _bc.ensure_at_prefix(body, target)
            except Exception:
                if target and f"<@{target}>" not in (body or ""):
                    body = f"<@{target}> " + (body or "").lstrip()
        gate = {}
        try:
            gate = _bc.gate_bc_post(bc_ts, body, is_captain=is_cap, captain_uid=cap_uid)
        except Exception as exc:
            log(f"quiet: gate_bc_post failed: {exc!r}")
            gate = {"ok": True}
        if not gate.get("ok"):
            log(f"quiet: blocked BC post phase={gate.get('phase')} err={gate.get('error')}")
            if gate.get("error") == "missing_at_mention":
                try:
                    target = captains.bc_at_target(ts, reply_caller_uid(ctx)) or cap_uid
                except Exception:
                    target = reply_caller_uid(ctx) or cap_uid
                if target:
                    body = f"<@{target}> " + re.sub(r"^<@U[A-Z0-9]+>\s*", "", body or "")
                    gate = {"ok": True, "phase": gate.get("phase")}
                    log("quiet: auto-fixed missing @ → current captain/caller (never superseded)")
            elif gate.get("error") == "bc_noise_forbidden":
                _keep_internal(ts, body)
                return True  # swallow noise, do not post to BC
            elif gate.get("error") in ("need_inclusion_decisions",) and is_cap:
                hint = (
                    f"<@{cap_uid}> 【硬门禁】已有成员补充 {gate.get('supplements')} 条，"
                    f"必须先逐条写「纳入/不纳入」+理由，再发定稿清单。"
                )
                try:
                    _bc.post(tok if 'tok' in dir() else _bc.token_for(bot), hint, bc_ts)
                except Exception:
                    try:
                        _bc.post(_bc.token_for(bot), hint, bc_ts)
                    except Exception:
                        pass
                _keep_internal(ts, body)
                return True
            elif is_cap and gate.get("error") in ("breakdown_too_short", "need_breakdown_first"):
                hint = (
                    f"<@{cap_uid or captains.bot_ids().get(captains.my_name(), '')}> "
                    f"【硬门禁拦截】{gate.get('hint') or gate.get('error')}。"
                )
                try:
                    if cap_uid:
                        _bc.post(tok, hint, bc_ts)
                except Exception:
                    pass
                _keep_internal(ts, body)
                return True
            else:
                _keep_internal(ts, body)
                return True
        if gate.get("action") == "accept_as_breakdown":
            r = _bc.post_breakdown(bc_ts, body, bot=bot)
            log(f"quiet: auto breakdown ok={r.get('ok')} phase={r.get('phase')} n={len(r.get('breakdown') or [])}")
            _keep_internal(ts, body)
            return True
        _bc.post(tok, body, bc_ts)
        act = gate.get("action") or ""
        try:
            if act == "record_supplement":
                _bc.record_supplement(bc_ts, body, by=bot)
            elif act == "record_inclusion":
                _bc.record_inclusion(bc_ts, body, by=bot)
            elif act == "record_inclusion_and_finalize":
                _bc.record_inclusion(bc_ts, body, by=bot)
                _bc.mark_finalized(bc_ts, body)
            elif act == "mark_finalized":
                _bc.mark_finalized(bc_ts, body)
        except Exception as exc:
            log(f"quiet: post-gate action {act} failed: {exc!r}")
        _keep_internal(ts, body)
        log(f"quiet: redirected discussion to backchannel {bc_ts} action={act or '-'}")
        return True
    except Exception as exc:
        log(f"quiet: backchannel redirect failed: {exc!r}")
        _keep_internal(ts, text)
        # Still swallow from human thread — better missing BC than polluting human thread
        return True



def _bc_inbox_for_captain(ctx: dict | None, limit: int = 8) -> str:
    """When captain is @-ed in #bot-backchannel, paste recent member replies into the prompt
    so the model cannot claim「无人回复」(管理员 2026-11-20)."""
    try:
        import backchannel as _bc
        import captains as _cap
    except Exception:
        return ""
    ctx = ctx or INCOMING_CTX or {}
    ch = str(channel_id(ctx) or "")
    ts = str(thread_ts(ctx) or "")
    if not (ch and ts):
        return ""
    try:
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
    except Exception:
        bc_ch = ""
    if not bc_ch or ch != bc_ch:
        return ""
    tok = ""
    try:
        tok = _cap.my_token() or ""
    except Exception:
        tok = ""
    if not tok:
        return ""
    try:
        r = slack_api(tok, "conversations.replies", {"channel": ch, "ts": ts, "limit": 80}, get=True)
        msgs = r.get("messages") or [] if isinstance(r, dict) else []
    except Exception:
        return ""
    me = str(ctx.get("receiver_id") or "") or ""
    try:
        me = me or str((_cap.bot_ids() or {}).get(_cap.my_name(), "") or "")
    except Exception:
        pass
    names = {}
    try:
        names = {v: k for k, v in (_cap.bot_ids() or {}).items()}
    except Exception:
        names = {}
    lines = []
    for m in msgs[-40:]:
        if not isinstance(m, dict):
            continue
        u = str(m.get("user") or "")
        text = str(m.get("text") or "").strip()
        if not text or u == me:
            continue
        if re.search(r"还在处理|读取失败|进度见下方|hourglass_flowing_sand|任务进度", text):
            continue
        who = names.get(u) or u
        if me and f"<@{me}>" not in text and not re.search(
            r"补充|成果|观点|审核|反驳|否定表|没问题|有疑问", text
        ):
            continue
        one = re.sub(r"\s+", " ", text)[:320]
        lines.append(f"- [{m.get('ts')}] {who}: {one}")
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return (
        "【协作串近期成员回复（必须入账；禁止报无人回复）】\n"
        + "\n".join(lines)
        + "\n请逐条评估：补充→纳入/不纳入+理由；成果→组织议题式审核；有疑问→不得催签完成。"
    )



def format_three_part_navigation(ctx: dict | None, text: str = "", entry: dict | None = None) -> str:
    """Standard 3-part numbered navigation for human-facing thread links (管理员 2026-11-23 规范)."""
    ctx = ctx or INCOMING_CTX or {}
    ts = _bc_origin_ts(ctx) or thread_ts(ctx or {}) or ""
    is_cap = False
    try:
        import captains
        origin = ts or _bc_origin_ts(ctx) or thread_ts(ctx or {})
        try:
            import backchannel as _bc
            origin = _bc.resolve_human_origin(str(origin or "")) or origin
        except Exception:
            pass
        is_cap = bool(origin) and captains.is_me(str(origin))
    except Exception:
        is_cap = False

    # NON-CAPTAIN BOTS MUST NEVER POST NAVIGATION CARDS TO THE HUMAN THREAD!
    if not is_cap:
        return ""

    try:
        import backchannel as _bc
        if not entry and ctx:
            entry = ctx.get("_bc_entry")
        if not entry and ts:
            entry = _bc.lookup_main_field(ts) or _bc.lookup(ts) or {}
        phase = _bc.phase_of(ts) if ts else ((entry or {}).get("phase") or "")
    except Exception:
        entry = entry or {}
        phase = (entry or {}).get("phase") or ""

    link = (entry or {}).get("link") or ""
    dir_link = (entry or {}).get("directory_link") or ""
    try:
        import backchannel as _bc_nav
        bc_ts_nav = str((entry or {}).get("thread_ts") or "")
        bc_ch_nav = str(_bc_nav.channel_id() or "")
        link = _bc_nav.ensure_thread_link(link, bc_ts_nav, bc_ch_nav)
        dir_link = _bc_nav.ensure_thread_link(dir_link, str((entry or {}).get("directory_ts") or ""), bc_ch_nav)
    except Exception:
        pass
    
    # Stale title sanitization: never display old succession or process monologue titles
    user_txt = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""
    clean_user = re.sub(r"<@U[A-Z0-9]+>", " ", user_txt)
    clean_user = re.sub(r"\s+", " ", clean_user).strip()[:60]
    title = (entry or {}).get("title") or ""
    if not title or "顺位接任" in title or "团队过程" in title:
        title = clean_user or "团队技术攻坚与任务实施"
    kind = (entry or {}).get("kind") or "分工"
    phase_map = {
        "awaiting_breakdown": "队长拆解子任务中",
        "awaiting_supplements": "成员补充与对抗反驳中",
        "finalized": "定稿清单已确定·执行中",
        "debating": "各论题交叉质询中",
        "signed": "全员已核验签字",
    }
    phase_zh = phase_map.get(phase, "推进中")

    header = "🇨🇳 *【队长接单与消息串导航】*"
    desc = "队长带领团队在此展开技术质询、方案碰撞与分工，不干扰主线程"

    nav_lines = [
        header,
        "",
        f"1. *本次任务专属协作串（团队{kind}）：*",
        f"   🔗 <{link}|点击进入 #bot-backchannel 专属协作串>" if link else "   （协作串创建中…）",
        f"   • *当前事项*：{title}",
        f"   • *当前阶段*：{phase_zh}",
        f"   • *说明*：{desc}",
        "",
    ]
    nav_lines.extend([
        "2. *人类指挥主线程（当前窗口）：*",
        "   • *说明*：管理员发布最高指令、审查最终定稿与验收交付的唯一正式出口",
    ])
    nav = "\n".join(nav_lines)

    # If the model gave a direct response to human's question, preserve opening core explanation
    clean_lead = ""
    for para in (text or "").split("\n\n"):
        p = para.strip()
        if not p or p.startswith("🇨🇳") or p.startswith(":cn:") or p.startswith("📌"):
            continue
        clean_lead = p
        break
    if clean_lead and len(clean_lead) > 15:
        clean_lead = re.sub(r"<@U[A-Z0-9]+>\s*", "", clean_lead)[:350]
        return f"{clean_lead}\n\n---\n{nav}"
    return nav


def _team_phase_blocks_human_answer(ctx: dict | None, text: str) -> str | None:
    """If team/debate field not past breakdown, replace long human-thread answers with 3-part navigation."""
    try:
        import debate_mode
        import backchannel as _bc
        import captains as _cap
    except Exception:
        return None
    user = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT)
    if not debate_mode.authorizes(user or ""):
        return None
    ts = _bc_origin_ts(ctx) or thread_ts(ctx or {}) or ""
    if not ts:
        return None
    try:
        lock_data = _bc.load_thread_team_lock(ts, str((ctx or {}).get("origin_ts") or ""))
        if lock_data:
            locked = list(_bc.locked_team_uids(ts, str((ctx or {}).get("origin_ts") or "")) or [])
            cap_rec = _cap.designated(ts) or _cap.captain(ts) or {}
            cap_uid = str(cap_rec.get("user_id") or "")
            lock_cap = lock_data.get("captain") if isinstance(lock_data.get("captain"), dict) else {}
            lcap_uid = str(lock_cap.get("user_id") or "")
            if lcap_uid and lcap_uid.startswith(("U", "W")) and lcap_uid not in locked:
                locked.append(lcap_uid)
            others = [u for u in locked if u and u != cap_uid]
            if not others:
                return None
    except Exception:
        pass
    try:
        phase = _bc.phase_of(ts)
        entry = _bc.lookup(ts) or {}
    except Exception:
        return None
    plain = (text or "").strip()
    if not plain:
        return None
    # Progress/status/BC-link inquiries or reports NEVER get blocked into 3-part navigation
    if _PROGRESS_ASK_RE.search(user or "") or _BC_ASK_RE.search(user or ""):
        return None
    if re.search(
        r"【B·本拍】|【A·总览】|【队长汇报】|【组员汇报】|进度汇报|进度如下|针对管理员[^\n]{0,20}汇报|"
        r"(?:^|\n)\s*(?:[-*•#]+\s*)?(?:\*{1,2})?(?:已完成|未完成|正在做|当前进展|当前动态)\s*[:：]|"
        r"工程推进细节\s*[:：]",
        plain,
    ):
        return None
    # Allow short status / links / 定稿清单 / A/B progress
    if not plain:
        return None
    if plain.startswith("定稿清单") or plain.startswith("进度") or "🔗" in plain or "协作串" in plain:
        return None
    if is_receipt(plain) or (is_status_report(plain) and len(plain) <= 260) or is_empty_confirm(plain):
        return None
    # Block long conclusions before supplements collected / breakdown posted
    need_block = phase in ("awaiting_breakdown", "unknown", "") or (
        phase == "awaiting_supplements" and len(plain) > 400 and re.search(r"方案|结论|彻底|联合|已经把|解决方案", plain)
    )
    # Always block long "联合 Cursor/已摸透" style answers until finalized
    if phase != "finalized" and len(plain) > 350 and re.search(
        r"联合\s*Cursor|已经.*摸透|5\s*大|解决方案如下|代码级替代|请管理员拍板", plain
    ):
        need_block = True
    if not need_block:
        return None
    return format_three_part_navigation(ctx, text, entry)


def quiet_slack(text: str, ids: dict | None = None, ctx: dict | None = None) -> str:
    import captains
    """Human thread stays quiet for team/debate process.

    Human @ anyone → reply stays on the human thread.
    Only bot↔bot debate/分工 process (质询/补充/长文/@bot) goes to #bot-backchannel.
    Outside team process, bot-only @ chatter is still swallowed (anti ping-pong);
    plain answers and human-addressed replies post (bot @ depings).
    OPENAB_DEBATE=1 still keeps replies off Slack entirely (ledger path).
    """
    # Honesty: strip fake collab claims when BC has no substantive replies
    try:
        import re as _re
        ts0 = _bc_origin_ts(ctx)
        # Avoid self-interception: if text is diagnosing/fixing the gate or quoting error text, do not rewrite
        is_fixing_gate = bool(_re.search(r"本场协作证据不足|阶段=`?[a-z_]+`?|协作串完成拆分|root cause|根因|bug fix|修复方案|真机闭环|验收矩阵", text or ""))
        is_member_dispatch = bool(_re.search(r"<@U[A-Z0-9]+>", text or "")) and bool(_re.search(r"已启动|分工|派发|请各位成员|议题|辩论议程|团队联合分工", text or ""))
        if ts0 and text and not is_fixing_gate and not is_member_dispatch and not is_receipt(text) and _re.search(r"已与|联合了?|一起(?:遍历|讨论|辩论)|团队一致|达成共识|已辩论", text):
            import report_honesty_check as _hon
            n, hits, phase = _hon.substantive_count(ts0)
            api_err = any(str(h).startswith("api_error:") or str(h).startswith("read_failed:") for h in hits)
            if n <= 0 and not api_err:
                log(f"quiet: honesty rewrite fake collab claim phase={phase} n=0")
                text = (
                    "本场协作证据不足（BC 无实质补充/辩论记录），不能宣称已联合讨论。"
                    f"阶段=`{phase}`。请先在协作串完成拆分→补充→纳入/不纳入→定稿。"
                    "（非队长不得加队长旗标）"
                )
    except Exception as exc:
        log(f"quiet: honesty check failed: {exc!r}")

    # Hard gate: team field without breakdown/supplements → no long human-thread conclusions
    blocked = _team_phase_blocks_human_answer(ctx, text)
    if blocked is not None:
        log(f"quiet: block premature human answer phase-gate len={len(text or '')}")
        try:
            # still park a copy internally / BC if possible
            _redirect_to_backchannel(text, ctx)
        except Exception as exc:
            log(f"quiet: park blocked answer failed: {exc!r}")
        import captains
        ts0 = _bc_origin_ts(ctx) or thread_ts(ctx or {})
        if not captains.is_me(str(ts0 or "")):
            log(f"quiet: member bot {captains.my_name()} blocked from human thread during team phase")
            return DUP_MARKER
        return blocked

    # Non-captain bots must NEVER speak in the human thread during an active team task (preserve human channel cleanliness)
    ts0 = _bc_origin_ts(ctx) or thread_ts(ctx or {})
    if ts0 and not captains.is_me(str(ts0)):
        import debate_mode
        _dm_fn = getattr(debate_mode, "enabled", getattr(debate_mode, "is_enabled", lambda _: False))
        if _dm_fn(str(ts0)):
            user_txt = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""
            is_team_directive = bool(re.search(
                r"你是队长|你当队长|由.*带队|联合.*团队|开始帮我|请你对.*开始|帮我review|重新.*|新.*任务|当前你是队长|组[层成]团队",
                user_txt
            ))
            if is_team_directive or re.search(r"成员协同|专属协作串导航|定稿清单|完成 成员协同", text or ""):
                if not is_receipt(text):
                    log(f"quiet: member {captains.my_name()} silenced in human thread for team task")
                    return DUP_MARKER

    if not text or _is_marker(text):
        return text
    if _is_no_reply(text):
        log("quiet: swallow NO_REPLY (prevents bot-to-bot @ ping-pong)")
        return DUP_MARKER
    if os.environ.get("OPENAB_DEBATE"):
        return text
    started = maybe_start_debate(text, ctx)
    if started:
        return started
    if WAKE_TURN:
        log("quiet: wake turn, reply stays off Slack")
        return DUP_MARKER

    ids = bot_user_ids()
    # 队长心跳：副队长/顺位监视器用
    try:
        import captains as _cap_hb
        _ts_hb = _bc_origin_ts(ctx) or thread_ts(ctx or {})
        if _ts_hb and _cap_hb.is_me(_ts_hb):
            _cap_hb.write_heartbeat(_ts_hb, detail="quiet_slack")
    except Exception:
        pass
    ctx = ctx or INCOMING_CTX or {}
    ts = _bc_origin_ts(ctx)
    text = _slack_after_assignment(text, ctx)
    if _is_marker(text):
        return text

    # Human @ during team/debate: 人类串只留短回执/链接/定稿/进度；过程长文必须进 #bot-backchannel。
    # 禁止把整场协作发言堆在人类频道（管理员 2026-11-20 纠偏）。
    if from_real_human(ctx):
        if _team_process_active(ts):
            plain = (text or "").strip()
            # HARD 2026-11-22: already on BC / simple identity ask → never replace with BC tip
            on_bc = False
            try:
                import backchannel as _bc
                bc_ch = str((_bc.load() or {}).get("channel_id") or "")
                on_bc = bool(bc_ch) and str(channel_id(ctx) or "") == bc_ch
            except Exception:
                on_bc = False
            user_q = (os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or "").strip()
            simple_ask = bool(re.search(
                r"^(?:<@U[A-Z0-9]+>\\s*)*(你是谁|你叫什么|在吗|在不在|hello|hi)\\s*[?？!！.。]*$",
                user_q,
                re.I,
            ))
            progress_ask = bool(_PROGRESS_ASK_RE.search(user_q) or _BC_ASK_RE.search(user_q))
            # Check is_progress_report BEFORE enforce_human_outbound attaches "#bot-backchannel 团队协作消息串" footer,
            # otherwise the attached footer itself turns is_progress_report=True and bypasses _redirect_to_backchannel!
            is_progress_report = bool(re.search(
                r"【B·本拍】|【A·总览】|【队长汇报】|组员汇报】|针对.*汇报|工程推进细节|已完成[:：]|未完成[:：]|正在做[:：]|进展汇报|任务进度|核验证据|定稿清单|#bot-backchannel 团队协作消息串|专属协作串",
                plain,
            ))
            try:
                import debate_mode as _dm_q0
                _uinit = bool(_dm_q0.authorizes(user_q))
            except Exception:
                _uinit = bool(re.search(r"请.*团队.*(?:解决|寻找|做)|联合.*团队|开启辩论", user_q))
            if (
                not on_bc and _uinit and not simple_ask and not progress_ask and not is_progress_report
                and not _human_facing_allowed(plain) and not is_receipt(plain)
                and not (len(plain) <= 180 and ("🔗" in plain or "协作串" in plain or plain.startswith("定稿清单")))
            ):
                if _redirect_to_backchannel(plain, ctx):
                    log("quiet: human @ team — redirected raw process/dispatch to BC before outbound gate")
                    if not captains.is_me(ts):
                        log(f"quiet: member bot {captains.my_name()} redirected to BC; skip navigation in human thread")
                        return DUP_MARKER
                    try:
                        import backchannel as _bc
                        entry = (ctx or {}).get("_bc_entry") or _bc.lookup(ts) or {}
                        tip = format_three_part_navigation(ctx, plain, entry)
                        return deliver_captain_call(tip, ctx)
                    except Exception as exc:
                        log(f"quiet: format nav reply failed: {exc!r}")
                        return deliver_captain_call("🇨🇳 *【队长接单】* 已将协作过程转入 #bot-backchannel 专属协作串。", ctx)
            # HARD 2026-11-23: never raw-pass ledger-echo / fake captain report
            plain = enforce_human_outbound(plain, ctx)
            is_progress_report = is_progress_report or bool(re.search(
                r"【B·本拍】|【A·总览】|【队长汇报】|组员汇报】|针对.*汇报|工程推进细节|已完成[:：]|未完成[:：]|正在做[:：]|进展汇报|任务进度|核验证据|定稿清单|#bot-backchannel 团队协作消息串|专属协作串",
                plain,
            ))
            try:
                import debate_mode as _dm_q
                user_init_team = bool(_dm_q.authorizes(user_q))
            except Exception:
                user_init_team = bool(re.search(r"请.*团队.*(?:解决|寻找|做)|联合.*团队|开启辩论", user_q))
            if on_bc or simple_ask or progress_ask or is_progress_report or not user_init_team:
                if is_ledger_echo_confirm(plain) or _looks_like_fake_completion(plain):
                    plain = enforce_human_outbound(plain, ctx)
                out = safe_deping(plain, ctx, ids)
                log(f"quiet: human @ team — delivered directly to human thread on_bc={on_bc} prog_ask={progress_ask} prog_rep={is_progress_report} user_init_team={user_init_team}")
                return deliver_captain_call(out, ctx)
            # allow short human-facing only (after gate)
            if _human_facing_allowed(plain) or is_receipt(plain):
                out = safe_deping(plain, ctx, ids)
                log("quiet: human @ team — keep short human-facing")
                return deliver_captain_call(out, ctx)
            if len(plain) <= 180 and ("🔗" in plain or "协作串" in plain or plain.startswith("定稿清单")):
                out = safe_deping(plain, ctx, ids)
                return deliver_captain_call(out, ctx)
            # long / process answer → BC (must create/reuse field first)
            if _redirect_to_backchannel(plain, ctx):
                log("quiet: human @ team — redirected process to BC (not human channel)")
                # Non-captain bots MUST NOT post navigation to the human thread!
                if not captains.is_me(ts):
                    log(f"quiet: member bot {captains.my_name()} redirected to BC; skip navigation in human thread")
                    return DUP_MARKER
                # Only the designated CAPTAIN leaves standard 3-part navigation on human thread
                try:
                    import backchannel as _bc
                    entry = (ctx or {}).get("_bc_entry") or _bc.lookup(ts) or {}
                    tip = format_three_part_navigation(ctx, plain, entry)
                    return deliver_captain_call(tip, ctx)
                except Exception as exc:
                    log(f"quiet: format nav reply failed: {exc!r}")
                    return deliver_captain_call("🇨🇳 *【队长接单】* 已将协作过程转入 #bot-backchannel 专属协作串。", ctx)
            if not captains.is_me(ts):
                log(f"quiet: human @ team — member bot {captains.my_name()} process answer swallowed (not captain)")
                return DUP_MARKER
            out = safe_deping(plain, ctx, ids)
            log("quiet: human @ team — BC redirect failed; deping shortfall")
            return deliver_captain_call(out, ctx)
        gated = safe_deping(enforce_human_outbound(text, ctx), ctx, ids)
        log("quiet: human @ — post on human thread (bot @ depinged, gated)")
        return deliver_captain_call(gated, ctx)

    if _team_process_active(ts):
        # HARD 2026-11-23: ledger-echo / empty ritual never posts (incl. via BC redirect)
        if is_ledger_echo_confirm(text) or is_empty_confirm(text) or _looks_like_fake_completion(text):
            try:
                import captains
                me = captains.bot_ids().get(captains.my_name() or "", "") or str(ctx.get("receiver_id") or "")
                peers = re.findall(r"<@(U[A-Z0-9]+)>", text or "")
                for peer in peers:
                    if peer and peer != me:
                        note_pingpong(ts, me, peer, empty=True)
            except Exception:
                pass
            log("quiet: swallow ledger-echo/empty confirm (anti ping-pong; no BC repost)")
            return DUP_MARKER
        plain_t = (text or "").strip()
        if (is_status_report(plain_t) and len(plain_t) > 200) or len(plain_t) > 280 or re.search(r"补充[:：]|方案|结论|子任务", plain_t):
            if is_ledger_echo_confirm(plain_t) or _looks_like_fake_completion(plain_t):
                log("quiet: refuse BC redirect of ledger-echo")
                return DUP_MARKER
            if _redirect_to_backchannel(plain_t, ctx):
                log("quiet: team process — force BC for long/status/supplement")
                return DUP_MARKER
        if _human_facing_allowed(text):
            out = safe_deping(text, ctx, ids)
            log("quiet: team process — keep short human-facing line (bot @ depinged)")
            return deliver_captain_call(out, ctx)
        if _redirect_to_backchannel(text, ctx):
            return DUP_MARKER
        log("quiet: team process — swallow discussion (redirect failed)")
        return DUP_MARKER

    body = text.strip()
    if IDENTITY_OK_RE.search(body):
        log("quiet: identity OK token present, posting (de-ping bots)")
        return deliver_captain_call(safe_deping(text, ctx, ids), ctx)

    human_mention = any(u not in ids for u in re.findall(r"<@(U[A-Z0-9]+)>", body))
    bot_uids = re.findall(r"<@(U[A-Z0-9]+)>", body)
    only_bot_uid = bool(bot_uids) and all(u in ids for u in bot_uids)
    lead = LEAD_RE.match(body)
    lead_bot = bool(lead and (lead.group(2) in ids if lead.group(2) else True))
    mid_bot = bool(MID_BOT_RE.search(body))

    if is_empty_confirm(text) and (only_bot_uid or lead_bot or mid_bot):
        log("quiet: swallow empty @bot confirm outside team mode")
        return DUP_MARKER

    if human_mention:
        log("quiet: human-addressed reply, posting (bot @ depinged)")
        return deliver_captain_call(safe_deping(text, ctx, ids), ctx)

    if only_bot_uid or lead_bot or mid_bot:
        log("quiet: bot-only address outside team process, staying off Slack")
        return DUP_MARKER

    log("quiet: not a team/debate process, posting the reply with mentions kept")
    return deliver_captain_call(text, ctx)


def _is_marker(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and (s in (DUP_MARKER, "\u00b7") or bool(re.fullmatch(r"[·.]{1,8}", s)))


def _is_no_reply(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    return bool(re.fullmatch(
        r"(?:(?::cn:|🇨🇳)\s*)?(?:<@U[A-Z0-9]+(?:\|[^>]*)?>\s*)*(?:NO_REPLY|No response requested\.?)[.。!！]?",
        s,
        re.I,
    ))


def find_dup_markers(messages: list, bot_user: str, since: float) -> list:
    out = []
    for msg in messages or []:
        try:
            ts = float(msg.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if msg.get("user") == bot_user and ts >= since - 1 and _is_marker(msg.get("text") or ""):
            out.append(str(msg.get("ts")))
    return out


def cleanup_dup_reply(token_file: str, ctx: dict, api=None, tries: int = 12, every: float = 5.0) -> threading.Thread:
    """Background: delete this bot's duplicate-marker reply in the thread."""
    api = api or slack_api
    token, channel, ts = bot_token(token_file), channel_id(ctx), thread_ts(ctx)
    bot_user = str(ctx.get("receiver_id") or "")
    since = time.time()

    def run() -> None:
        if not (token and channel and ts and bot_user):
            return
        for _ in range(tries):
            time.sleep(every)
            body = api(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 200}, get=True)
            found = find_dup_markers(body.get("messages") or [], bot_user, since)
            for mts in found:
                res = api(token, "chat.delete", {"channel": channel, "ts": mts})
                log(f"dedup marker {mts} deleted={res.get('ok')} {res.get('error') or ''}".rstrip())
            if found:
                return

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th


# ---------- immediate ack + duplicate merge (human @-mentions) ----------
# Turn.start posts ONE short ack from the mentioned bot within seconds ("收到，正在…；进度见下方进度条"),
# addressed to the human (so quiet_slack keeps it), deduped per human message in state/acks.json, and asks
# openab-progress to move this thread's bar to the bottom (state/progress/bump_<ts>). A near-identical
# message that arrived while the same bot was already on the same instruction in the same thread is
# merged: ack "已在处理上一条相同指令", no second run (adapters call merge_duplicate()).
# A different human message that arrives while this bot is busy is NOT held until the turn ends:
# progress_bar offers it to the side lane, the running Turn starts it in parallel, and whichever
# finishes first is posted first. OpenAB still delivers the queued prompt later; side_skip drops it.
ACKS = ROOT / "state" / "acks.json"
TURNS = ROOT / "state" / "turns"
ACK_PREFIX = "收到，"
DUP_ACK = "收到，已在处理上一条相同指令，这条已合并，不会重复执行。进度见下方进度条。"
SIMILAR = 0.9
RECEIPT_RE = re.compile(r"收到，(?:正在处理|已在处理|这条已同时)")


def is_receipt(text: str) -> bool:
    """True if text is an automated bot receipt / ack / progress acknowledgment."""
    t = str(text or "")
    if not t:
        return False
    t_clean = re.sub(r"^(?:\s|:cn:|🇨🇳|<@[A-Z0-9]+(?:\|[^>]*)?>|\*)+", "", t).strip()
    if RECEIPT_RE.search(t_clean[:300]) and ("进度条" in t_clean or "进度见" in t_clean):
        return True
    if t_clean.startswith("收到，正在处理") or t_clean.startswith("收到，已在处理"):
        return True
    if "进度见下方进度条" in t:
        return True
    if "已接团队任务" in t and ("先拆" in t or "协作串" in t):
        return True
    if "同一问题可多次追问" in t or "不会再复读" in t:
        return True
    if "这是回执" in t or "这仍是回执" in t:
        return True
    if "保持静默" in t or "没有新任务" in t or "维持静默" in t:
        return True
    if re.search(
        r"(?:核查回执|状态回执|同批重复回执|无新增工程指令|无新增指令|"
        r"与我的核对一致|核对结论一致|本串维持\s*[AB].*待管理员裁决|"
        r"第\s*\d+\s*次收到.*?(?:状态回执|核查回执)|已确认待管理员拍板)",
        t,
    ) and not re.search(r"https?://|/(?:home|opt|tmp|etc)/|\bpytest\b|\bunittest\b|git diff|```", t):
        return True
    if re.search(r"upgrade your plan to continue|没有文字回复，自动切换到\s*acct\d+|第[一二三四五六七八九十百\d]+次收到同文.*Upgrade your plan", t, re.I):
        return True
    return False



EMPTY_WORDS = (
    "完成", "已阅", "明白", "收到", "好的", "好", "确认一致", "确认", "待命", "在线", "在",
    "空确认不回应", "空确认", "不回应", "无需再回复", "无需再回", "不再重复确认", "不再重复",
    "本串已关闭", "复核侧关闭", "复核侧待命", "复核侧在线", "双方都已待命", "继续待命",
    "等待执行侧", "等执行侧", "有结果再联系", "有回读结果再叫我", "不再接", "已停止回应",
    "此类空确认", "无内容确认", "不再回复", "本轮不再回复", "已阅待命",
)

# Long bot↔bot "已纳入 / 冻结 / 不构成 PASS" echoes that previously defeated
# is_empty_confirm (len after strip >> 6) and reset ping_pong counters.
LEDGER_ECHO_MARKERS = (
    "已纳入", "纳入你对", "台账入账", "逐条入账", "补充评估",
    "继续保持不变", "继续冻结", "保持冻结",
    "确认循环已", "互签循环已", "确认循环已全面终止", "互签循环已彻底终止",
    "静待实质性交付", "证据闭环前", "双方共识",
    "不构成新成果", "不构成成果", "不构成 PASS", "不构成PASS",
    "不终审", "不签字", "不催签", "不写 PASS", "不写PASS", "严禁标记",
    "无新增实测", "无新增成果", "无新增实测数据", "无新增实测成果", "无新增数据",
    "S1–S8", "S1-S8", "双闸证据", "ok+ts", "矩阵实测", "不启动议题式审核",
)


def is_ledger_echo_confirm(text: str) -> bool:
    """True for semantic empty ledger-echo / confirm-loop receipts.

    Matches the Antigravity↔Codex pattern (2026-11-23): long messages that only
    restate freeze gates and deny PASS, while still @-ing the peer. These must
    NOT reset ping_pong or wake another bot turn.
    """
    raw = str(text or "")
    if not raw.strip():
        return True
    # Real new deliverable: 成果： with concrete evidence markers (and not denying)
    if re.search(
        r"成果[：:].{0,80}(?:PASS|/home/ubuntu|MATRIX|matrix_run|mention_ts|final_ts|气泡|phase\s*[：:].{0,10}\d)",
        raw,
        re.I,
    ):
        if not re.search(r"不构成(?:新)?成果|本回执不构成|无新增(?:实测)?成果", raw):
            return False
    if re.search(r"(?:mention_ts|final_ts)\s*[：:=]\s*\d{10}", raw):
        return False
    if re.search(r"https://(?:bots-[\w.-]+\.)?slack\.com/archives/[A-Z0-9]+/p\d+", raw):
        if not re.search(r"不构成|不终审|不签字|无新增|继续冻结", raw):
            return False

    hits = sum(1 for m in LEDGER_ECHO_MARKERS if m in raw)
    intake = bool(re.search(r"已纳入|纳入你对|补充评估[：:]\s*纳入|逐条入账|台账入账", raw))
    freeze = bool(re.search(r"继续冻结|保持不变|确认循环已|互签循环已|静待实质性|S1[-–]S8", raw))
    deny = bool(re.search(r"不构成|不终审|不签字|不催签|严禁标记\s*PASS|无新增|不写\s*PASS", raw))
    if intake and freeze and deny and hits >= 4:
        return True
    if hits >= 6 and deny and ("纳入" in raw or "冻结" in raw):
        return True
    # Post-finalized closure ping-pong guard (e.g. 「已确认收讫 / 维持定稿结案 / 不出第二版 / 进入待命状态」)
    closure_ack = bool(re.search(
        r"确认收讫|确认闭环|确认归档|维持定稿结案|保持定稿结案|维持现有裁定|维持最终定稿|不出第二版|正式完结归档|进入待命状态|本串维持\s*[AB]|维持\s*[AB]|核查回执|状态回执|同批重复回执",
        raw,
    ))
    closure_empty = bool(re.search(
        r"没有新证据|无新证据|无新增问题|无新增事项|没有新提问|无改文件要求|没有修改文件的要求|基线一致|无需任何额外操作|3\s*人有效签字|有效签字.*达标|核查回执|状态回执|无新增工程指令|与我的核对一致|待管理员裁决|维持\s*[AB]",
        raw,
    ))
    has_question_or_new_cmd = bool(re.search(r"[?？]", raw) or re.search(r"(?:mention_ts|final_ts)\s*[：:=]\s*\d{10}", raw))
    if closure_ack and closure_empty and not has_question_or_new_cmd:
        return True
    return False



# === HARD 2026-11-23 captain outbound gate (full) ===
_REPORT_ASK_RE = re.compile(
    r"(?:队长)?(?:汇报|最终汇报|阶段汇报|分批汇报|结案|收口|交差|总结给管理员|给管理员报告|写报告|出报告|"
    r"任务进度|现在的进度|工作进度|进度如何|汇报一下|报告一下)",
    re.I,
)
_FAKE_DONE_RE = re.compile(
    r"(?:✅|:white_check_mark:)\s*完成|.完成\b",
)
_DENY_PASS_RE = re.compile(
    r"不构成(?:新)?(?:成果|PASS)|不终审|不签字|严禁标记\s*`?PASS|无新增实测|证据闭环前|继续冻结|S1[-–]S8",
    re.I,
)


def _human_asked_captain_report(user_q: str | None = None) -> bool:
    q = (user_q if user_q is not None else (os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""))
    return bool(_REPORT_ASK_RE.search(str(q or "")))


def _strip_illegal_captain_flag(text: str, ts: str | None = None) -> str:
    """Never let non-captain wear 🇨🇳/:cn:; also scrub mid-body captain self-claims."""
    body = text or ""
    try:
        import captains
        origin = ts or _bc_origin_ts(INCOMING_CTX) or thread_ts(INCOMING_CTX or {}) or captains.current()
        try:
            import backchannel as _bc
            origin = _bc.resolve_human_origin(str(origin or "")) or origin
        except Exception:
            pass
        if not captains.is_me(str(origin or "")):
            body = re.sub(r"(?:\s*(?:🇨🇳|:cn:)\s*)+", "", body)
            body = re.sub(r"【队长接单[^】]*】", "【成员协同】", body)
            body = captains.scrub_captain_claim(body)
            return body
        body = captains.flag(body, origin)
    except Exception:
        body = re.sub(r"(?:\s*(?:🇨🇳|:cn:)\s*)+", "", body or "")
    return body


def _looks_like_fake_completion(text: str) -> bool:
    raw = str(text or "")
    if not raw.strip():
        return False
    if is_ledger_echo_confirm(raw):
        return True
    # Only suppress "不催签" echoes if no real stage-advance/collab ledger evidence is present
    has_real_progress = bool(re.search(
        r"补充阶段已收口|下一步(?:发定稿|出方案|交)|已(?:完整)?入账|撤销.*踢出|(?:COLLAB_|DEBATE_|REMEDIATION_|SUPPLEMENT_)[^\s]*\.md",
        raw,
    ))
    if _FAKE_DONE_RE.search(raw) and _DENY_PASS_RE.search(raw) and not (
        has_real_progress and not re.search(r"继续冻结|严禁标记\s*`?PASS|S1[-–]S8|无新增实测", raw)
    ):
        return True
    if re.search(r"补充评估\s*[：:]\s*纳入", raw) and _DENY_PASS_RE.search(raw):
        return True
    return False


def _honest_progress_stub(ctx: dict | None, prior: str = "") -> str:
    """Captain-report / human ask: honest factual progress — never robotic canned excuses."""
    ctx = ctx or INCOMING_CTX or {}
    ts = _bc_origin_ts(ctx) or thread_ts(ctx) or ""
    who = ""
    try:
        sid = str(ctx.get("sender_id") or "")
        if sid:
            who = f"<@{sid}> "
    except Exception:
        who = ""
    try:
        if "fast_progress_report" in globals():
            rep = fast_progress_report(ts)
            if rep and len(rep.strip()) > 30:
                return f"{who}{rep}" if not rep.startswith(who) else rep
    except Exception:
        pass
    return (
        f"🇨🇳 {who}当前任务仍在紧密推进中。尚未产生已核验完成项，各项实测证据收集中。"
    )


def _captain_report_has_mandatory(text: str) -> bool:
    """Loose structural check for a real captain report (debate/collab tasks)."""
    raw = str(text or "")
    has_path = bool(re.search(r"(?:/home/ubuntu/[^\s]+)?(?:DEBATE_|COLLAB_)[^\s]*\.md", raw))
    has_sign = bool(re.search(r"(?:签字块|signatures|✅\s*签字|.签字\s*\||法定签字)", raw))
    has_conclusion = bool(re.search(r"(?:结论|总判|未完成|已完成：|不能结案|不能宣布)", raw))
    # Fake ritual fails even if path accidentally present
    if _looks_like_fake_completion(raw) or is_ledger_echo_confirm(raw):
        return False
    return has_conclusion and (has_path or has_sign or "未形成团队共识" in raw or "未发起辩论" in raw or "不需要讨论" in raw)


_BC_ASK_RE = re.compile(
    r"消息串|协作串|工作过程|讨论过程|后台.*串|bot\s*频道|团队.*过程|backchannel",
    re.I,
)
_PROGRESS_ASK_RE = re.compile(
    r"进度|汇报|做.*什么|还有.*没做|具体细节|完成情况|卡在|卡住|什么情况|到哪|执行情况|进展|到底.*进度|给我汇报|如是汇报|实际.*进度|领导团队|还在.*推进|工作吗|推进我",
    re.I,
)


def _body_has_bc_link(body: str) -> bool:
    """True if body already contains a real #bot-backchannel Slack archive permalink."""
    try:
        import backchannel as _bc
        bc_ch = str((_bc.load() or {}).get("channel_id") or "").strip()
    except Exception:
        bc_ch = ""
    if not bc_ch:
        bc_ch = "C0EXAMPLE001"
    return bool(re.search(rf"archives/{re.escape(bc_ch)}/p\d+", body or ""))


def format_backchannel_links_for_human(
    ts: str,
    ensure_open_if_captain: bool = False,
    channel: str = "",
    user_text: str = "",
) -> str:
    """Return clickable #bot-backchannel permalinks for origin thread ts (main + archive directory)."""
    if not ts:
        return ""
    try:
        import backchannel as _bc
        import captains as _cap
    except Exception:
        return ""
    try:
        data = _bc.load() or {}
        origin = _bc.resolve_human_origin(str(ts)) or str(ts)
        stem = origin.split(".", 1)[0]
        threads = data.get("threads") or {}
        raw_items = list(threads.get(origin) or []) + list(threads.get(stem) or [])
        seen_ts: set[str] = set()
        main_items: list[dict] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            bts = str(it.get("thread_ts") or "")
            if not bts or bts in seen_ts:
                continue
            seen_ts.add(bts)
            title = str(it.get("title") or "")
            if "修理工" in title or title.startswith("【修理工"):
                continue
            if it.get("link") or it.get("permalink"):
                main_items.append(it)

        if not main_items and ensure_open_if_captain and _cap.is_me(origin):
            title = re.sub(r"<@U[A-Z0-9]+>", " ", user_text or "")
            title = re.sub(r"\s+", " ", title).strip()[:60] or "团队协作过程"
            kind = "辩论" if ("辩论" in (user_text or "") or "审判" in (user_text or "")) else "分工"
            opened = _bc.ensure_open(
                channel or "unknown", origin, kind, title,
                force_new=False, human_text=user_text or title, instant_breakdown=True,
            )
            if isinstance(opened, dict) and (opened.get("link") or opened.get("thread_ts")):
                main_items.append(opened)

        main_items.sort(key=lambda x: (str(x.get("at") or ""), str(x.get("thread_ts") or "")), reverse=True)
        lines: list[str] = []
        active = [x for x in main_items if str(x.get("phase") or "") != "superseded"]
        ordered = active + [x for x in main_items if x not in active]
        for idx, it in enumerate(ordered[:3], 1):
            link = str(it.get("link") or it.get("permalink") or "")
            if not link:
                continue
            phase = str(it.get("phase") or "-")
            by = str(it.get("by") or "-")
            at = str(it.get("at") or "")
            label_tag = "当前主协作串" if idx == 1 else f"历史协作串{idx}"
            lines.append(f"{idx}. <{link}|点击进入 #bot-backchannel {label_tag}>（发起：`{by}`｜阶段：`{phase}`｜`{at}`）")

        dirs = data.get("directories") or {}
        d = dirs.get(origin) or dirs.get(stem) or {}
        dlink = str((d or {}).get("link") or "") if isinstance(d, dict) else ""
        if dlink and dlink not in "\n".join(lines):
            lines.append(f"• <{dlink}|查看 #bot-backchannel 本任务总索引目录>")
        return "\n".join(lines)
    except Exception as exc:
        log(f"format_backchannel_links_for_human error: {exc!r}")
        return ""


def enforce_human_outbound(text: str, ctx: dict | None = None) -> str:
    """HARD gate before any human-visible Slack post (incl. already-on-BC)."""
    ctx = ctx or INCOMING_CTX or {}
    ts = _bc_origin_ts(ctx) or thread_ts(ctx) or ""
    user_q = os.environ.get("OPENAB_USER_TEXT") or visible(LAST_TEXT) or ""
    body = (text or "").strip()
    if not body or _is_marker(body):
        return body
    body = _strip_illegal_captain_flag(body, ts)

    asked = _human_asked_captain_report(user_q)
    bc_asked = bool(_BC_ASK_RE.search(user_q))
    prog_asked = bool(_PROGRESS_ASK_RE.search(user_q))
    bad = (
        _looks_like_fake_completion(body)
        or is_ledger_echo_confirm(body)
        or "收到管理员问询" in body
        or "正在调取当前最新进展" in body
    )

    if bad:
        log("quiet: BLOCK ledger-echo / fake-completion / canned-ack on human outbound")
        stub = _honest_progress_stub(ctx, body)
        body = _strip_illegal_captain_flag(stub, ts)
    elif not asked and is_ledger_echo_confirm(body):
        log("quiet: BLOCK ledger-echo even for non-report human ask")
        body = _strip_illegal_captain_flag(_honest_progress_stub(ctx, body), ts)

    # HARD 2026-11-25 (管理员): When human asks for 消息串/工作过程, or captain answers team/progress,
    # ensure real #bot-backchannel link(s) are NEVER missing from Slack reply!
    try:
        is_cap = _is_captain(ts)
        team_auth = False
        try:
            import debate_mode as _dm_ob
            team_auth = bool(_dm_ob.authorizes(user_q))
        except Exception:
            pass
        need_bc = bc_asked or (is_cap and (prog_asked or team_auth))
        if need_bc and not _body_has_bc_link(body):
            bc_block = format_backchannel_links_for_human(
                ts, ensure_open_if_captain=(is_cap and (bc_asked or team_auth)),
                channel=channel_id(ctx), user_text=user_q,
            )
            if bc_block:
                body = f"{body}\n\n*📌 #bot-backchannel 团队协作消息串：*\n{bc_block}"
    except Exception as exc:
        log(f"enforce_human_outbound bc attach failed: {exc!r}")

    if asked and not bad:
        log("quiet: human asked report — deliver substantive model report directly")
    return body


# === end HARD 2026-11-23 captain outbound gate ===

def is_empty_confirm(text: str) -> bool:
    """True for hollow ack / 已阅 / 空确认 loops with no new substance."""
    raw = str(text or "")
    if not raw.strip():
        return True
    if is_ledger_echo_confirm(raw):
        return True
    t = visible(raw)
    t = re.sub(r"主机[^\n。]*[。.]?", " ", t)
    t = re.sub(r"(?:ChatGPT-Codex-New|Antigravity|Gemini|WorkBuddy|Cursor|Claude)(?:-Bot)?[：:]?", " ", t, flags=re.I)
    t = re.sub(r":[a-z0-9_+-]+:", " ", t)
    t = re.sub(r"[✅✔️⚠🔍🇨🇳\*_`#\-\|]", " ", t)
    for w in sorted(EMPTY_WORDS, key=len, reverse=True):
        t = t.replace(w, " ")
    for w in (
        "核对", "回执", "台账", "边界", "门禁", "清单", "责任", "改派", "接管",
        "探针", "阻塞", "账号", "调度", "旁路", "主线", "标识", "规范", "收口",
        "关于", "以及", "继续", "维持", "全场", "硬", "并", "的", "与", "及",
    ):
        t = t.replace(w, " ")
    t = re.sub(r"[\s。．.，,！!？\?：:；;（）\(\)【】\[\]]+", "", t)
    return len(t) <= 6


def _pingpong_path(ts: str) -> Path:
    d = ROOT / "state" / "ping_pong"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{str(ts or '').split('.', 1)[0]}.json"


def note_pingpong(ts: str, me: str, peer: str, empty: bool) -> int:
    """Record empty bot↔bot exchange; return consecutive empty count for this pair."""
    if not (ts and me and peer):
        return 0
    path = _pingpong_path(ts)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    key = "|".join(sorted([me, peer]))
    rec = data.get(key) or {"n": 0, "at": 0}
    now = time.time()
    if empty and now - float(rec.get("at") or 0) < 180:
        rec["n"] = int(rec.get("n") or 0) + 1
    elif empty:
        rec["n"] = 1
    else:
        rec["n"] = 0
    rec["at"] = now
    data[key] = rec
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return int(rec["n"])


def pingpong_tripped(ts: str, me: str, peer: str, limit: int = 3) -> bool:
    path = _pingpong_path(ts)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    key = "|".join(sorted([me, peer]))
    rec = data.get(key) or {}
    return int(rec.get("n") or 0) >= limit and time.time() - float(rec.get("at") or 0) < 300


THREAD_BOT_TURN_CAP = int(os.environ.get("OPENAB_THREAD_BOT_TURN_CAP", "16"))


def _bot_budget_path(ts: str) -> Path:
    d = ROOT / "state" / "bot_thread_budget"
    d.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", str(ts or "").split(".", 1)[0]) or "unknown"
    return d / f"{safe}.json"


def reset_thread_bot_turns(ts: str) -> None:
    if not ts:
        return
    try:
        p = _bot_budget_path(ts)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": ts, "n": 0, "human_at": time.time()}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def check_and_note_bot_thread_turn(ts: str, limit: int = 0) -> tuple[bool, int]:
    """Allow at most `limit` consecutive automated bot turns in a thread without a human turn."""
    cap = limit or THREAD_BOT_TURN_CAP
    if not ts or cap <= 0:
        return True, 0
    try:
        p = _bot_budget_path(ts)
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rec = {"ts": ts, "n": 0, "human_at": 0}
        n = int(rec.get("n") or 0) + 1
        if n > cap:
            return False, n - 1
        rec["n"] = n
        rec["at"] = time.time()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
        return True, n
    except OSError:
        return True, 0


def visible(text: str) -> str:
    """Message text without sender_context / mention markup."""
    text = CTX_RE.sub("", text or "")
    text = re.sub(r"<@U[A-Z0-9]+>", "", text)
    return " ".join(text.split())


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", visible(text).lower())


def similar(a: str, b: str) -> bool:
    import difflib
    x, y = _norm(a), _norm(b)
    return bool(x and y) and (x == y or difflib.SequenceMatcher(None, x, y).ratio() >= SIMILAR)


def summarize(text: str, limit: int = 28) -> str:
    body = visible(text)
    first = re.split(r"[。！？!?\n]", body, maxsplit=1)[0].strip(" ，,：:") or body
    return first[:limit] + ("…" if len(first) > limit else "")


def from_real_human(ctx: dict | None) -> bool:
    """True only for an actual human Slack user. Captain-bot Scheme B is NOT human."""
    if not ctx:
        return False
    if str(ctx.get("is_bot")).lower() in ("true", "1"):
        return False
    sid = str(ctx.get("sender_id") or "")
    return bool(sid) and sid not in bot_user_ids()


def is_human(ctx: dict) -> bool:
    if not ctx:
        return False
    # Scheme B: If sender is the captain of this thread delegating to another bot, treat as authorized human/caller
    sid = str(ctx.get("sender_id") or "")
    if sid:
        ts = thread_ts(ctx)
        try:
            import captains
            cap = captains.captain(ts)
            if cap and cap.get("user_id") == sid:
                # Bot receipts/progress chatter must not be treated as human delegation
                if is_receipt(LAST_TEXT):
                    return False
                return True
        except Exception:
            pass
    if str(ctx.get("is_bot")).lower() in ("true", "1"):
        return False
    return bool(sid) and sid not in bot_user_ids()


def _is_captain(ts: str) -> bool:
    try:
        import captains
        return captains.is_me(ts)
    except Exception:
        return False


def _team_ack_status(ts: str, msg_ts: str = "") -> dict:
    """Live BC status for phase-aware acks (stop lying '先拆' after split already posted)."""
    out = {"phase": "", "n_break": 0, "n_sup": 0, "n_inc": 0, "link": ""}
    try:
        import backchannel as _bc
        entry = None
        if msg_ts:
            entry = _bc.find_active_field(ts, "分工", task_msg_ts=msg_ts) or _bc.find_active_field(ts, "辩论", task_msg_ts=msg_ts)
        if not entry:
            cand = _bc.find_active_field(ts, "分工") or _bc.find_active_field(ts, "辩论")
            if cand:
                at = str(cand.get("at") or "")
                age = 9999
                try:
                    age = time.time() - time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    age = 9999
                if age < 120:
                    entry = cand
        if entry:
            out["phase"] = str(entry.get("phase") or _bc.phase_of(ts) or "")
            out["n_break"] = len(entry.get("breakdown") or [])
            out["n_sup"] = len(entry.get("supplements") or [])
            out["n_inc"] = len(entry.get("inclusions") or [])
            out["link"] = str(entry.get("link") or "")
    except Exception:
        pass
    return out


def ack_text(ctx: dict, text: str, captain: bool, dup: bool = False, queued: bool = False, fresh_bc: dict | None = None) -> str:
    who = f"<@{ctx.get('sender_id')}> " if ctx.get("sender_id") else ""
    flag = "🇨🇳 " if captain else ""
    if dup:
        return f"{flag}{who}{DUP_ACK}"
    ts = thread_ts(ctx) if ctx else ""
    msg_ts = str(_ts((ctx or {}).get("message_id") or (ctx or {}).get("timestamp") or (ctx or {}).get("msg_ts")) or "")
    sender_id_top = str((ctx or {}).get("sender_id") or "")
    is_bot_top = (ctx or {}).get("is_bot") is True or (sender_id_top in bot_user_ids() if "bot_user_ids" in globals() else False)
    bc_link_ask = bool(_BC_ASK_RE.search(text or ""))
    progress_ask = bool(_PROGRESS_ASK_RE.search(text or ""))
    # 1. Human explicitly asking for #bot-backchannel thread / team process MUST get real BC links immediately!
    if bc_link_ask and not is_bot_top and (captain or not re.search(r"队长|组长|全局|团队|所有人|@all|@here|@channel", visible(text or ""), re.I)):
        bc_block = format_backchannel_links_for_human(
            ts, ensure_open_if_captain=captain, channel=channel_id(ctx), user_text=text or "",
        )
        if bc_block:
            extra = ""
            if progress_ask and "fast_progress_report" in globals():
                try:
                    rep = fast_progress_report(ts, bot_name="")
                    if rep and len(rep.strip()) > 30:
                        extra = f"\n\n{rep}"
                except Exception:
                    pass
            return f"{flag}{who}*📌 #bot-backchannel 团队协作消息串：*\n{bc_block}{extra}"

    # 2. Progress / status question: ALWAYS answer directly from live台账 + attach active BC link!
    if progress_ask:
        if is_bot_top:
            return ""
        if not captain and re.search(r"队长|组长|全局|团队|所有人|@all|@here|@channel", visible(text or ""), re.I):
            return ""
        bc_tail = ""
        try:
            bc_block = format_backchannel_links_for_human(ts, ensure_open_if_captain=False)
            if bc_block:
                bc_tail = f"\n\n*📌 #bot-backchannel 团队协作消息串：*\n{bc_block}"
        except Exception:
            pass
        try:
            bot_name = ""
            rid = str(ctx.get("receiver_id") or "")
            if rid:
                try:
                    import captains
                    for b in captains.bots():
                        if b.get("bot_id") == rid:
                            bot_name = b.get("name") or ""
                            break
                except Exception:
                    pass
            if "fast_progress_report" in globals():
                rep = fast_progress_report(ts, bot_name=bot_name)
                if rep and len(rep.strip()) > 30:
                    out = f"{who}{rep}" if not rep.startswith(who) else rep
                    return out + (bc_tail if not _body_has_bc_link(out) else "")
        except Exception as exc:
            log(f"ack_text progress_ask error: {exc!r}")
        if captain:
            return f"{flag}{who}当前全局任务仍在紧密推进中。各项实测证据与台账核实中。{bc_tail}"
        return f"{flag}{who}本成员当前正在执行中。各项实测证据收集中。{bc_tail}"

    try:
        import debate_mode as _dm
        team_ask = bool(_dm.authorizes(text or ""))
    except Exception:
        team_ask = bool(re.search(
            r"联合.*团队|请.*团队.*(?:解决|处理|做)|开启辩论|开始辩论|你们团队一起",
            text or "",
        ))
    # 团队/辩论：未拆分前成员不要回「正在处理」冒充开工
    try:
        # 人类指令绝对不催人类交作业（管理员最高指示·人类不是Bot组员）
        sender_id = str(ctx.get("sender_id") or "")
        is_bot = ctx.get("is_bot") is True or (sender_id in bot_user_ids() if "bot_user_ids" in globals() else False)
        if team_ask and not captain and is_bot:
            st = _team_ack_status(ts, msg_ts=msg_ts)
            phase = st["phase"] or "awaiting_breakdown"
            if phase == "awaiting_breakdown":
                return (
                    f"{flag}{who}收到。拆分应已在协作串开场发出；若尚未看到请稍等数秒后按清单回复「补充：」或「没问题」。"
                )
            if phase == "awaiting_supplements":
                return (
                    f"{flag}{who}收到。请在协作串第一行 @ 队长，对照拆分写「补充：」或「没问题」。"
                )
            if phase == "finalized":
                return f"{flag}{who}收到。定稿已发出，请按定稿清单在协作串推进。"
        elif team_ask and not captain and not is_bot:
            bc_tail = ""
            try:
                bc_block = format_backchannel_links_for_human(ts)
                if bc_block:
                    bc_tail = f"\n{bc_block}"
            except Exception:
                pass
            return f"{flag}{who}收到管理员指令。成员已就位，协同队长推进中。{bc_tail}"
    except Exception:
        pass
    what = summarize(text)
    if queued:
        return (f"{flag}{who}{ACK_PREFIX}这条已同时交给模型，不等当前回合结束；"
                f"能先完成的会先回复。「{what}」。")
    # Captain team ask: MUST reflect real phase. Never repeat "下一步先拆" after split exists.
    if captain and team_ask:
        is_new_team_task = bool(re.search(
            r"你是队长|你当队长|你做队长|担任队长|来当队长|你是组长|"
            r"联合.*团队|开始帮我|帮我review|重新开始|新.*任务|当前你是队长|"
            r"组[层成]团队|带[领队].*团队|组织团队",
            text or ""
        ))
        if is_new_team_task:
            fresh_link = ""
            if isinstance(fresh_bc, dict):
                fresh_link = str(fresh_bc.get("link") or "")
            if not fresh_link and ctx:
                fresh_link = str(((ctx.get("_bc_entry") or {}).get("link")) or "")
            if fresh_link:
                return (
                    f"{flag}{who}{ACK_PREFIX}已接单并组织团队推进。技术拆解与对抗讨论正在专属协作串进行中。 🔗 <{fresh_link}|点击进入专属协作串>"
                )
            return (
                f"{flag}{who}{ACK_PREFIX}已接单。正在为本场任务在 #bot-backchannel 开辟专属协作串并组织拆解与对抗讨论，稍后向您汇报进度与专属链接。"
            )

        st = _team_ack_status(ts, msg_ts=msg_ts)
        phase = st["phase"]
        link = f" 🔗 <{st['link']}|点击进入专属协作串>" if st.get("link") else ""
        if phase == "finalized":
            return (
                f"{flag}{who}{ACK_PREFIX}本场方案已定稿，正在按清单执行。{link}"
            )
        if phase == "awaiting_supplements" or st["n_break"] >= 2:
            return (
                f"{flag}{who}{ACK_PREFIX}已接单并组织团队推进。技术拆解与对抗讨论正在专属协作串进行中。{link}"
            )
        if phase == "awaiting_breakdown":
            return (
                f"{flag}{who}{ACK_PREFIX}已接团队任务。正在专属协作串进行子任务拆解与讨论。{link}"
            )
        # no BC yet — first open
        return (
            f"{flag}{who}{ACK_PREFIX}已接团队任务。正在开辟专属协作串并即时拆分，稍后向您汇报进度与链接。"
        )
    return f"{flag}{who}{ACK_PREFIX}正在处理「{what}」。" if what else f"{flag}{who}{ACK_PREFIX}正在处理。"


def ack_key(ctx: dict) -> str:
    return f"{channel_id(ctx)}:{_ts(ctx.get('message_id'))}:{ctx.get('receiver_id') or ''}"


def claim_ack(key: str) -> bool:
    """True once per key (locked). Old keys (3 days) are dropped."""
    lock = ACKS.with_suffix(".json.lock")
    ACKS.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        now = time.time()
        data = {k: v for k, v in load_json(ACKS).items() if now - float(v or 0) < 3 * 86400}
        if key in data:
            return False
        data[key] = now
        tmp = ACKS.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, ACKS)
        return True



def release_ack(key: str) -> None:
    """Drop a claim when the Slack post did not succeed, so a later try can send it."""
    lock = ACKS.with_suffix(".json.lock")
    ACKS.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load_json(ACKS)
        if key not in data:
            return
        data.pop(key, None)
        tmp = ACKS.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, ACKS)


def request_bump(ts: str) -> None:
    try:
        d = ROOT / "state" / "progress"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"bump_{ts}").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def ack_human(token: str, ctx: dict, text: str, dup: bool = False, api=None, wait: bool = False,
              queued: bool = False, captain: bool | None = None, fresh_bc: dict | None = None) -> str:
    """Post the ack (background thread unless wait). Returns the text, or '' when skipped."""
    if WAKE_TURN or os.environ.get("OPENAB_DEBATE") or not from_real_human(ctx) or naming_text(text) or is_receipt(text):
        return ""
    
    # Never ack inside #bot-backchannel — that creates "请到 BC" spam in BC itself
    try:
        import backchannel as _bc
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
        if bc_ch and channel_id(ctx) == bc_ch:
            log("ack: skip on backchannel channel")
            return ""
    except Exception:
        pass

    channel, ts = channel_id(ctx), thread_ts(ctx)
    if not (token and channel and ts and _ts(ctx.get("message_id"))):
        return ""
    if not claim_ack(ack_key(ctx)):
        return ""
    try:  # 先记下本条里的点名，再决定旗子（管理员 2026-10-17：换队长后旧队长还在带旗）
        import captains
        captains.note_designation(
            ts, text, _ts(ctx.get("message_id")),
            receiver_id=str(ctx.get("receiver_id") or "") or None,
            channel=channel,
            token=token,
        )
    except Exception:
        pass
    effective_cap = _is_captain(ts) if captain is None else captain
    try:
        import debate_mode as _dm
        team_ask = bool(_dm.authorizes(text or ""))
    except Exception:
        team_ask = bool(re.search(
            r"联合.*团队|请.*团队.*(?:解决|处理|做)|开启辩论|开始辩论|你们团队一起",
            text or "",
        ))
    if effective_cap and team_ask and not fresh_bc:
        try:
            import backchannel as _bc
            m_ts = str(_ts(ctx.get("message_id")))
            existing = _bc.find_active_field(ts, "", task_msg_ts=m_ts)
            if existing:
                fresh_bc = existing
            else:
                title = re.sub(r"<@U[A-Z0-9]+>", " ", text or "")
                title = re.sub(r"\s+", " ", title).strip()[:60] or "团队任务"
                kind = "辩论" if ("辩论" in (text or "") or "审判" in (text or "")) else "分工"
                fresh_bc = _bc.ensure_open(
                    channel, ts, kind, title,
                    force_new=True, human_text=text or title,
                    instant_breakdown=True, task_msg_ts=m_ts
                )
            if ctx is not None:
                ctx["_bc_entry"] = fresh_bc
            if INCOMING_CTX is not None:
                INCOMING_CTX["_bc_entry"] = fresh_bc
        except Exception as exc:
            log(f"ack_human sync BC open failed: {exc!r}")

    raw_ack = ack_text(ctx, text, effective_cap, dup, queued, fresh_bc=fresh_bc)
    if not raw_ack or _is_marker(raw_ack):
        return ""
    msg = quiet_slack(raw_ack, ctx=ctx)
    if _is_marker(msg):
        return ""
    api = api or slack_api

    def run() -> None:
        r = api(token, "chat.postMessage", {"channel": channel, "thread_ts": ts, "text": msg, "unfurl_links": False})
        log(f"ack {ack_key(ctx)} ok={r.get('ok')} {r.get('error') or ''}".rstrip())
        if not r.get("ok"):
            release_ack(ack_key(ctx))
            return
        if not (_PROGRESS_ASK_RE.search(text or "") or _BC_ASK_RE.search(text or "")):
            request_bump(ts)

    if wait:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
    return msg


def _turn_path(ctx: dict):
    rid, ts = str(ctx.get("receiver_id") or ""), thread_ts(ctx)
    if not (rid and ts and re.match(r"^[A-Z0-9]+$", rid)):
        return None
    return TURNS / f"{rid}_{ts}.json"


def remember_turn(ctx: dict, text: str) -> None:
    p = _turn_path(ctx)
    if p is None:
        return
    try:
        TURNS.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"msg": _ts(ctx.get("message_id")), "text": visible(text)[:2000],
                                 "pid": os.getpid(), "started": time.time(), "ended": 0}, ensure_ascii=False),
                     encoding="utf-8")
    except OSError:
        pass


def finish_turn(ctx: dict) -> None:
    p = _turn_path(ctx)
    rec = load_json(p) if p else {}
    if rec and rec.get("pid") == os.getpid() and not rec.get("ended"):
        rec["ended"] = time.time()
        try:
            p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def duplicate_of(prev: dict, msg_ts: str, text: str, alive: bool) -> bool:
    """Pure: this message arrived while the previous turn (same bot, same thread) was running
    the same instruction -> merge it.

    管理员 2026-11-20：僵死 busy（pid 已死且无 ended）不得再合并；缺 ended 只能在 pid 仍存活时算进行中。
    """
    if not prev or not msg_ts or prev.get("msg") == msg_ts:
        return False
    try:
        arrived = float(msg_ts)
    except ValueError:
        return False
    if arrived <= float(prev.get("msg") or 0):
        return False
    ended = float(prev.get("ended") or 0)
    if ended > 0:
        # Finished turn: only merge if this msg arrived before that finish.
        running_then = arrived <= ended
    else:
        # No ended stamp: require a live pid. Dead pid + no ended = stale marker, never merge.
        running_then = bool(alive)
    if not running_then:
        return False
    if arrived < float(prev.get("started") or 0) - 60:
        return False
    return similar(prev.get("text") or "", text)


def merge_duplicate(bot: str, token_file: str, raw_prompt: str) -> bool:
    """Adapters call this beside already_answered(): True -> answer with DUP_MARKER, do not run."""
    try:
        ctx = sender_context(raw_prompt)
        if not is_human(ctx):
            return False
        # 管理员 2026-11-20：团队/辩论/联合协作指令禁止合并吞掉；必须进队长回合开 BC 并回链。
        raw = LAST_TEXT or ""
        if re.search(
            r"团队|辩论|分工|联合|协作|审判|拓宽思路|帮我寻找|一起解决|你们团队",
            raw,
        ):
            log(f"{bot}: refuse merge for team/debate ask")
            return False
        p = _turn_path(ctx)
        prev = load_json(p) if p else {}
        pid = int(prev.get("pid") or 0)
        alive = pid > 0 and pid != os.getpid() and Path(f"/proc/{pid}").exists() and not prev.get("ended")
        if not duplicate_of(prev, _ts(ctx.get("message_id")), LAST_TEXT, alive):
            return False
        log(f"{bot}: merged duplicate {ack_key(ctx)} into {prev.get('msg')}")
        ack_human(bot_token(token_file), ctx, LAST_TEXT, dup=True)
        mark_answered(bot, message_ids(raw_prompt))
        return True
    except Exception as exc:  # never block a turn
        log(f"merge check failed: {exc!r}")
        return False


# ---------- addressing: every @-ed bot answers a human message (bin/addressing.py) ----------

def addressed_to(ctx: dict, text: str) -> bool:
    """Human turns always pass. OpenAB mentions-mode only delivers a turn to a
    bot that was @-mentioned, then deletes that bot's own <@uid> from the text.
    Checking the leftover mentions used to drop the bot that was actually @-ed
    whenever the sentence also named another bot (管理员 2026-10-22)."""
    try:
        vis = visible(text)
        if is_receipt(vis) or is_receipt(text):
            return False
        ts_id = thread_ts(ctx) or os.environ.get("OPENAB_THREAD_TS") or ""
        if is_human(ctx) and ts_id:
            reset_thread_bot_turns(ts_id)
        if not is_human(ctx):
            sender = str(ctx.get("sender_id") or "")
            receiver = str(ctx.get("receiver_id") or "")
            if sender and receiver and sender == receiver:
                return False
            # Bot acknowledgements/progress chatter must not trigger another bot turn.
            # The structured group-call marker is the supported machine-to-bot dispatch.
            # 管理员 2026-10-19：派活必须 @ 回报——组员向队长汇报（✅ 完成 / ⚠️ 卡住 / 🔍 待审核）必须放行。
            vis = visible(text)
            # Progress-bar captain wake (from claude/antigravity) must start a turn, bounded by thread bot turn cap.
            if WAKE_TURN or WAKE_MARK in vis or WAKE_MARK in (text or ""):
                ok_b, _ = check_and_note_bot_thread_turn(ts_id)
                if not ok_b:
                    log(f"addressing: thread bot turn budget exceeded on wake ts={ts_id} cap={THREAD_BOT_TURN_CAP}")
                    return False
                return True
            if "〔分组呼叫" in vis:
                ok_b, _ = check_and_note_bot_thread_turn(ts_id)
                if not ok_b:
                    log(f"addressing: thread bot turn budget exceeded on group-call ts={ts_id} cap={THREAD_BOT_TURN_CAP}")
                    return False
                return True
            # Hollow bot↔bot 已阅/空确认 loops must die here (robot测试例 2026-11-15).
            sender = str(ctx.get("sender_id") or "")
            receiver = str(ctx.get("receiver_id") or "")
            ts = thread_ts(ctx) or os.environ.get("OPENAB_THREAD_TS") or ""
            empty = (
                is_receipt(text)
                or is_receipt(vis)
                or is_empty_confirm(text)
                or is_ledger_echo_confirm(text)
                or _looks_like_fake_completion(text)
            )
            if empty:
                if sender and receiver:
                    n = note_pingpong(ts, receiver, sender, empty=True)
                    log(f"addressing: skip empty/ledger-echo bot confirm n={n}")
                    # HARD 2026-11-23: ledger-echo trips after 1; other empties after 2
                    lim = 1 if (is_ledger_echo_confirm(text) or _looks_like_fake_completion(text)) else 2
                    if pingpong_tripped(ts, receiver, sender, limit=lim):
                        log("addressing: pingpong tripped — hard skip")
                else:
                    log("addressing: skip empty/ledger-echo bot confirm")
                return False
            # Already tripped on recent empties? still skip even if this one looks borderline.
            if sender and receiver and pingpong_tripped(ts, receiver, sender, limit=1):
                note_pingpong(ts, receiver, sender, empty=True)
                log("addressing: pingpong tripped on prior empties — skip")
                return False
            ok_b, _ = check_and_note_bot_thread_turn(ts or ts_id)
            if not ok_b:
                log(f"addressing: thread bot turn budget exceeded ts={ts or ts_id} cap={THREAD_BOT_TURN_CAP} -> hard skip")
                return False
            # Real substance resets the breaker and is allowed.
            if sender and receiver:
                note_pingpong(ts, receiver, sender, empty=False)
            return True
        return True
    except Exception as exc:  # never block a turn on a parsing bug
        log(f"addressing check failed: {exc!r}")
        return True


def not_addressed(bot: str, raw_prompt: str) -> bool:
    """Adapters call this beside already_answered(); True -> DUP_MARKER (deleted), no ack, no model."""
    # debate.py launches a private ACP turn with an internal review prompt, not a
    # Slack sender_context. It is already an authorized local dispatch; applying
    # Slack mention filtering here silently turns every debate reply into `·`.
    if os.environ.get("OPENAB_DEBATE") == "1":
        return False
    ctx = sender_context(raw_prompt)
    if addressed_to(ctx, LAST_TEXT):
        return False
    log(f"{bot}: sender/message is not an authorized human task or group call -> skip {message_ids(raw_prompt)}")
    try:
        mark_answered(bot, message_ids(raw_prompt))
    except OSError:
        pass
    return True


# ---------- thread naming（命名：xxx）: no model turn, ✅ reaction only ----------

def naming_text(text: str) -> str:
    try:
        import thread_index
        return thread_index.parse_name(visible(text) if "<sender_context>" in (text or "") else text)
    except Exception:
        return ""


def naming_only(bot: str, token_file: str, raw_prompt: str, api=None) -> bool:
    """A human message that only says「命名：新名字」: store the thread name, react ✅, skip the turn.
    Adapters call this beside already_answered(); True -> answer with DUP_MARKER (deleted), no model."""
    try:
        ctx = sender_context(raw_prompt)
        name = naming_text(LAST_TEXT)
        if not name or not is_human(ctx):
            return False
        import thread_index
        channel, ts, mid = channel_id(ctx), thread_ts(ctx), _ts(ctx.get("message_id"))
        if not (channel and ts):
            return False
        changed = thread_index.set_name(channel, ts, name, mid)
        (api or slack_api)(bot_token(token_file), "reactions.add",
                           {"channel": channel, "timestamp": mid, "name": "white_check_mark"})
        if changed:
            me = {"agy": "antigravity"}.get(bot, bot)
            thread_index.show_name(channel, ts, name, me, call=(lambda t, m, p, get=False: (api or slack_api)(t, m, p, get)))
        mark_answered(bot, message_ids(raw_prompt))
        log(f"{bot}: thread {ts} named {name!r} (no model turn)")
        return True
    except Exception as exc:  # never block a turn
        log(f"naming check failed: {exc!r}")
        return False


# ---------- side lane: a later human message runs beside the current turn ----------
# OpenAB will not send the next session/prompt until this one returns, and a second
# session/prompt on the same Cursor session cancels the first. So the running Turn
# starts the new message as its own process, posts that reply when it finishes, and
# side_skip makes the later OpenAB delivery a no-op.

SIDE_WAIT = int(os.environ.get("BOTS_SIDE_SEC", "600"))
# Hard cap 16 per Slack thread. Extra messages stay pending and start as a slot frees.
SIDE_SLOTS = max(1, min(16, int(os.environ.get("BOTS_SIDE_SLOTS", "16"))))


def _side_path(rid: str, ts: str) -> Path:
    return ROOT / "state" / "side" / f"{rid}_{ts}.json"


def _side_mutate(path: Path, fn):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(path.suffix + ".lock")
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        data = load_json(path)
        if not isinstance(data, dict):
            data = {}
        result = fn(data)
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return result


def offer_side(ctx: dict, text: str) -> bool:
    """Record a different human message so the busy turn can run it in parallel."""
    rid, ts, mid = str(ctx.get("receiver_id") or ""), thread_ts(ctx), _ts(ctx.get("message_id"))
    if not (rid and ts and mid and re.match(r"^[A-Z0-9]+$", rid)):
        return False
    body = (text or "").strip()
    if not body or not addressed_to(ctx, body):
        return False

    def add(data: dict):
        if mid in data:
            return False
        data[mid] = {
            "msg": mid,
            "text": body[:8000],
            "sender_id": str(ctx.get("sender_id") or ""),
            "channel": channel_id(ctx),
            "thread": ts,
            "receiver_id": rid,
            "status": "pending",
            "at": time.time(),
        }
        return True

    offered = bool(_side_mutate(_side_path(rid, ts), add))
    if offered:
        log(f"side offered receiver={rid} thread={ts} msg={mid} root={ROOT}")
    return offered


def claim_side(rid: str, ts: str) -> dict | None:
    """pending -> running. One item. None if this thread has nothing waiting."""
    if not (rid and ts):
        return None
    path = _side_path(rid, ts)
    if not path.exists():
        return None

    def take(data: dict):
        # Atomic per-(bot,thread) cap shared by the Turn pump and helper workers.
        if sum(1 for rec in data.values() if isinstance(rec, dict) and rec.get("status") == "running") >= SIDE_SLOTS:
            return None
        for mid, rec in data.items():
            if isinstance(rec, dict) and rec.get("status") == "pending":
                rec["status"] = "running"
                rec["started"] = time.time()
                return dict(rec)
        return None

    item = _side_mutate(path, take)
    if item:
        log(f"side claimed receiver={rid} thread={ts} msg={item.get('msg')} limit={SIDE_SLOTS}")
    return item


def _locate_side(mid: str):
    folder = ROOT / "state" / "side"
    if not folder.is_dir():
        return None
    for path in folder.glob("*.json"):
        data = load_json(path)
        rec = data.get(mid) if isinstance(data, dict) else None
        if isinstance(rec, dict):
            return path, rec
    return None


def finish_side(item: dict, status: str) -> None:
    mid = str((item or {}).get("msg") or "")
    rid, ts = str((item or {}).get("receiver_id") or ""), str((item or {}).get("thread") or "")
    if not (mid and rid and ts):
        return

    def put(data: dict):
        rec = data.get(mid)
        if isinstance(rec, dict):
            rec["status"] = status
            rec["ended"] = time.time()
        return None

    try:
        _side_mutate(_side_path(rid, ts), put)
    except OSError as exc:
        log(f"finish_side: {exc!r}")


def side_skip(ids: list[str]) -> bool:
    """True when a side lane already owns this Slack message, so the queued prompt must not run it again.

    pending is handed to the normal path (the long turn has ended and OpenAB is delivering it).
    running is waited out; done is skipped.
    """
    for mid in ids or []:
        found = _locate_side(mid)
        if not found:
            continue
        path, rec = found
        status = rec.get("status")
        if status == "done":
            log(f"side skip {mid}: already posted")
            return True
        if status == "pending":
            def steal(data: dict):
                row = data.get(mid)
                if isinstance(row, dict) and row.get("status") == "pending":
                    row["status"] = "main"
                    return True
                return False
            if _side_mutate(path, steal):
                return False
            found = _locate_side(mid)
            status = (found[1].get("status") if found else "") or ""
        if status == "running":
            started = float(rec.get("started") or 0)
            now = time.time()
            if started and (now - started) >= SIDE_WAIT:
                log(f"side {mid}: stale running ({now - started:.1f}s >= {SIDE_WAIT}s), marking failed")
                finish_side(rec, "failed")
                return False
            wait_cap = min(15, max(1, int(started + SIDE_WAIT - now))) if started else 15
            deadline = now + wait_cap
            while time.time() < deadline:
                time.sleep(1)
                again = _locate_side(mid)
                status = (again[1].get("status") if again else "") or ""
                if status == "done":
                    log(f"side skip {mid}: side reply posted")
                    return True
                if status in ("failed", "main", ""):
                    return False
            log(f"side {mid}: wait timeout ({wait_cap}s), fallback to main")
            return False
        if status == "failed":
            return False
    return False


def _bot_name(token_file: str) -> str:
    name = Path(token_file).name
    # Longer prefix first: chatgpt-codex-new must not collapse to "chatgpt".
    if name.startswith("chatgpt-codex-new"):
        return "chatgpt-codex-new"
    for key in ("agy", "claude", "chatgpt", "cursor", "workbuddy"):
        if name.startswith(key):
            return key
    return "cursor"


_NARR_RE = re.compile(r"^\s*(?:I(?:'ll| will| have| am|'m|'ve| need to| should)|Let me|Now,? I|Next,? I|Okay|OK|Alright)\b"
                      r"[^\n\u3002\uff01\uff1f]*?[.!?](?=\s|$)\s*", re.I)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def strip_narration(text: str) -> str:
    """Antigravity's `response` concatenates every assistant message of the turn, so English
    progress chatter ("I have launched the search command and will wait...") leaks in front of
    the real Chinese reply. Drop that preamble; never drop the reply itself."""
    orig = (text or "").strip()
    t = orig
    m = re.search(r"我是\s*[A-Za-z]", t)
    if m and m.start() > 0 and not _CJK_RE.search(t[:m.start()]):
        t = t[m.start():]
    else:
        while True:
            mm = _NARR_RE.match(t)
            if not mm:
                break
            t = t[mm.end():]
    t = t.strip()
    return t if t and _CJK_RE.search(t) else orig


def _extract_side_text(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            for key in ("response", "result", "text"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return strip_narration(val) if key == "response" else val.strip()
    texts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = obj.get("item") if isinstance(obj.get("item"), dict) else obj
        if isinstance(item, dict):
            val = item.get("text") or ""
            if isinstance(val, str) and val.strip():
                texts.append(val.strip())
    if texts:
        return texts[-1]
    return raw


def _side_argv(token_file: str, prompt_file: Path, prompt_text: str = "") -> list[str]:
    ws = str(ROOT / "workspace")
    home = Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu"))
    text = prompt_text if prompt_text and len(prompt_text) < 12000 else (
        f"只处理这个文件里后到的一条 Slack 消息，做完立刻给出完整回复。"
        f"不要等同一线程里另一条还在跑的任务，也不要停掉它。文件：{prompt_file}"
    )
    if token_file.startswith("agy"):
        return [str(home / ".local/bin/agy"), "-p", text, "--output-format", "json",
                "--model", "gemini-3.8-flash-high", "--print-timeout", "10m",
                "--mode", "accept-edits", "--dangerously-skip-permissions",
                "--disable-slash-commands", "--add-dir", ws]
    if token_file.startswith("claude"):
        return [str(home / ".local/bin/claude"), "--permission-mode", "bypassPermissions",
                "--dangerously-skip-permissions", "--output-format", "json",
                "--add-dir", ws, "-p", text]
    if token_file.startswith("chatgpt"):
        return [str(home / ".local/bin/codex"), "exec", "--json", "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox", "-C", ws, text]
    if token_file.startswith("workbuddy"):
        wb_bin = home / ".local/opt/WorkBuddy AI/resources/app.asar.unpacked/cli/bin/codebuddy"
        if not wb_bin.is_file():
            wb_bin = home / ".npm-global/bin/codebuddy-code"
        wb_model = os.environ.get("CODEBUDDY_MODEL") or "hy4flash-free"
        return [str(wb_bin), "--permission-mode", "bypassPermissions", "-y",
                "--output-format", "json", "--add-dir", ws, "--model", wb_model, "-p", text]
    return [str(home / ".local/bin/agent"), "-p", "--force", "--trust",
            "--workspace", ws, "--output-format", "text", text]


def run_side_model(token_file: str, item: dict) -> str:
    """One-shot model call that does not share the running turn's process."""
    folder = ROOT / "state" / "side" / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    prompt_file = folder / f"{item.get('receiver_id')}_{item.get('msg')}.md"
    ctx = {"channel_id": item.get("channel") or "", "thread_id": item.get("thread") or "",
           "receiver_id": item.get("receiver_id") or "", "message_id": item.get("msg") or "",
           "sender_id": item.get("sender_id") or "", "is_bot": False}
    rules = rules_block(str(item.get("thread") or ""), ROOT / "workspace", ctx)
    rules = slim_rules(rules, str(item.get("thread") or ""), new_session=True, with_core=True) if rules else ""
    body = (rules + "\n\n" if rules else "") + (
        "这是同一条 Slack 线程里后到的新消息。另一条任务可能还在跑。"
        "不要停掉它，也不要等它。只完成下面这一条，做完就给出完整回复。\n\n"
        + str(item.get("text") or "")
    )
    prompt_file.write_text(body, encoding="utf-8")
    bot = _bot_name(token_file)
    env = apply_proxy(os.environ.copy(), bot)
    env["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
    cg_pool = None
    cg_names: list[str] = []
    if token_file.startswith("agy"):
        # The bypass must obey the same ECS pull -> ticket preflight policy as the main route.
        # Unique module names avoid accidentally using another platform's `pool` module.
        import importlib.util
        def load_agy_part(name):
            spec = importlib.util.spec_from_file_location("side_agy_" + name, ROOT / "agy" / (name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        agy_pool = load_agy_part("pool")
        policy = load_agy_part("model_policy")
        agy_ar = load_agy_part("app_runtime")
        # Same App/Project/Session model as the main route: project = thread_ts, one slot per side message.
        thread = str(item.get("thread") or "side")
        lane = str(item.get("msg") or item.get("message_id") or "side")
        slot = agy_ar.allocate_session(thread, lane=lane)
        project = agy_ar.project_argv(thread) + ["--add-dir", agy_ar.project_workspace_dir(thread)]
        # Team rules are loaded from the project's GEMINI.md, so the side lane sends only the new message.
        if "【团队辩论合作】" not in str(item.get("text") or ""):
            agy_ar.sync_project_rules(thread, rules)
        side_body = (
            "你是 Slack 里的 Antigravity-" + (os.environ.get("BOTS_NAME_SUFFIX") or "leishen") + "。回复第一句写明这个名字。"
            f"当前线程 thread_ts={thread}。团队规则和本线程记忆在本项目目录的 GEMINI.md 里，按它执行。"
            "这是同一条 Slack 线程里后到的新消息。另一条任务可能还在跑。"
            "不要停掉它，也不要等它。只完成下面这一条，做完就给出完整回复。\n\n"
            + str(item.get("text") or "")
        )
        body2 = agy_ar.with_reuse_prefix(side_body, bool(slot.get("reused")))
        c = agy_pool.load_config()
        tried = []
        last_error = ""
        trace = "side:" + str(item.get("msg") or time.time())
        agy_pool.switch_event("selection-start", attempt_id=trace, lane="side", accounts=agy_pool.pool_snapshot(c))
        tkey = f"{item.get('channel') or 'nochan'}:{thread}"
        occ = agy_pool.occupied_skip_message(tkey, c)
        if occ and not list(agy_pool.pick(tkey, c)):
            raise RuntimeError(occ)
        cands = list(agy_pool.pick(tkey, c))
        for acct in cands:
            tried.append(acct)
            attempt = trace + ":" + str(len(tried))
            ok_lease, why_lease = agy_pool.acquire_lease(acct, tkey)
            if not ok_lease:
                log(f"side agy lease busy {acct}: {why_lease}")
                last_error = agy_pool.occupied_skip_message(tkey, c) or (
                    "Antigravity 健康账号占用中，本轮跳过；禁止连环 @。"
                )
                continue
            try:
                ready, why = agy_pool.prepare_account(acct, c, attempt_id=attempt)
                if not ready:
                    failure = "sync" if why.startswith("pull-failed") else "ticket"
                    if failure == "sync" or agy_pool.ticket_hard(why):
                        agy_pool.record(acct, failure, agy_pool.safe_error(why)[:150], c=c, set_current=False)
                    last_error = agy_pool.safe_error(why)[:200]
                    continue
                side_model = policy.choose(acct)
                argv = policy.set_model(_side_argv(token_file, prompt_file, body2), side_model)
                conv = slot.get("conversation_id") or ""
                argv = argv[:1] + (["--conversation", conv] if conv else []) + argv[1:] + project
                agy_pool.switch_event("model-call", acct, attempt_id=attempt, model=side_model, lane="side")
                env_acct = agy_pool.env_for(acct, dict(env), c)
                try:
                    agy_ar.ensure_account_sees_projects(env_acct.get("HOME") or agy_pool.home(acct, c))
                except Exception as exc:
                    log(f"side agy project link warn: {exc!r}")
                log(f"side agy acct={acct} home={env_acct.get('HOME')} project={slot['project']} "
                    f"slot={slot['session_key']} reused={slot['reused']} resume={bool(conv)}")
                proc = subprocess.run(argv, cwd=str(ROOT / "workspace"), env=env_acct,
                                      capture_output=True, text=True, timeout=SIDE_WAIT,
                                      start_new_session=True)
                raw = (proc.stdout or "").strip()
                if proc.returncode != 0 and not raw:
                    last_error = (proc.stderr or "side model failed")[-500:]
                    verdict = agy_pool.verdict(last_error)
                    if verdict in ("quota", "invalid"):
                        agy_pool.record(acct, verdict, last_error[:150], c=c)
                    continue
                try:
                    cid = (json.loads(raw) or {}).get("conversation_id") or ""
                    if cid:
                        agy_ar.bind_conversation(thread, slot["session_key"], cid)
                except (ValueError, AttributeError):
                    pass
                return _extract_side_text(raw)
            finally:
                try:
                    agy_pool.release_lease(acct, tkey)
                except Exception:
                    pass
        raise RuntimeError(
            last_error
            or agy_pool.occupied_skip_message(tkey, c)
            or agy_pool.unavailable_message(c, tried, 0)
        )
    elif token_file.startswith("claude"):
        try:
            settings = json.loads((Path(env["HOME"]) / ".claude" / "settings.json").read_text(encoding="utf-8"))
            for key, value in (settings.get("env") or {}).items():
                if value is not None:
                    env[str(key)] = str(value)
            sys.path.insert(0, str(ROOT / "claude"))
            import pool as claude_pool
            c = claude_pool.load_config()
            acct = claude_pool.pick(str(item.get("thread") or "side"), c)
            if acct and acct.get("key"):
                env["ANTHROPIC_AUTH_TOKEN"] = acct["key"]
                if acct.get("base_url"):
                    env["ANTHROPIC_BASE_URL"] = acct["base_url"]
        except Exception as exc:
            log(f"side claude pool env: {exc!r}")
    elif bot == "chatgpt-codex-new":
        # Implementation lives in chatgpt-codex-new/side_lane.py; keep this branch a one-line delegation.
        sys.path.insert(0, str(ROOT / "chatgpt-codex-new"))
        import side_lane as ccn_side
        return ccn_side.run(item, body, env, log=log, extract=_extract_side_text, side_wait=SIDE_WAIT)
    elif bot == "chatgpt":
        try:
            sys.path.insert(0, str(ROOT / "chatgpt"))
            import pool as cg_pool
            cg_pool.adopt_current_login()
            cfg = cg_pool.load_config()
            thread = str(item.get("thread") or "side")
            cg_names = cg_pool.pick(thread, cfg=cfg)
            if not cg_names and cfg.get("accounts"):
                raise RuntimeError("账号池中没有可用账号")
            if not cg_names:
                cg_names = [""]
        except Exception as exc:
            log(f"side chatgpt pool unavailable: {exc!r}")
            raise RuntimeError("ChatGPT 旁路无法读取本地 App 账号池") from exc
    elif _bot_name(token_file) == "cursor" and "CURSOR_AUTH_TOKEN" not in env:
        try:
            import sqlite3
            con = sqlite3.connect("file:/home/ubuntu/.config/Cursor/User/globalStorage/state.vscdb?mode=ro", uri=True)
            row = con.execute("select value from ItemTable where key='cursorAuth/accessToken'").fetchone()
            if row and row[0]:
                val = row[0].decode() if isinstance(row[0], bytes) else str(row[0])
                env["CURSOR_AUTH_TOKEN"] = val
        except Exception as exc:
            log(f"side cursor token: {exc!r}")
    elif bot == "workbuddy":
        import uuid
        real_home = Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu"))
        acct_name = ""
        try:
            cfg_p = ROOT / "bots" / "workbuddy" / "config.json"
            if cfg_p.exists():
                acct_name = str(json.loads(cfg_p.read_text(encoding="utf-8")).get("active") or "")
        except Exception:
            acct_name = ""
        env["CLIENT_INFO_MACHINE_ID"] = str(
            uuid.uuid5(uuid.NAMESPACE_DNS, f"openab-wb-device-{acct_name or 'default'}")
        )
        env.setdefault("CODEBUDDY_AUTO_UPDATE_THIRD_PARTY_MARKETPLACES", "0")
        env.setdefault("CODEBUDDY_MARKETPLACE_AUTO_UPDATE_INTERVAL_MS", "0")
        extras = [
            str(real_home / ".workbuddy-ai/binaries/node/versions/22.22.2/bin"),
            str(real_home / ".npm-global/bin"),
            str(real_home / ".local/node/bin"),
        ]
        pparts = [x for x in (env.get("PATH") or "").split(":") if x]
        for ex in reversed(extras):
            if ex not in pparts:
                pparts.insert(0, ex)
        env["PATH"] = ":".join(pparts)
        argv = _side_argv(token_file, prompt_file, body)
        proc = subprocess.run(
            argv, cwd=str(ROOT / "workspace"), env=env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=SIDE_WAIT, start_new_session=True,
        )
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 and not raw:
            raise RuntimeError((proc.stderr or "workbuddy side failed")[-500:])
        start, end = raw.find("["), raw.rfind("]")
        if start != -1 and end > start:
            try:
                arr = json.loads(raw[start:end + 1])
                if isinstance(arr, list):
                    for obj in reversed(arr):
                        if not isinstance(obj, dict):
                            continue
                        if obj.get("type") == "result":
                            if obj.get("is_error"):
                                raise RuntimeError(str(obj.get("result") or "workbuddy side failed")[:300])
                            res_txt = str(obj.get("result") or "").strip()
                            if res_txt:
                                return res_txt
                        if obj.get("role") == "assistant":
                            parts = [str(c.get("text")) for c in (obj.get("content") or []) if isinstance(c, dict) and c.get("text")]
                            if parts:
                                return "".join(parts).strip()
            except json.JSONDecodeError:
                pass
        return _extract_side_text(raw)
    if bot != "chatgpt":
        argv = _side_argv(token_file, prompt_file, body)
        proc = subprocess.run(argv, cwd=str(ROOT / "workspace"),
                              env=env, capture_output=True, text=True, timeout=SIDE_WAIT,
                              start_new_session=True)
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 and not raw:
            raise RuntimeError((proc.stderr or "side model failed")[-500:])
        return _extract_side_text(raw)

    # Match the normal ChatGPT route: use the local App account pool and rotate on
    # quota/auth/rate errors. One shared wall-clock budget covers every account.
    thread = str(item.get("thread") or "side")
    deadline = time.monotonic() + SIDE_WAIT
    last_error = ""
    per_acct_wait = min(90, max(30, SIDE_WAIT // max(1, min(len(cg_names), 4))))
    for name in cg_names:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        acct_timeout = min(remaining, per_acct_wait)
        run_env = dict(env)
        if name:
            try:
                cg_pool.pull_auth_from_server(name)
            except Exception as pull_exc:
                log(f"side chatgpt pull_auth {name}: {pull_exc!r}")
            run_env["CODEX_HOME"] = cg_pool.home(name)
            run_env["CHATGPT_ACCOUNT_NAME"] = name
        side_conv = cg_pool.conv_for(thread) if hasattr(cg_pool, "conv_for") else ""
        use_resume = bool(
            name and side_conv and hasattr(cg_pool, "has_rollout") and cg_pool.has_rollout(name, side_conv)
        )
        turn_lock = None
        try:
            if name and hasattr(cg_pool, "hold_turn"):
                turn_lock = cg_pool.hold_turn(name, timeout=acct_timeout)
            if use_resume:
                home_bin = Path(os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")) / ".local/bin/codex"
                cmd = [str(home_bin), "exec", "--json", "--skip-git-repo-check",
                       "--dangerously-bypass-approvals-and-sandbox", "-C", str(ROOT / "workspace"),
                       "resume", side_conv, "-"]
                proc = subprocess.run(cmd, cwd=str(ROOT / "workspace"), env=run_env, input=body,
                                      capture_output=True, text=True, timeout=acct_timeout,
                                      start_new_session=True)
            else:
                proc = subprocess.run(_side_argv(token_file, prompt_file, body), cwd=str(ROOT / "workspace"),
                                      env=run_env, capture_output=True, text=True, timeout=acct_timeout,
                                      start_new_session=True)
        except TimeoutError:
            log(f"side chatgpt acct={name} home busy with this thread, not switching account")
            last_error = "ChatGPT 旁路等待同一会话"
            continue
        except subprocess.TimeoutExpired:
            last_error = f"ChatGPT acct={name or 'default'} 处理超时"
            log(f"side chatgpt acct={name} timeout after {acct_timeout}s, trying next account")
            if name:
                cg_pool.record_error(name, "timeout")
            continue
        finally:
            if hasattr(cg_pool, "release_turn"):
                cg_pool.release_turn(turn_lock)
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 and not raw:
            last_error = (proc.stderr or "side model failed")[-1000:]
            # HARD 2026-10-27: PC push ChatGPT auth forbidden (ECS sole RT writer)
            verdict = cg_pool.verdict(last_error) if name else ""
            if name and verdict in ("quota", "invalid", "rate"):
                cg_pool.record_error(name, last_error)
                log(f"side chatgpt acct={name} {verdict}, trying next account")
                continue
            log(f"side chatgpt acct={name} error (rc={proc.returncode}): {last_error[:200]}, trying next")
            continue
        result = _extract_side_text(raw)
        if not result:
            log(f"side chatgpt acct={name} empty text, trying next account")
            continue
        if name:
            cg_pool.record_ok(name, thread)
            # HARD 2026-10-27: PC push ChatGPT auth forbidden (ECS sole RT writer)
        return result
    raise RuntimeError(last_error or "ChatGPT 账号池没有可用账号")



_CALL_RE = re.compile(r"呼叫.{0,40}(所有成员|所有人|全员|全体|团队成员|每个成员|各位成员)")


def wants_thread_call(raw: str) -> bool:
    """呼叫由队长的回复完成，不再用正则提前代发。"""
    return False
    if os.environ.get("OPENAB_DEBATE") == "1":
        return False
    ctx = sender_context(raw)
    if str(ctx.get("is_bot")).lower() in ("true", "1"):
        return False
    return bool(_CALL_RE.search(visible(LAST_TEXT)))

def member_task(text: str) -> str:
    """Drop 「你是队长，去呼叫」and keep the work each member should actually do."""
    t = " ".join((text or "").split())
    picked = re.search(r"((?:每个人|各自|只回复一句).+)", t)
    if picked:
        task = re.split(r"\*发送工具\*|发送工具", picked.group(1))[0]
        return task.strip(" ，,。*")
    parts = re.split(r"(?:，|,)\s*然后|然后", t, maxsplit=1)
    if len(parts) == 2 and _CALL_RE.search(parts[0]):
        task = re.sub(r"[，,]?\s*请开始\s*$", "", parts[1]).strip(" ，,。")
        if task:
            return task
    task = re.sub(r"^你是队长[。.]?\s*", "", t)
    task = re.sub(r"^请呼叫[^。]{0,40}[。.]?\s*", "", task)
    return task.strip(" ，,。") or t

def format_side_post(question: str, answer: str) -> str:
    q = " ".join((question or "").split())
    if len(q) > 300:
        q = q[:300] + "…"
    body = (answer or "").strip() or "（没有文字回复）"
    return f"旁路\n问题：{q or '（空）'}\n回答：{body}"


def format_call_post(name: str, question: str, result: str) -> str:
    q = " ".join((question or "").split())
    if len(q) > 300:
        q = q[:300] + "…"
    body = (result or "").strip() or "（没有文字回复）"
    return f"呼叫\n对象：{name}\n问题：{q or '（空）'}\n结果：{body}"


def _thread_call_targets(token: str, channel: str, ts: str, self_uid: str) -> list[tuple[str, str]]:
    """(display, debate name) for bots that already appeared in this thread, excluding self."""
    alias = {"agy": "antigravity", "codex": "chatgpt", "gemini": "geminiweb", "grok": "grokbot"}
    data = slack_api(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 200}, get=True)
    uids: list[str] = []

    def add(uid: str) -> None:
        if uid and uid not in uids:
            uids.append(uid)

    for msg in data.get("messages") or []:
        add(str(msg.get("user") or ""))
        for uid in re.findall(r"<@(U[A-Z0-9]+)>", str(msg.get("text") or "")):
            add(uid)
    by_uid = {}
    try:
        for row in json.loads((ROOT / "bots.json").read_text(encoding="utf-8")):
            if row.get("bot_id"):
                by_uid[str(row["bot_id"])] = row
    except (OSError, ValueError):
        pass
    uid_to_name = {v: k for k, v in load_json(ROOT / "state" / "bot_ids.json").items()}
    out = []
    seen = set()
    for uid in uids:
        if uid == self_uid:
            continue
        row = by_uid.get(uid) or {}
        debate = alias.get(str(row.get("name") or ""), str(row.get("name") or ""))
        if not debate:
            debate = alias.get(uid_to_name.get(uid, ""), uid_to_name.get(uid, ""))
        if not debate or debate in seen:
            continue
        seen.add(debate)
        out.append((str(row.get("display") or debate), debate))
    return out


def known_bots() -> dict[str, str]:
    """uid -> name. Union every home so a captain on any tree calls the same people."""
    known: dict[str, str] = {}
    paths = [
        ROOT / "state" / "bot_ids.json",
        Path("/home/ubuntu/ai-group-chat/state/bot_ids.json"),
        Path("/home/ubuntu/ai-group-chat/state/bot_ids.json"),
        Path("/data/home/ubuntu/openab-bots/state/bot_ids.json"),
    ]
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, uid in data.items():
            uid = str(uid or "")
            if uid and uid not in known:
                known[uid] = str(name)
    return known

def serve_thread_call(token_file: str, raw: str, token: str = "") -> str | None:
    """@ every other bot already in this Slack thread. Their own adapters reply in the thread.

    This does not run debate.py. A local ACP call never shows up as that bot speaking in Slack.
    """
    if not wants_thread_call(raw):
        return None
    ctx = sender_context(raw)
    token = token or bot_token(token_file)
    channel, ts = channel_id(ctx), thread_ts(ctx)
    if not (token and channel and ts):
        return "呼叫失败：缺少频道或消息串。"
    self_uid = str(ctx.get("receiver_id") or "")
    known = known_bots()
    data = slack_api(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 200}, get=True)
    order: list[tuple[str, str]] = []
    seen: set[str] = set()
    for msg in data.get("messages") or []:
        # Authors only. Text mentions include quoted ids and Slack 发送工具, not members.
        cands = [str(msg.get("user") or "")]
        for uid in cands:
            if not uid or uid == self_uid or uid in seen or uid not in known:
                continue
            seen.add(uid)
            order.append((uid, known[uid]))
    if not order:
        return "呼叫失败：这条消息串里没有其他 bot。"
    task = member_task(visible(LAST_TEXT))
    task = "〔分组呼叫〕你不是队长。不要呼叫别人。只在本线程用一句中文回复下面这件事。\n" + task
    mentions = " ".join(f"<@{uid}>" for uid, _name in order)
    names = "、".join(name for _uid, name in order)
    return f"{mentions}\n{task}\n\n已在本线程呼叫 {len(order)} 人：{names}。他们会各自回复。"

def relay_call(token: str, channel: str, thread: str, self_uid: str, sender: str, text: str, from_bot: bool = False) -> str | None:
    """Same captain call for relays that do not receive an OpenAB sender_context block."""
    raw = "<sender_context>\n" + json.dumps({
        "schema": "openab.sender.v1",
        "channel_id": channel,
        "thread_ts": thread,
        "receiver_id": self_uid,
        "sender_id": sender,
        "is_bot": bool(from_bot),
    }, ensure_ascii=False) + "\n</sender_context>\n" + (text or "")
    return serve_thread_call("", raw, token=token)

def _gate_text_for_bc_channel(channel: str, ts: str, text: str) -> str | None:
    """If posting into #bot-backchannel, enforce @ + noise + phase gates.
    Returns text to post, or None to swallow."""
    try:
        import backchannel as _bc
        import captains
        bc_ch = str((_bc.load() or {}).get("channel_id") or "")
        if not bc_ch or channel != bc_ch:
            return text
        origin = _bc.resolve_human_origin(ts)
        is_cap = False
        try:
            is_cap = captains.is_me(origin)
        except Exception:
            is_cap = False
        cap_uid = ""
        try:
            rec = captains.designated(origin) or {}
            cap_name = str(rec.get("name") or "")
            cap_uid = str(rec.get("user_id") or (captains.bot_ids() or {}).get(cap_name) or "")
        except Exception:
            cap_uid = ""
        body = normalize_outbound_mentions(text or "")
        if _is_no_reply(body) or is_status_report(body) or is_empty_confirm(body) or is_receipt(body):
            log("bc-gate: swallow status/receipt/NO_REPLY noise in BC channel")
            return None
        # 无 ctx：caller 优先，但禁止 @ 已换下的前队长
        caller = reply_caller_uid(None)
        try:
            target = captains.bc_at_target(origin or ts, caller) or cap_uid
        except Exception:
            target = caller or cap_uid
        try:
            body = captains.rewrite_superseded_at(body, origin or ts)
        except Exception:
            pass
        body = _bc.ensure_at_prefix(body, target) if target else body
        gate = _bc.gate_bc_post(ts, body, is_captain=is_cap, captain_uid=cap_uid)
        if not gate.get("ok"):
            if gate.get("error") == "missing_at_mention" and target:
                body = _bc.ensure_at_prefix(body, target)
                gate = {"ok": True, "phase": gate.get("phase"), "action": gate.get("action")}
                log("bc-gate: auto-fixed missing @ → caller")
            elif gate.get("error") == "bc_noise_forbidden":
                log("bc-gate: swallow noise")
                return None
            else:
                log(f"bc-gate: block err={gate.get('error')} hint={gate.get('hint')}")
                return None
        act = gate.get("action") or ""
        try:
            if act == "accept_as_breakdown":
                _bc.post_breakdown(ts, body, bot=captains.my_name())
                return None  # already posted via post_breakdown
            if act == "record_supplement":
                _bc.record_supplement(ts, body, by=captains.my_name())
            elif act == "record_inclusion":
                _bc.record_inclusion(ts, body, by=captains.my_name())
            elif act == "record_inclusion_and_finalize":
                _bc.record_inclusion(ts, body, by=captains.my_name())
                _bc.mark_finalized(ts, body)
            elif act == "mark_finalized":
                _bc.mark_finalized(ts, body)
        except Exception as exc:
            log(f"bc-gate action failed: {exc!r}")
        return body
    except Exception as exc:
        log(f"bc-gate failed open: {exc!r}")
        return text


def post_side_reply(token: str, channel: str, ts: str, text: str, sender_id: str = "") -> bool:
    side_ctx = {
        "sender_id": sender_id or "",
        "channel_id": channel or "",
        "thread_id": ts or "",
    }
    text = normalize_outbound_mentions(text)
    if is_system_status_reply(text):
        # Strip accidental bot @ to break ping-pong
        text = re.sub(r"<@U[A-Z0-9]+>\s*", "", text).strip()
    text = quiet_slack(text, ctx=side_ctx)
    if not text or _is_marker(text):
        return False
    if _ctx_is_backchannel(side_ctx):
        text = normalize_outbound_mentions(text)
    try:
        import slack_format
        text = slack_format.normalize(text)
    except Exception:
        pass
    if not text or _is_marker(text):
        return False
    if not (token and channel and ts):
        return False
    gated = _gate_text_for_bc_channel(channel, ts, text)
    if gated is None:
        return True  # swallowed by gate (or already posted)
    text = gated
    # Ensure Slack chat.postMessage text-only mode renders links, headings, bold, and linebreaks cleanly
    text = re.sub(r"\[([^\]]+)\]\(<?([^>)]+)>?\)", r"<\2|\1>", text)
    text = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"*\1*", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"*\1*", text)
    text = re.sub(r"(?i)&lt;br\s*/?&gt;|<br\s*/?>", "\n", text)
    # BC replies must resolve BC ts → human origin then wear/strip 🇨🇳 correctly.
    try:
        import captains
        text = captains.flag(text, ts)
    except Exception:
        pass
    body = slack_api(token, "chat.postMessage", {"channel": channel, "thread_ts": ts, "text": text, "unfurl_links": False})
    if not body.get("ok"):
        log(f"side post failed: {body.get('error')}")
    return bool(body.get("ok"))



def append_thread_memory(ts: str, role: str, text: str) -> None:
    """Append one line to this thread's shared memory. Side lanes and the main turn read it."""
    body = (text or "").strip()
    if not ts or not body:
        return
    path = ROOT / "workspace" / f"THREAD_{str(ts).split('.', 1)[0]}_MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(path.suffix + ".lock")
    block = f"\n\n[{role}] {body}\n"
    with open(lock, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with open(path, "a", encoding="utf-8") as out:
            out.write(block)


_TICKET_BUSY_RE = re.compile(
    r"正在切换账号|当前账号还有其他任务在跑|请稍后在本线程再\s*@|ticket_in_use|active ticket busy",
    re.I,
)
_SIDE_STATUS_DEDUP = {}


def _side_status_once(thread: str, text: str) -> str | None:
    """Post the same occupancy/unavailable status at most once per thread per 10 minutes."""
    key = f"{thread}:{(text or '')[:80]}"
    now = time.time()
    prev = _SIDE_STATUS_DEDUP.get(key) or 0
    if now - prev < 600:
        return None
    _SIDE_STATUS_DEDUP[key] = now
    # prune
    if len(_SIDE_STATUS_DEDUP) > 500:
        for k, v in list(_SIDE_STATUS_DEDUP.items()):
            if now - v > 1800:
                _SIDE_STATUS_DEDUP.pop(k, None)
    return text



def fast_progress_report(ts: str, bot_name: str = "") -> str:
    """Instant, factual 3-part progress report read directly from local files.
    Accurately reflects whether the reporting entity is the Captain or a Member.
    """
    p_path = ROOT / "workspace" / f"PROGRESS_{ts}.json"
    plan = load_json(p_path) if p_path.exists() else {}
    st_path = ROOT / "state" / "progress" / f"{ts}.json"
    st = load_json(st_path) if st_path.exists() else {}
    act_path = ROOT / "state" / "progress" / f"activity_{ts}.json"
    act = load_json(act_path) if act_path.exists() else {}

    is_cap = False
    try:
        import captains
        if bot_name:
            is_cap = captains.is_me(ts, me=bot_name)
        else:
            is_cap = True
    except Exception:
        is_cap = True

    steps = plan.get("steps") or []
    done_steps = [s["name"] for s in steps if isinstance(s, dict) and str(s.get("status", "")).strip().lower() in ("done", "完成", "ok", "✅")]
    doing_steps = [s["name"] for s in steps if isinstance(s, dict) and str(s.get("status", "")).strip().lower() in ("doing", "进行中")]
    todo_steps = [s["name"] for s in steps if isinstance(s, dict) and str(s.get("status", "")).strip().lower() in ("todo", "未开始")]

    events = [e.get("text", "") for e in act.get("events", []) if isinstance(e, dict) and e.get("text")][-3:]

    lines = []
    plan_closed = bool(plan.get("closed")) or (bool(steps) and len(done_steps) == len(steps) and not doing_steps and not todo_steps)
    if is_cap:
        lines.append("【队长汇报】管理员，当前全局进度汇报如下：\n")
        if done_steps:
            lines.append("*✅ 已完成：*")
            for d in done_steps:
                lines.append(f"• {d}")
        else:
            lines.append("*✅ 已完成：* 暂无核验完成项")

        lines.append("\n*⏳ 进行中 / 待完成：*")
        if plan_closed and not doing_steps and not todo_steps:
            lines.append("• 无未完成项（本轮任务已结案）")
        elif doing_steps:
            lines.append(f"• 当前正在：*{doing_steps[0]}*")
        elif not done_steps and not todo_steps:
            lines.append("• 正在分析当前任务与制定方案中")
        if todo_steps:
            for t in todo_steps[:4]:
                lines.append(f"• 待推进：{t}")
    else:
        b_key = bot_name.lower().replace("-", "")
        aliases = [b_key]
        if "codex" in b_key:
            aliases.extend(["codex", "chatgpt"])
        elif "chatgpt" in b_key:
            aliases.extend(["chatgpt", "gpt"])
        elif "cursor" in b_key:
            aliases.extend(["cursor"])
        elif "claude" in b_key:
            aliases.extend(["claude"])
        elif "antigravity" in b_key:
            aliases.extend(["antigravity", "agy"])

        display_name = bot_name.capitalize() if bot_name else "组员"
        lines.append(f"【{display_name} 组员汇报】管理员，本成员当前进展与团队状态如下：\n")
        my_steps = [
            s for s in steps
            if isinstance(s, dict) and any(a in str(s.get("name", "")).lower() for a in aliases)
        ]
        if my_steps:
            lines.append("*🎯 本成员负责子任务：*")
            for s in my_steps:
                st_val = str(s.get("status", "")).strip().lower()
                tag = "✅ 已完成" if st_val in ("done", "完成", "ok", "✅") else ("⏳ 正在推进" if st_val in ("doing", "进行中") else "📋 待排期")
                s_name = s.get("name", "")
                lines.append(f"• {s_name} —— *{tag}*")
        else:
            lines.append("*🎯 本成员状态：* 协同执行中（就绪待命/协同主路推进）")

        lines.append("\n*📋 团队整体当前状态：*")
        if doing_steps:
            lines.append(f"• 团队正在推进：*{doing_steps[0]}*")
        lines.append(f"• 整体已完成：{len(done_steps)}/{len(steps)} 项核验")

    try:
        import backchannel as _bc
        entries = list((_bc.load().get("threads") or {}).get(ts) or [])
        fin = [e for e in entries if e.get("phase") == "finalized" and e.get("link")]
        if fin:
            lines.append("\n*📎 已定稿协作串：*")
            for e in fin[-2:]:
                lines.append(f"• <{e['link']}|#{e.get('thread_ts')} ({e.get('kind', '协作')})>")
    except Exception:
        pass

    if events:
        lines.append("\n*🔄 最近动态：*")
        for ev in events:
            lines.append(f"• {ev}")

    clock = time.strftime("%H:%M:%S")
    lines.append(f"\n_💓 数据快照时间 {clock}_（实时状态以进度条为准）")
    return "\n".join(lines)

def deliver_side(token_file: str, token: str, item: dict) -> None:
    question = str(item.get("text") or "")
    is_ask = bool(re.search(r"进度|进展|到哪|第几|多少了|百分|progress|status|汇报", question, re.I))
    b_name = _bot_name(token_file)
    th = str(item.get("thread") or "")
    if is_ask:
        sid = str(item.get("sender_id") or "")
        from_bot = bool(item.get("is_bot")) or (sid in bot_user_ids())
        is_cap_side = True
        try:
            import captains
            is_cap_side = captains.is_me(th, me=b_name) if b_name else True
        except Exception:
            pass
        if from_bot or (not is_cap_side and re.search(r"队长|组长|全局|团队|所有人|@all|@here|@channel", visible(question), re.I)):
            finish_side(item, "done")
            log(f"deliver_side: suppress non-captain/bot progress report {item.get('msg')} bot={b_name}")
            return
        reply = fast_progress_report(th, bot_name=b_name)
        shown = reply
        log(f"deliver_side: fast-path progress report for {item.get('msg')} bot={b_name}")
    else:
        try:
            reply = (run_side_model(token_file, item) or "").strip() or "（没有文字回复）"
        except Exception as exc:
            log(f"deliver_side error {item.get('msg')}: {exc!r}")
            err = str(exc)
            if _TICKET_BUSY_RE.search(err) or "占用中" in err or "不抢占" in err:
                reply = (
                    "Antigravity 健康账号占用中（不抢占），本轮旁路跳过。"
                    "禁止连环 @ 催切号。"
                )
            else:
                reply = f"出错：{exc}"
    # Never invite re-@ on status; never re-post the same status spam
    if is_system_status_reply(reply) or _TICKET_BUSY_RE.search(reply or ""):
        once = _side_status_once(str(item.get("thread") or ""), reply)
        if once is None:
            finish_side(item, "done")
            log(f"side status dedup skip {item.get('msg')}")
            return
        reply = once
        shown = reply  # plain status, not "旁路/问题/回答" wrapper that looks like task progress
    elif not is_ask:
        shown = format_side_post(question, reply)
    if not post_side_reply(token, str(item.get("channel") or ""), str(item.get("thread") or ""), shown,
                           sender_id=str(item.get("sender_id") or "")):
        finish_side(item, "failed")
        return
    try:
        mark_answered(_bot_name(token_file), [str(item.get("msg") or "")])
    except OSError:
        pass
    if not str(reply).startswith("出错："):
        try:
            append_thread_memory(str(item.get("thread") or ""), "用户", question[:4000])
            append_thread_memory(str(item.get("thread") or ""), "旁路", reply[:4000])
        except Exception as exc:
            log(f"side memory: {exc!r}")
    finish_side(item, "done")
    log(f"side posted {item.get('msg')} ahead of the running turn")

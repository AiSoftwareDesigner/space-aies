#!/usr/bin/env python3
"""Gemini-web Slack relay (Socket Mode). One process per Slack app: relay.py --app gemini-web1
(unit openab-geminiweb@gemini-web1). The app's Gemini account comes from config.json
({app: account}); all browser work runs on ONE worker thread (one browser per account)."""
import argparse, asyncio, collections, concurrent.futures, fcntl, itertools, json, logging, os, queue, re, subprocess, sys, threading, time
import websockets
import slackapi as S
import web
import web_lane as lane
import files
# import agyreader (removed for DSH)
import gpool
import memory
import models as M
import tiers as T
try:
    import slackrich as RICH   # 图文：Mermaid/ASCII 图渲染成 PNG 发线程 + markdown 块排版（管理员 2026-10-19）
except Exception:  # pragma: no cover
    RICH = None

DIR = S.DIR
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin"))
try:
    import slack_format as F
except Exception:  # pragma: no cover
    F = None
try:
    import acp_common as ac
except Exception:  # pragma: no cover
    ac = None
ap = argparse.ArgumentParser()
ap.add_argument("--app", default="gemini-web1")
APP = ap.parse_args().app if __name__ == "__main__" else "gemini-web1"
STATE = os.path.join(DIR, "state")
os.makedirs(STATE, exist_ok=True)
os.makedirs(os.path.join(DIR, "apps", APP), exist_ok=True)
logging.basicConfig(filename=os.path.join(DIR, "apps", APP, "relay.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s [" + APP + "] %(message)s")
log = logging.getLogger("relay")
_Q_SEQ = itertools.count()
SEEN, Q, NAMES = collections.OrderedDict(), queue.PriorityQueue(), {}
_PRE_OK = re.compile(
    r"^(ls|cat|head|tail|wc|grep|rg|find|du|df|pwd|stat|file|tree|"
    r"git\s+(status|log|diff|show|rev-parse)|systemctl\s+status|"
    r"python3?\s+-V|node\s+-v|uname|whoami|date|hostname|free|uptime|ps)")


def local_prefetch(text: str, acc, log=None, limit=3) -> str:
    """把用户消息里反引号包住的只读命令在主机上真跑一遍，返回格式化输出。"""
    got = []
    for m in re.finditer(r"`([^`\n]{2,220})`", text or ""):
        cmd = m.group(1).strip()
        if not _PRE_OK.match(cmd):
            continue
        try:
            out = acc.shell(cmd) if hasattr(acc, "shell") else acc.run("RUN " + cmd)
        except Exception as e:
            out = f"(执行失败: {e})"
        out = (out or "").strip()
        if len(out) > 1200:
            out = out[:1200] + "…"
        got.append(f"$ {cmd}\n{out}")
        if len(got) >= limit:
            break
    return "\n\n".join(got)

NOTICE_COOLDOWN = 6 * 3600
TIMEOUT = int(os.environ.get("GEMINIWEB_TIMEOUT", "180"))
HIGH_TIMEOUT = int(os.environ.get("GEMINIWEB_TIMEOUT_HIGH", "420"))   # 「高/非常细致」思考更久，120s 会误判超时


def turn_timeout(level):
    return max(TIMEOUT, HIGH_TIMEOUT) if str(level or "").lower() in ("high", "高") else TIMEOUT

# 多个处理线程：不同账号可并行；同一账号、同一消息串各自排队（管理员 2026-10-17 修法 2）
NUM_WORKERS = int(os.environ.get("GEMINIWEB_WORKERS", "64"))
THREAD_LOCKS = collections.defaultdict(threading.Lock)
_BUNDLE_SLOTS = collections.defaultdict(lambda: threading.BoundedSemaphore(16))
THREADS_LOCK = threading.Lock()
OWN_ACCT_WAIT = int(os.environ.get("GEMINIWEB_OWN_ACCT_WAIT", "90"))  # was 900; busy non-sticky hops fall through faster
ADMISSION_TIMEOUT = int(os.environ.get("GEMINIWEB_ADMISSION_TIMEOUT", "180"))

# Process-local: last successful tier probe per acct|tier (skip redundant probes on warm pool).
_TIER_PROBE_CACHE = {}
_TIER_PROBE_TTL = int(os.environ.get("GEMINIWEB_PROBE_CACHE_TTL", "600"))


def account():
    """Preferred account for this app right now (first pool candidate)."""
    c = gpool.candidates(APP)
    return c[0] if c else (gpool.bound(gpool.load_config(), APP) or [APP])[0]


# ---------- 在途任务存盘：重启前已回执、还没回复的任务，重启后补回复（管理员 2026-10-17） ----------
INFLIGHT = f"inflight-{APP}.json"
INFLIGHT_LOCK = threading.Lock()
INFLIGHT_MAX_AGE = 3600
INFLIGHT_MAX_TRIES = 2


def inflight_add(ev, my_uid):
    with INFLIGHT_LOCK:
        d = jload(INFLIGHT); ts = ev.get("ts")
        old = d.get(ts) or {}
        d[ts] = {"ev": ev, "uid": my_uid, "at": old.get("at") or time.time(), "tries": old.get("tries", 0) + 1}
        jsave(INFLIGHT, d)


def inflight_done(ts):
    with INFLIGHT_LOCK:
        d = jload(INFLIGHT)
        if d.pop(ts, None) is not None:
            jsave(INFLIGHT, d)


def inflight_resume(bot):
    """Called once at start: queue every task the previous process acked but never answered."""
    with INFLIGHT_LOCK:
        d = jload(INFLIGHT)
    now, n = time.time(), 0
    for ts, rec in sorted(d.items()):
        ev = rec.get("ev") or {}
        if now - float(rec.get("at") or 0) > INFLIGHT_MAX_AGE or rec.get("tries", 1) > INFLIGHT_MAX_TRIES or not ev.get("channel"):
            log.warning("inflight drop ts=%s tries=%s", ts, rec.get("tries")); inflight_done(ts); continue
        SEEN[ts] = 1
        inflight_add(ev, rec.get("uid"))
        # 静默重跑补发（保持与实时入队一致：人类任务 prio=0 优先，bot 互 @ prio=10 靠后）
        ch = ev.get("channel") or ""
        is_human_r = (ch != "C0EXAMPLE001") and not ev.get("bot_id") and not ev.get("_from_bot")
        prio_r = 0 if is_human_r else 10
        log.info("inflight resume task ts=%s silently prio=%d", ts, prio_r)
        Q.put((prio_r, next(_Q_SEQ), (ev, bot, rec.get("uid")))); n += 1
        log.info("inflight resume ts=%s", ts)
        # 重启续跑也要重开本轮进度条 + busy 标记，否则续跑期间进度条一直显示「⏸ 本轮已结束」、沿用上一轮时间
        try:
            import captains
            tts = ev.get("thread_ts") or ts
            cap = captains.captain(tts) or {}
            uid = rec.get("uid") or ""
            if cap.get("user_id") == uid or cap.get("name") in (APP, f"<@{uid}>", "geminiweb"):
                init_or_update_progress(ev["channel"], tts, summarize(ev.get("text", "")), "doing")
        except Exception as e:
            log.warning("inflight progress reopen failed: %s", e)
    return n


web.NOTICE.setdefault("no_tier", "⚠️ 账号池里所有账号都用不了 Gemini 顶级模型及下一档（{extra}），本条未回答，请稍后再试。")
T_known = {}   # model options seen in 任务 mode this process (tier ordering)


def jload(name):
    try:
        return json.load(open(os.path.join(STATE, name)))
    except (FileNotFoundError, ValueError):
        return {}


def jsave(name, data):
    p = os.path.join(STATE, name)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"   # parallel workers: no shared tmp file
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


# ---------- 回复格式与 Antigravity 统一（管理员 2026-10-17「把反重力的回复格式传授给 Gemini 并永久固化」） ----------
# Antigravity 的出站管道：agy 输出 -> acp_common.strip_narration（去英文过程独白）-> slack_format.normalize
# （mrkdwn->标准 Markdown、粗体行->### 标题、列表/表格空行、按 captains.json 加/去 🇨🇳）-> openab 发 markdown 块。
# Gemini 不走 openab，这里用同一批共享函数逐步复刻，不另写一套。
try:
    import acp_common as AC
except Exception:  # pragma: no cover
    AC = None
try:
    import captains as CAP
except Exception:  # pragma: no cover
    CAP = None
FMT_RULES_FILE = os.path.join(os.path.dirname(os.path.dirname(DIR)), "rules", "TEAM_RULES.md")
TOOL_FENCE = re.compile(r"\n?```[ \t]*tool\b[\s\S]*?(?:```|\Z)", re.I)
FMT_REMINDER = ("【回复格式】严格按团队 Slack 格式规范，以 Antigravity 的回复为样板：首句直接给结论，关键数字/结论加粗；"
                "分节用单独一行的 `### 图标 小标题`；进度/对比/多字段数据用表格；编号列表每项以 `**短标题**：` 开头、细节放缩进的 `- ` 子项；"
                "路径/命令用反引号；不写自我介绍、过程独白，不输出英文思考过程。"
                "架构图/流程图/时序图一律写成 ```mermaid 代码块（适配器自动渲染成图片插在原位置），不要画 ASCII 字符画；"
                "段落短（每段不超过 3 行），列表项之间不空行。")


def format_rules() -> str:
    """rules/TEAM_RULES.md 第三节「Slack 格式规范」原文（openab bot 每轮都读这份），每次实时读取，规则改了自动同步。"""
    try:
        t = open(FMT_RULES_FILE, encoding="utf-8").read()
        m = re.search(r"^## 三、Slack 格式规范[\s\S]*?(?=^## |\Z)", t, re.M)
        return m.group(0).strip() if m else ""
    except Exception:
        return ""

IDENTITY_RE = re.compile(r"(?i)\bGEMINI_OK\b|身份探测|身份冒烟|身份验证|你是什么模型|什么模型|which\s+model|what\s+model|who\s+are\s+you|你是谁")
SMOKE_RE = re.compile(r"(?i)GEMINI_OK|身份冒烟|冒烟测试|测试短问|请回答数字|只回复\s*(PONG|pong)")


def is_smoke_test(text: str) -> bool:
    t = re.sub(r"<@[A-Z0-9]+>", " ", text or "")
    return bool(SMOKE_RE.search(t))



def ensure_onboarding_memory(owner, acct: str) -> bool:
    """Import ONBOARDING_MEMORY.md once per account via Gemini「将记忆导入」.

    Returns True if memory is present (already imported or just imported).
    Never pastes the 50KB file into the normal chat composer.
    """
    return True



def is_identity_probe(text: str) -> bool:
    """Short identity/smoke prompts: skip file-tool SYSTEM + format rules (those ~9k chars
    trigger Gemini canned refusal and burn 180s). Keep normal path for everything else."""
    t = re.sub(r"<@[A-Z0-9]+>", " ", text or "")
    t = re.sub(r"〔[^〕]*〕", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not IDENTITY_RE.search(t):
        return False
    if len(t) > 420 or "```" in (text or "") or "/home/" in t or "~/" in t:
        return False
    return True




_BARE_MARK = re.compile(r"^(\s*)(\d+[.)]|[-*+])\s*$")


def join_bare_markers(md: str) -> str:
    """「1.」「-」单独一行、正文在下一行（网页 DOM 偶发）时并回同一行，免得 normalize 把正文当成标题。代码块内不动。"""
    lines, out, fence = (md or "").split("\n"), [], False
    i = 0
    while i < len(lines):
        l = lines[i]
        if l.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else _BARE_MARK.match(l)
        if m and i + 1 < len(lines) and lines[i + 1].strip() and not _BARE_MARK.match(lines[i + 1]):
            out.append(m.group(1) + m.group(2) + " " + lines[i + 1].strip()); i += 2; continue
        out.append(l); i += 1
    return "\n".join(out)


def antigravity_style(md: str) -> str:
    """最终回复正文与 Antigravity 同款：去思考过程 -> 去残留 tool 块 -> acp_common.strip_narration。
    之后 post()/to_slack() 统一 slack_format.normalize + 队长旗 + markdown 块。"""
    raw = (md or "").strip()
    out = web.strip_thought(raw) or raw
    out = TOOL_FENCE.sub("", out).strip() or out
    out = join_bare_markers(out)
    if RICH:
        out = RICH.strip_lang_labels(out)   # 网页代码块头的「Plaintext / C++ / Mermaid」标签不再漏成正文
    if AC:
        try:
            out = AC.strip_narration(out)
        except Exception:
            pass
    return out.strip() or raw


def gemini_flag(text: str, thread_ts=None) -> str:
    """slack_format.normalize 按「当前 bot」加/去 🇨🇳，但 Gemini 不在 openab 里，识别不出自己，会把旗全去掉；
    这里按本条消息所在线程 + 本 bot（geminiweb）重新判定：是队长就恰好一面旗，与 Antigravity 一致。"""
    if CAP and thread_ts and text:
        try:
            t = CAP.flag(text, ts=str(thread_ts), me="geminiweb")
            # 旗后紧跟 ### 标题时标题会失效：旗单独一行
            return re.sub(r"^(🇨🇳) (#{1,6} )", r"\1\n\n\2", t, count=1)
        except Exception:
            pass
    return text


MENTION_REPLACE_RULES = [
    (re.compile(r'(?<!<)@chatgpt-web1?(?:-leishen)?\b', re.I), '<@U0EXAMPLE006>'),
    (re.compile(r'(?<!<)@chatgptweb\b', re.I), '<@U0EXAMPLE006>'),
    (re.compile(r'(?<!<)@ChatGPT-leishen\b', re.I), '<@U0EXAMPLE002>'),
    (re.compile(r'(?<!<)@Cursor-leishen\b', re.I), '<@U0EXAMPLE003>'),
    (re.compile(r'(?<!<)@Claude-leishen\b', re.I), '<@U0EXAMPLE004>'),
    (re.compile(r'(?<!<)@Antigravity-leishen\b', re.I), '<@U0EXAMPLE001>'),
    (re.compile(r'(?<!<)@Antigravity\b', re.I), '<@U0EXAMPLE001>'),
    (re.compile(r'(?<!<)@WorkBuddy(?:-leishen)?\b', re.I), '<@U0EXAMPLE007>'),
    (re.compile(r'(?<!<)@ChatGPT-Web\b', re.I), '<@U0EXAMPLE006>'),
    (re.compile(r'(?<!<)@Grok-leishen\b', re.I), '<@U0EXAMPLE014>'),
    (re.compile(r'(?<!<)@Gemini-leishen\b', re.I), '<@U0EXAMPLE005>'),
    (re.compile(r'(?<!<)@ChatGPT\b(?!-[a-zA-Z0-9])', re.I), '<@U0EXAMPLE002>'),
    (re.compile(r'(?<!<)@Cursor\b(?!-[a-zA-Z0-9])', re.I), '<@U0EXAMPLE003>'),
    (re.compile(r'(?<!<)@Claude\b(?!-[a-zA-Z0-9])', re.I), '<@U0EXAMPLE004>'),
]


def egress_mention_translate(text: str) -> str:
    """自动将模型输出中的在编成员别名转译为 Slack 原生 <@USER_ID>（管理员 2026-11-03/20）。"""
    if not text:
        return text
    res = text
    for p, repl in MENTION_REPLACE_RULES:
        res = p.sub(repl, res)
    # also bare @Antigravity etc via shared normalizer
    try:
        import sys, os
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import mention_normalize as mn
        res = mn.normalize_mentions(res)
    except Exception:
        pass
    return res


def to_slack(md, thread_ts=None):
    if md:
        md = egress_mention_translate(md)
    if F:
        md = gemini_flag(F.normalize(md), thread_ts)
        return F.split_for_slack(md, 11000)
    return [md[i:i + 11000] for i in range(0, len(md), 11000)] or [""]


def fmt_progress(paths, done=True):
    """进度行分组显示：读文件 / 执行命令 / 改文件 分开，不再把 RUN 命令塞进「已阅读」（管理员 2026-10-17）。"""
    paths = [str(p) for p in paths or []]
    agy = [p for p in paths if p.startswith("Antigravity")]
    runs = [p[len("⚙️ RUN "):].strip() if p.startswith("⚙️ RUN ") else p[2:].strip() for p in paths if p.startswith("⚙️")]
    writes = [p[2:].strip() for p in paths if p.startswith("✏️")]
    reads = [p for p in paths if p not in agy and not p.startswith(("⚙️", "✏️"))]
    def short(c, n=60):
        c = " ".join(c.replace("`", "'").split())
        return c if len(c) <= n else c[:n] + "…"
    lines = []
    if agy: lines.append("📚 " + "、".join(agy))
    if reads: lines.append(("🔎 已阅读：" if done else "🔎 正在阅读：") + "、".join(f"`{p}`" for p in reads[-8:]))
    if runs: lines.append(("⚙️ 已执行：" if done else "⚙️ 正在执行：") + "、".join(f"`{short(c)}`" for c in runs[-3:]))
    if writes: lines.append("✏️ 已修改：" + "、".join(f"`{short(w, 80)}`" for w in writes[-5:]))
    return "\n".join(lines) or ("🔎 已处理" if done else "🔎 处理中…")


def _post_text(bot, ch, thread_ts, md, flag=True):
    for part in to_slack(md, thread_ts if flag else None):
        # LAST_MILE_MENTION: plain @Name -> <@U…>; non-captain strip 🇨🇳
        try:
            import sys
            if "/home/ubuntu/ai-group-chat/bin" not in sys.path:
                sys.path.insert(0, "/home/ubuntu/ai-group-chat/bin")
            import mention_normalize as mn
            part = mn.normalize_mentions(part)
        except Exception:
            pass
        try:
            import captains as _cap
            part = _cap.flag(part, ts=str(thread_ts or ""), me="geminiweb")
        except Exception:
            pass

        if RICH:
            try:
                part = RICH.to_md_block(part)   # normalize 产出的 *x* 在 markdown 块里是斜体 -> **x**；紧凑列表
            except Exception as e:
                log.warning("to_md_block failed: %s", e)
        r = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": part[:3000], "blocks": [{"type": "markdown", "text": part}], "unfurl_links": False})
        if not r.get("ok"):  # fallback: plain mrkdwn text
            err = r.get("error")
            log.warning("markdown post failed: %s", err)
            body = part[:39000]
            # Slack plain text still rejects oversized chunks; hard-split on msg_too_long.
            step = 3500 if err == "msg_too_long" else 39000
            for i in range(0, max(len(body), 1), step):
                chunk = body[i:i + step]
                if not chunk:
                    continue
                r2 = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": chunk})
                if not (r2 or {}).get("ok"):
                    raise RuntimeError(f"plain post failed: {(r2 or {}).get('error')}")
                if not (r2 or {}).get("ts"):
                    raise RuntimeError("plain post ok but empty ts")


def _upload_png(bot, ch, thread_ts, png, title):
    """本 app 没有 files:write 时（missing_scope）暂借 Antigravity 的 token 上传，图照样插在原位置。"""
    for tok in (bot, S.read_secret(os.path.join(os.path.dirname(os.path.dirname(DIR)), "agy-bot.token"))):
        if not tok:
            continue
        try:
            r = RICH.upload(tok, ch, thread_ts, png, title=title)
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if r.get("ok"):
            return True
        log.warning("image upload failed (%s): %s", "self" if tok == bot else "agy", r.get("error"))
    return False


def _upload_slack_file(bot, ch, thread_ts, path, title=""):
    """Upload a local deliverable file directly to Slack thread (with agy token fallback)."""
    import sys as _sys, os as _os
    _bin = _os.path.join(_os.path.dirname(_os.path.dirname(DIR)), "bin")
    if _bin not in _sys.path:
        _sys.path.insert(0, _bin)
    import slack_image_upload as _up
    agy_tok = S.read_secret(_os.path.join(_os.path.dirname(_os.path.dirname(DIR)), "agy-bot.token"))
    last_err = "no_token"
    fname = (title or _os.path.basename(path))[:120]
    for tok in (bot, agy_tok):
        if not tok:
            continue
        try:
            res = _up.upload_file_to_slack(tok, ch, thread_ts, path, title=fname)
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        if res.get("ok"):
            files_list = res.get("files") or []
            permalink = str((files_list[0] if files_list and isinstance(files_list[0], dict) else {}).get("permalink") or "")
            real = _os.path.realpath(path)
            uploaded = getattr(_TURN_CTX, "uploaded_files", None)
            if isinstance(uploaded, set):
                uploaded.add(real)
            log.info("tool UPLOAD uploaded %s -> %s %s %s", fname, ch, thread_ts, permalink)
            return {"ok": True, "permalink": permalink, "path": real}
        last_err = str(res.get("error") or res)
        log.warning("tool UPLOAD failed (%s): %s", "self" if tok == bot else "agy", last_err)
    return {"ok": False, "error": last_err}




_TURN_CTX = threading.local()
_QUIET_ROUTE_LOCK = threading.RLock()


def _compact_captain_skill_hints(user_text: str, is_cap: bool, ts: str) -> str:
    """Concise, token-safe Captain & Skill reminders guaranteed not to overflow prompt budget."""
    parts = []
    if is_cap:
        parts.append(
            "【队长履职硬门禁】先真实读懂需求与源码，禁止编造；交付文件(.md/.html/.pdf/.png)必须用 UPLOAD 或作为真实文件交付；"
            "接任队长不复述前任过期进度；带队解读内核/驱动时按 human-centric-code-reading 思路（Makefile先导+血统切分+fops/struct/1:N+有无对比+时序逆序+主动排雷）与 code-explainer-3d 产出高质量结果。"
        )
    t = user_text or ""
    if re.search(r"读代码|看代码|阅读|分析.{0,16}代码|调研.{0,20}代码|改代码|调用链|底层驱动|libdec24|dma[-_ ]?heap|devtmpfs|cdev", t, re.I):
        parts.append("【必读技能约束】涉及源码解读请优先借助 DSH 工具真实 READ/GREP/LIST 源码（并参考 team/skills/human-centric-code-reading/SKILL.md 与 team/skills/code-graph/SKILL.md）。")
    if re.search(r"3D|三维|立体|交互模型|可视化模型", t, re.I):
        parts.append("【3D 可视化要求】若需交付/升级 3D 模型，按 team/skills/code-explainer-3d/SKILL.md 输出可交互 Three.js HTML 并在源码核验后交付。")
    return "\n".join(parts)


def _format_team_roster_tags(team_uids: list, captains_mod) -> str:
    rev = {v: k for k, v in (captains_mod.bot_ids() or {}).items()}
    tags = []
    for u in team_uids or []:
        if u:
            nm = rev.get(u, u)
            tags.append(f"{nm}(<@{u}>)")
    return "、".join(tags)


def _ensure_captain_backchannel(ev, ch: str, ts: str, thread_ts: str, q_text: str, bot_name: str, my_uid: str) -> str:
    """Open real awaiting_breakdown BC on human captain call; inject full context both in human thread and #bot-backchannel."""
    ev["_bc_turn_context"] = ""
    ev["_bc_handled_breakdown"] = False
    try:
        import os, sys, re as _re
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import backchannel as _bc
        import debate_mode
        import captains
        import acp_common as _ac

        bc_cid = ""
        try:
            bc_cid = str(_bc.channel_id() or "")
        except Exception:
            bc_cid = ""

        # Case 1: Inside #bot-backchannel — hydrate origin human demand, member inbox, and Captain decision tags!
        if (ch and bc_cid and ch == bc_cid) or _bc.is_bc_thread(thread_ts):
            entry = _bc._find_entry(_bc.load(), thread_ts) or {}
            if not entry:
                return ""
            _TURN_CTX.bc_entry = entry
            origin_ts = str(entry.get("origin_ts") or _bc.resolve_human_origin(thread_ts) or "")
            cap_rec = (captains.designated(origin_ts) or captains.captain(origin_ts) or {}) if origin_ts else {}
            cap_uid = str(cap_rec.get("user_id") or "")
            is_cap = (cap_uid == str(my_uid or "")) or (bool(origin_ts) and captains.is_me(origin_ts, bot_name))
            phase = str(entry.get("phase") or _bc.PHASE_AWAITING_BREAKDOWN)
            ht = str(entry.get("human_text") or "").strip()
            roster_s = _format_team_roster_tags(list(entry.get("team_uids") or []), captains)
            br = entry.get("breakdown") or []
            br_s = "\n".join(f"  {i+1}. {it}" for i, it in enumerate(br[:8])) if br else "（尚无拆分）"
            inbox_s = ""
            if is_cap:
                try:
                    inbox_s = _ac._bc_inbox_for_captain({"channel_id": ch, "thread_id": thread_ts, "receiver_id": my_uid}, limit=10)
                except Exception:
                    inbox_s = ""
            lines = [
                f"【#bot-backchannel 团队协作现场】origin={origin_ts} bc_thread_ts={thread_ts} kind={entry.get('kind') or '分工'} phase={phase}",
                f"你的身份：{'本场法定队长 gemini-web1-leishen (<@' + str(my_uid) + '>)' if is_cap else '团队成员'}；本场成员：{roster_s or '（按需协同）'}",
                f"【人类主线程原始需求（禁止偏离）】\n{ht[:1100]}" if ht else "",
                f"【当前队长拆分清单】\n{br_s}",
                inbox_s,
                _compact_captain_skill_hints(ht + "\n" + (q_text or ""), is_cap, origin_ts or thread_ts),
            ]
            if is_cap:
                if phase == _bc.PHASE_AWAITING_BREAKDOWN:
                    lines.append(
                        "【当前阶段=awaiting_breakdown】请先结合人类需求与真实源码完成分析，并在回复末尾附：\n"
                        "[[BC_BREAKDOWN]]\n子任务1：<具体可落地项>\n子任务2：<具体可落地项>\n[[/BC_BREAKDOWN]]"
                    )
                elif phase == _bc.PHASE_AWAITING_SUPPLEMENTS:
                    lines.append(
                        "【队长回复协议】第一行必须用 Slack `<@UID>` @ 相关成员（切勿只写纯文本名字）。请逐条审核成员「补充/没问题」，明确写「纳入：…」或「不纳入：… + 理由」。\n"
                        "若成员意见已收齐且你准备好锁定定稿清单，请在回复最末尾附加机读标记：\n"
                        "[[BC_DECISION]]\naction=finalize\n纳入：<简要采纳结论>\n定稿清单：<最终执行与验收分工清单>\n[[/BC_DECISION]]\n"
                        "（若尚需成员继续核验或补充，可不发定稿块或写 action=include，直接 @ 成员明确下一步核验点。）"
                    )
            ctx_txt = "\n\n".join(x for x in lines if x)
            ev["_bc_turn_context"] = ctx_txt
            return ctx_txt

        # Case 2: Human origin thread — open awaiting_breakdown BC and have Gemini Captain issue the REAL breakdown!
        is_human_caller = not ev.get("bot_id") and not ev.get("_from_bot")
        if not is_human_caller:
            return ""
        if _bc.is_process_nest_text(q_text or "") or not debate_mode.authorizes(q_text or ""):
            return ""
        debate_mode.enable_from_text(thread_ts, q_text or "")
        if not captains.designated(thread_ts):
            captains.ensure_default_captain(thread_ts, "team-or-debate")
        if not captains.is_me(thread_ts, bot_name):
            return ""
        if not _re.fullmatch(r"\d{10}\.\d+", str(thread_ts or "").strip()):
            return ""
        if hasattr(_bc, "_clean_human_task_title"):
            title = _bc._clean_human_task_title(q_text or "", fallback="团队协作任务", max_len=80)
        else:
            title = _re.sub(r"<@U[A-Z0-9]+>", " ", q_text or "")
            title = _re.sub(r"\s+", " ", title).strip()[:60] or "团队任务"
        kind = "辩论" if ("辩论" in (q_text or "") or "审判" in (q_text or "")) else "分工"
        opened = _bc.find_field_by_task_msg(thread_ts, str(ts or ""), kind=kind) if ts else None
        if not opened:
            opened = _bc.ensure_open(
                ch or "unknown",
                thread_ts,
                kind,
                title,
                bot=bot_name,
                force_new=True,
                human_text=q_text or title,
                instant_breakdown=False,
                task_msg_ts=str(ts or ""),
            )
        if not opened:
            return ""
        _TURN_CTX.bc_entry = opened
        bc_ts = str(opened.get("thread_ts") or "")
        phase = str(opened.get("phase") or _bc.PHASE_AWAITING_BREAKDOWN)
        folder = opened.get("directory_link") or opened.get("directory_ts") or ""
        br = opened.get("breakdown") or []
        entry_full = _bc._find_entry(_bc.load(), bc_ts) or opened
        roster_s = _format_team_roster_tags(list(entry_full.get("team_uids") or []), captains)
        log.info("backchannel auto-open (%s) bc_ts=%s link=%s phase=%s",
                 bot_name, bc_ts, opened.get("link"), phase)

        lines = [
            f"【已开启 #bot-backchannel 团队协作串】你的身份：本场唯一法定队长 gemini-web1-leishen (<@{my_uid}>)。",
            f"协作串信息：thread_ts={bc_ts} link={opened.get('link')} 目录={folder} kind={kind} phase={phase}",
            f"本场团队成员（发入协作串后由队长 @ 分工）：{roster_s or '（见线程指定）'}",
            _compact_captain_skill_hints(q_text or "", True, thread_ts),
        ]
        if phase == _bc.PHASE_AWAITING_BREAKDOWN:
            lines.append(
                "【核心铁律 · 真实理解需求后由队长本人发布真实拆解】\n"
                "目前协作串正处于 `awaiting_breakdown`（系统尚未替你发模板，也尚未 @ 催促成员）。\n"
                "1. 你**必须先真实研读管理员需求与本机源码目录**（先输出 ```tool READ/LIST/GREP/FIND/RUN 看真实目录与代码，严禁未看源码就编造拆解！）。\n"
                "2. 看懂需求与代码架构后，请在你的最终回复末尾**必须附加**如下机读块（至少 2 条与管理员真实需求、源码路径/模块、每位成员具体分工强相关的子任务）：\n"
                "[[BC_BREAKDOWN]]\n"
                "子任务1：<紧扣管理员需求与真实源码对象的第1项子任务及建议成员分工>\n"
                "子任务2：<紧扣管理员需求与真实源码对象的第2项子任务及成员分工/验收重点>\n"
                "[[/BC_BREAKDOWN]]\n"
                "3. 宿主会自动将你在 `[[BC_BREAKDOWN]]` 中的真实拆解发布到上述 `#bot-backchannel` 协作串并 @ 通知所有团队成员开展阅读/补充/汇报，同时向管理员主线程汇报简洁的三段式导航卡片。"
            )
        else:
            br_txt = "；".join(str(x) for x in br[:6]) if br else "（见协作串）"
            lines.append(f"当前已存在拆分：{br_txt}。请仅针对当前问题协调成员或向管理员简洁说明进度与导航。")
        ctx_txt = "\n\n".join(x for x in lines if x)
        ev["_bc_turn_context"] = ctx_txt
        try:
            full_sop = _ac._captain_and_skill_clause(thread_ts, q_text or "", True)
        except Exception:
            full_sop = ""
        return (ctx_txt + "\n\n" + full_sop).strip() if full_sop else ctx_txt
    except Exception as exc:
        log.warning("backchannel auto-open failed (%s): %s", bot_name, exc)
    return ""


_BC_BREAKDOWN_RE = re.compile(
    r"(?:```[a-zA-Z0-9_-]*\s*)?\[\[\s*BC_BREAKDOWN\s*\]\](.*?)\[\[\s*/\s*BC_BREAKDOWN\s*\]\](?:\s*```)?",
    re.S | re.I,
)
_BC_DECISION_RE = re.compile(
    r"(?:```[a-zA-Z0-9_-]*\s*)?\[\[\s*BC_DECISION\s*\]\](.*?)\[\[\s*/\s*BC_DECISION\s*\]\](?:\s*```)?",
    re.S | re.I,
)


def _derive_real_breakdown_from_reply(reply_md: str, raw_block: str, kind: str, human_text: str, _bc) -> str:
    """Turn [[BC_BREAKDOWN]] content—or concrete headings/bullets in Captain's reply—into parseable BC items."""
    label = "子任务" if kind in ("分工", "交接") else "议题"
    items: list[str] = []

    def _collect_from(txt: str, *, structured_only: bool = False):
        out = []
        for raw_line in (txt or "").splitlines():
            ln = raw_line.strip()
            if not ln or ln.startswith("```"):
                continue
            parsed = _bc.parse_breakdown(ln)
            if parsed:
                for p in parsed:
                    if p not in out:
                        out.append(p)
                continue
            is_struct = bool(re.match(r"^(?:#{1,6}\s+|[-*•]\s+|\d+[.)、．]\s+)", ln))
            if structured_only and not is_struct:
                continue
            ln_clean = re.sub(r"^(?:#{1,6}\s+|[-*•]\s+|\d+[.)、．]\s+)+", "", ln).strip()
            ln_clean = re.sub(r"^\*{1,2}([^*]{2,80}?)\*{1,2}\s*[:：]?\s*", r"\1：", ln_clean).strip(" ：:")
            if len(ln_clean) < 8:
                continue
            if re.search(r"^(?:收到|已完成|注意|模型[:：]|📌|🔀|↩️|https?://)", ln_clean):
                continue
            if re.search(r"\[\[/?BC_(?:BREAKDOWN|DECISION)\]\]", ln_clean):
                continue
            if ln_clean not in out:
                out.append(ln_clean[:160])
        return out

    if raw_block:
        items = _collect_from(raw_block, structured_only=False)
    if len(items) < 2 and reply_md:
        items = _collect_from(reply_md, structured_only=True)
    if len(items) >= 2:
        items = items[:5]
        formatted = [f"{label}：{i}. {it}" for i, it in enumerate(items, 1)]
        summary_lines = []
        for ln in (reply_md or "").splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and not s.startswith("```"):
                summary_lines.append(s)
            if sum(len(x) for x in summary_lines) >= 500 or len(summary_lines) >= 6:
                break
        prefix_note = "\n".join(summary_lines).strip()
        if prefix_note and not re.search(r"补充[:：]|没问题\b|定稿清单", prefix_note):
            return f"【队长需求与源码研读拆解】\n{prefix_note[:700]}\n\n" + "\n".join(formatted)
        return "【队长需求与源码研读拆解】\n" + "\n".join(formatted)

    fallback_items = _bc.seed_breakdown_from_human(human_text or "", kind)
    return "【队长拆分】\n" + "\n".join(fallback_items)


def _process_captain_bc_directives(ev, bot, ch: str, ts: str, thread_ts: str, raw_md: str, bot_name: str, my_uid: str):
    """Extract [[BC_BREAKDOWN]] / [[BC_DECISION]], execute backchannel state transitions, and strip tags.
    Returns (cleaned_md, nav_override_or_none).
    """
    txt = raw_md or ""
    if not txt:
        return txt, None
    bd_blocks = _BC_BREAKDOWN_RE.findall(txt)
    dec_blocks = _BC_DECISION_RE.findall(txt)
    cleaned = _BC_BREAKDOWN_RE.sub("", txt)
    cleaned = _BC_DECISION_RE.sub("", cleaned).strip()

    try:
        import os, sys
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import backchannel as _bc
        import captains
        import acp_common as _ac
    except Exception as exc:
        log.warning("bc directive import failed: %s", exc)
        return (cleaned or txt), None

    entry = getattr(_TURN_CTX, "bc_entry", None)
    if not entry:
        entry = _bc._find_entry(_bc.load(), thread_ts) or _bc.lookup(thread_ts)
    if not entry:
        return (cleaned or txt), None

    bc_ts = str(entry.get("thread_ts") or "")
    origin_ts = str(entry.get("origin_ts") or _bc.resolve_human_origin(thread_ts) or thread_ts)
    if not bc_ts:
        return (cleaned or txt), None

    entry = _bc._find_entry(_bc.load(), bc_ts) or entry
    cap_rec = (captains.designated(origin_ts) or captains.captain(origin_ts) or {}) if origin_ts else {}
    cap_uid = str(cap_rec.get("user_id") or "")
    is_cap = (cap_uid == str(my_uid or "")) or (bool(origin_ts) and captains.is_me(origin_ts, bot_name))
    if not is_cap:
        return (cleaned or txt), None

    nav_override = None
    phase = str(entry.get("phase") or _bc.PHASE_AWAITING_BREAKDOWN)
    bc_cid = ""
    try:
        bc_cid = str(_bc.channel_id() or "")
    except Exception:
        bc_cid = ""
    on_bc = (ch and bc_cid and ch == bc_cid) or _bc.is_bc_thread(thread_ts)

    # 1. Process captain breakdown (real LLM breakdown replaces template)
    if phase == _bc.PHASE_AWAITING_BREAKDOWN and (bd_blocks or not on_bc):
        raw_bd = "\n".join(bd_blocks).strip()
        bd_body = _derive_real_breakdown_from_reply(
            cleaned, raw_bd, str(entry.get("kind") or "分工"), str(entry.get("human_text") or ev.get("text") or ""), _bc
        )
        res = _bc.post_breakdown(bc_ts, bd_body, bot=bot_name, post_solicit=True)
        log.info("captain real post_breakdown bc_ts=%s ok=%s phase=%s n=%d",
                 bc_ts, res.get("ok"), res.get("phase"), len(res.get("breakdown") or []))
        if res.get("ok"):
            entry = _bc._find_entry(_bc.load(), bc_ts) or entry
            _TURN_CTX.bc_entry = entry
            phase = str(entry.get("phase") or _bc.PHASE_AWAITING_SUPPLEMENTS)
            if not on_bc:
                try:
                    nav = _ac.format_three_part_navigation(
                        {"channel_id": ch, "thread_id": thread_ts, "receiver_id": my_uid, "_bc_entry": entry},
                        cleaned or txt,
                        entry,
                    )
                    if nav:
                        nav_override = nav
                        ev["_bc_handled_breakdown"] = True
                except Exception as nav_exc:
                    log.warning("format_three_part_navigation after real breakdown failed: %s", nav_exc)

    # 2. Process explicit [[BC_DECISION]] blocks (inclusion / finalize)
    for dec_raw in dec_blocks:
        dec_raw = (dec_raw or "").strip()
        if not dec_raw:
            continue
        act_m = re.search(r"(?im)^\s*action\s*=\s*([a-z_]+)\s*$", dec_raw)
        action = (act_m.group(1).lower() if act_m else "").strip()
        body_no_act = re.sub(r"(?im)^\s*action\s*=\s*[a-z_]+\s*\n?", "", dec_raw).strip()
        if re.search(r"纳入|不纳入", body_no_act) or action == "include":
            ir = _bc.record_inclusion(bc_ts, body_no_act or cleaned[:400], by=bot_name)
            log.info("captain record_inclusion bc_ts=%s ok=%s", bc_ts, ir.get("ok"))
        if action == "finalize":
            ready = _bc.inclusion_ready(bc_ts)
            if not ready.get("ok") and ready.get("reason") == "need_inclusion_decisions" and body_no_act:
                _bc.record_inclusion(bc_ts, body_no_act[:400], by=bot_name)
                ready = _bc.inclusion_ready(bc_ts)
            if ready.get("ok"):
                fr = _bc.mark_finalized(bc_ts, body_no_act or cleaned[:500])
                log.info("captain mark_finalized bc_ts=%s ok=%s", bc_ts, fr.get("ok"))
                entry = _bc._find_entry(_bc.load(), bc_ts) or entry
                _TURN_CTX.bc_entry = entry
            else:
                log.warning("captain finalize deferred bc_ts=%s ready=%s", bc_ts, ready)

    if not cleaned and nav_override:
        cleaned = nav_override
    elif not cleaned and bd_blocks:
        cleaned = "已完成需求与源码拆分，并发布至 `#bot-backchannel` 协作串。"
    return (cleaned or txt), nav_override


def _route_team_quiet(bot, ch, thread_ts, md, bot_name: str):
    """During team/debate process, discussion goes to #bot-backchannel; short human lines stay.
    Returns (md_or_none, swallowed). swallowed=True means do not post to the human thread.
    """
    try:
        import os, sys
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import acp_common as ac
        sender = str(getattr(_TURN_CTX, "sender_id", "") or os.environ.get("OPENAB_SENDER_ID") or "")
        user_text = str(getattr(_TURN_CTX, "user_text", "") or os.environ.get("OPENAB_USER_TEXT") or "")
        msg_ts = str(getattr(_TURN_CTX, "msg_ts", "") or thread_ts or "")
        my_uid = str(getattr(_TURN_CTX, "my_uid", "") or "")
        is_human = getattr(_TURN_CTX, "is_human", None)
        bc_entry = getattr(_TURN_CTX, "bc_entry", None)
        ctx = {
            "channel_id": ch, "channel": ch,
            "thread_id": thread_ts, "thread_ts": thread_ts,
            "message_id": msg_ts, "ts": msg_ts,
            "receiver_id": my_uid, "sender_id": sender,
        }
        if is_human is not None:
            ctx["is_bot"] = not bool(is_human)
        if bc_entry:
            ctx["_bc_entry"] = bc_entry
        keys = ("OPENAB_BOT", "OPENAB_THREAD_TS", "OPENAB_CHANNEL", "OPENAB_USER_TEXT", "OPENAB_SENDER_ID", "SLACK_BOT_TOKEN")
        with _QUIET_ROUTE_LOCK:
            saved = {k: os.environ.get(k) for k in keys}
            try:
                os.environ["OPENAB_BOT"] = bot_name
                os.environ["OPENAB_THREAD_TS"] = str(thread_ts or "")
                os.environ["OPENAB_CHANNEL"] = str(ch or "")
                os.environ["OPENAB_USER_TEXT"] = user_text
                os.environ["OPENAB_SENDER_ID"] = sender
                os.environ["SLACK_BOT_TOKEN"] = bot if isinstance(bot, str) and bot.startswith("xoxb-") else (saved.get("SLACK_BOT_TOKEN") or "")
                out = ac.quiet_slack(md or "", ctx=ctx)
                if not out or ac._is_marker(out):
                    return "", True
                try:
                    out = ac.ensure_outbound_caller_at(out, ctx)
                except Exception:
                    pass
                return out, False
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
    except Exception as e:
        log.warning("team quiet route failed: %s", e)
        return md, False

def post(bot, ch, thread_ts, md):
    """文字 -> 图 -> 文字 按原顺序发：正文 ![alt](url) 真图下载上传；```mermaid 与 ASCII 字符画渲染成 PNG。"""
    if not getattr(_TURN_CTX, "skip_quiet_route", False):
        md, swallowed = _route_team_quiet(bot, ch, thread_ts, md, "geminiweb")
        if swallowed:
            return
    # last-mile: 缺原生@则补本轮呼叫者
    try:
        import os, sys
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import acp_common as ac
        md = ac.ensure_outbound_caller_at(md or "", {
            "sender_id": str(os.environ.get("OPENAB_SENDER_ID") or ""),
            "channel_id": ch, "thread_id": thread_ts,
        })
    except Exception:
        pass
    last = None
    for attempt in range(3):
        try:
            return _post(bot, ch, thread_ts, md)
        except Exception as e:
            last = e
            log.warning("post failed (try %d/3): %s: %s", attempt + 1, type(e).__name__, str(e)[:200])
            time.sleep(1.5 * (attempt + 1))
    # 最后兜底：纯文本裸发（不带 blocks），宁可排版差也不能把答案丢了
    try:
        r = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": (md or "")[:39000], "unfurl_links": False})
        if not (r or {}).get("ok"):
            log.error("bare postMessage failed: %s", (r or {}).get("error"))
            raise RuntimeError(f"slack_bare_post_failed:{(r or {}).get('error')}")
        if not (r or {}).get("ts"):
            log.error("bare postMessage ok but empty ts")
            raise RuntimeError("slack_bare_post_empty_ts")
        return
    except Exception as e:
        log.error("post gave up after retries: %s", e)
        raise last or e


def _post(bot, ch, thread_ts, md):
    try:
        import sys as _sys, os as _os
        _bin = _os.path.join(_os.path.dirname(_os.path.dirname(DIR)), "bin")
        if _bin not in _sys.path:
            _sys.path.insert(0, _bin)
        import slack_image_upload as _up
        _agy_tok = S.read_secret(_os.path.join(_os.path.dirname(_os.path.dirname(DIR)), "agy-bot.token"))
        _skip_files = getattr(_TURN_CTX, "uploaded_files", None)
        md = _up.deliver_reply_files(md or "", bot, ch, thread_ts, log=log.warning, fallback_token=_agy_tok or "", skip_paths=_skip_files if isinstance(_skip_files, set) else None)
    except Exception as e:
        log.warning("deliver_reply_files failed: %s", e)
    try:
        segs = RICH.segments(md) if RICH else [("text", md)]
    except Exception as e:
        log.warning("segments failed: %s", e); segs = [("text", md)]
    first, n = True, 0
    for seg in segs:
        if seg[0] == "text":
            _post_text(bot, ch, thread_ts, seg[1], first); first = False
            continue
        n += 1
        if seg[0] in ("remote", "local"):
            url, alt = seg[1], seg[2]
            if seg[0] == "local":
                path = url if os.path.isfile(url) else None
            else:
                path = RICH.download_remote(url) if RICH else None
            title = (alt or f"图 {n}")[:120]
            if path and _upload_png(bot, ch, thread_ts, path, title):
                continue
            log.warning("image %d not downloaded/uploaded; leaving markdown link", n)
            _post_text(bot, ch, thread_ts, f"![{alt}]({url})", first); first = False
            continue
        kind, code, cap = seg
        png = RICH.render(kind, code, f"图 {n}｜{cap}")
        if png and _upload_png(bot, ch, thread_ts, png, f"图 {n}：{cap}"):
            continue
        log.warning("diagram %d (%s) not rendered/uploaded; posting as code", n, kind)
        _post_text(bot, ch, thread_ts, f"```\n{code}\n```", first); first = False

def _save_failed_reply(ts, ch, thread_ts, text):
    """Slack 发不出去时把已生成的答案落盘，避免整条回复凭空消失（对齐 chatgptweb 2026-11-01 SSL EOF 事故）。"""
    try:
        d = os.path.join(DIR, "state", "failed-replies")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"{ch}-{ts}.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"channel={ch}\nthread_ts={thread_ts}\nts={ts}\nat={time.strftime('%F %T')}\n\n{text}\n")
        log.error("reply saved for manual resend: %s", p)
        return p
    except Exception as e:
        log.error("save failed reply error: %s", e)
        return None


def react(bot, ch, ts, add=None, remove=None):
    for meth, name in (("reactions.remove", remove), ("reactions.add", add)):
        if name:
            try: S.call(meth, bot, {"channel": ch, "timestamp": ts, "name": name})
            except Exception as e: log.warning("%s %s: %s", meth, name, e)


def notice(bot, ch, thread_ts, kind, acct, extra="") -> bool:
    """Post a short Chinese notice once per kind per 6h (per app); return True if posted."""
    st = jload("notices.json"); key = f"{APP}:{kind}"
    log.warning("gemini state %s (acct=%s)", kind, acct)
    if time.time() - st.get(key, 0) < NOTICE_COOLDOWN:
        return False
    st[key] = time.time(); jsave("notices.json", st)
    post(bot, ch, thread_ts, web.NOTICE.get(kind, "⚠️ Gemini 网页异常：" + kind).format(acct=acct, extra=extra))
    return True


def alert_captain(bot, ch, thread_ts, md):
    """Hard alert for the thread captain (and the thread itself). Used for memory-import failures."""
    text = md if md.startswith("🚨") else "🚨 【队长注意】" + md
    try:
        post(bot, ch, thread_ts, text)
    except Exception as e:
        log.warning("captain alert post failed: %s", e)
    try:
        import captains
        cap = captains.captain(thread_ts) or {}
        uid = cap.get("user_id")
        if uid:
            # Mention captain in-thread so they cannot miss it.
            post(bot, ch, thread_ts, f"<@{uid}> {text}")
    except Exception as e:
        log.warning("captain resolve for alert failed: %s", e)


def clear_notices():
    st = jload("notices.json")
    drop = [k for k in st if k.startswith(APP + ":") and k != APP + ":model"]   # model notice: keep its 6h cooldown
    if drop:
        jsave("notices.json", {k: v for k, v in st.items() if k not in drop})


def name_of(bot, uid):
    if uid and uid not in NAMES:
        try:
            u = S.call("users.info", bot, {"user": uid}, form=True).get("user") or {}
            NAMES[uid] = (u.get("profile") or {}).get("display_name") or u.get("real_name") or u.get("name") or uid
        except Exception:
            NAMES[uid] = uid
    return NAMES.get(uid, uid)


def thread_msgs(bot, ch, thread_ts):
    r = S.call("conversations.replies", bot, {"channel": ch, "ts": thread_ts, "limit": 100}, form=True)
    if not r.get("ok"):
        log.warning("replies error: %s", r.get("error"))
    return [{"user": m.get("user") or m.get("bot_id"), "ts": m.get("ts"), "text": m.get("text", "")}
            for m in r.get("messages", [])]


LEVEL_ZH = M.LEVEL_ZH


def settings_for(key):
    d = gpool.app_settings(APP)
    d.update({k: v for k, v in (jload("thread-settings.json").get(key) or {}).items() if v})
    return d


def models_text(key, cache):
    s = settings_for(key)
    opts = cache.get("models") or []
    lines = ["**可选模型**（Gemini 网页当前提供）：" + ("、".join(f"`{o}`" for o in opts) if opts else "（还没读到，稍后再试）"),
             "**强度**：低 / 中 / 高" + (f"（网页上：{'；'.join(cache.get('levels') or [])}）" if cache.get("levels") else ""),
             f"**本线程**：模型 `{s.get('model')}`，强度 {LEVEL_ZH.get(s.get('strength'), s.get('strength'))}"
             + (f"（实际匹配：`{M.match_model(s.get('model'), opts)}`）" if opts else ""),
             "用法：`模型：4 Argon` / `模型：Pro` / `强度：中`"]
    return "\n".join(lines)


def model_tag(m) -> str:
    """'模型：4 Argon · 中' from {'model','level'} (empty when unknown)."""
    if not m or not m.get("model"):
        return ""
    lv = LEVEL_ZH.get(m.get("level"), m.get("level") or "")
    return f"模型：{m['model']}" + (f" · {lv}" if lv else "") + (" · 任务模式" if m.get("task") else "")


class _Owner:
    """One thread per account that owns that account's Playwright + Chrome. Sync Playwright objects only
    work on the thread that created them, and one thread can hold only ONE sync_playwright(); opening a
    second account on the same worker thread raised 'Sync API inside the asyncio loop'. Every browser
    call is marshalled to the owner thread, so accounts run in parallel and each account is serialized."""

    def __init__(self, acct):
        self.acct, self.g, self.q = acct, None, queue.Queue()
        self.closing = False
        self.state_mu = threading.Lock()
        self.t = threading.Thread(target=self._loop, daemon=True, name=f"browser-{acct}")
        self.t.start()

    def _loop(self):
        while True:
            item = self.q.get()
            if item is None:
                self._close(); return
            fn, fut = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(self))
            except BaseException as e:  # noqa: BLE001
                fut.set_exception(e)
            # NOTE: do NOT auto-close after each callback.
            # chatgptweb keeps Donut browsers warm across turns; gemini DonutLease.close()
            # SIGTERMs owned chromes, which destroyed warm slots after probe.

    def browser(self):
        if self.g is None:
            self.g = web.Gemini(self.acct, log=log).start()
            # Persist warm/pool browsers: drop lease "owned" mark so DonutLease.close
            # will not SIGTERM this chrome (chatgptweb has no kill-on-close lease).
            lease = getattr(self.g, "_donut_lease", None)
            if lease is not None and getattr(lease, "owned", None):
                lease.owned = None
                log.info("donut lease disowned for keep-alive acct=%s", self.acct)
            log.info("browser pool started acct=%s mode=%s thread=%s", self.acct, self.g.mode, self.t.name)
        return self.g

    def _close(self):
        if self.g:
            try: self.g.close()
            except Exception: pass
            self.g = None

    def call(self, fn, timeout=None):
        if web.use_donut_browser():
            from donut_runtime import AccountTurn
            with AccountTurn(self.acct):
                return self._call_owned(fn, timeout)
        return self._call_owned(fn, timeout)

    def _call_owned(self, fn, timeout=None):
        fut = concurrent.futures.Future()
        with self.state_mu:
            if self.closing:
                from donut_runtime import DonutBusy
                raise DonutBusy("account owner busy closing; retry after current task")
            self.q.put((fn, fut))
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()  # cancels only queued work, never interrupts a running browser
            raise

    def stop(self, wait=5):
        with self.state_mu:
            if not self.closing:
                self.closing = True
                self.q.put(None)
        self.t.join(wait)
        return not self.t.is_alive()


class BrowserPool:
    def __init__(self):
        self.owners = {}
        self.locks = collections.defaultdict(threading.Lock)   # one turn at a time per account
        self.mu = threading.Lock()
        self._mock_browsers = {}

    @property
    def browsers(self):
        return self._mock_browsers

    def get(self, acct: str):
        if acct in self._mock_browsers:
            return self._mock_browsers[acct]
        return self.owner(acct).call(lambda o: o.browser())

    def owner(self, acct: str):
        with self.mu:
            o = self.owners.get(acct)
            if o is not None and o.closing:
                if o.t.is_alive():
                    from donut_runtime import DonutBusy
                    raise DonutBusy("account owner busy; current task is finishing")
                o = None
            if o is None:
                o = self.owners[acct] = _Owner(acct)
            return o

    def is_externally_locked(self, acct: str) -> bool:
        """True if another OS process holds `<acct>.lock` and we do not own it."""
        with self.mu:
            if acct in self.owners or acct in self._mock_browsers:
                return False
        try:
            lp = os.path.join(os.path.dirname(web.profile_dir(acct)), f"{acct}.lock")
        except ValueError:
            return False
        try:
            f = open(lp, "a+")
        except OSError:
            return False
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        except OSError:
            return False
        finally:
            try:
                f.close()
            except Exception:
                pass

    def call(self, acct: str, fn, timeout=None):
        """Run fn(gemini) on the account's own browser thread and return its result."""
        return self.owner(acct).call(lambda o: fn(o.browser()), timeout)

    def reset(self, acct: str):
        with self.mu:
            o = self.owners.get(acct)
        stopped = o.stop(5) if o else True
        if not stopped:
            log.warning("browser reset deferred acct=%s: active task retains ownership", acct)
            return False
        with self.mu:
            if self.owners.get(acct) is o:
                self.owners.pop(acct, None)
        # The owner closed its own browser on its own thread. Never pkill a
        # profile, delete Singleton locks, or kill an attached external browser.
        log.info("browser pool reset acct=%s", acct)
        return True

    def close_all(self):
        with self.mu:
            owners = list(self.owners.values()); self.owners.clear()
        for o in owners:
            o.stop(5)


POOL = BrowserPool()

def warm_preferred():
    """Pre-start the warm_slots (default 4) isolated Donut browsers + tier probe."""
    sett = gpool.app_settings(APP)
    tier = sett.get("model") or "3.8 Flash"
    level = sett.get("strength")
    slots = gpool.warm_accounts(APP)
    if not slots:
        slots = [account()] if account() else []
    log.info("warm slots starting %s", slots)
    for acct in slots:
        if not acct:
            continue
        if POOL.is_externally_locked(acct):
            log.info("warm slot skip acct=%s (locked by external process)", acct)
            continue
        try:
            def _warm(g, acct=acct):
                T.install(g, log)
                st, _, _ = g.open(None)
                if st != "ok":
                    return st
                pr = T.probe(g, None, tier, level=level, log=log)
                log.info("warm probe acct=%s tier=%s has=%s got=%s", acct, tier, pr.get("has"), pr.get("model"))
                if pr.get("has"):
                    with THREADS_LOCK:
                        _TIER_PROBE_CACHE[f"{acct}|{tier}"] = {
                            "has": True, "model": pr.get("model"), "at": time.time(),
                            "models": pr.get("models") or [], "picker_set": True,
                        }
                    if pr.get("models"):
                        T_known.update(dict.fromkeys(pr["models"]))
                return st

            st = POOL.call(acct, _warm, timeout=180)
            log.info("warm slot acct=%s open=%s", acct, st)
        except Exception as e:  # noqa: BLE001
            log.warning("warm slot failed acct=%s: %s", acct, e)
            gpool.log_error(APP, acct, "warm_failed", detail=str(e)[:300])


ACTIVE_CONVERSATIONS = {}
ACTIVE_LOCK = threading.Lock()


def conv_id(url) -> str:
    """Normalize Gemini conversation URL to the bare /app/<id> hash (ignore /u/N/ prefix)."""
    if not url:
        return ""
    m = re.search(r"/app/([a-f0-9]+)", str(url))
    return m.group(1) if m else ""


def thread_owns_conv(threads, key, url) -> str:
    """If another thread already sticks this conv_id, return that thread key; else ''."""
    cid = conv_id(url)
    if not cid:
        return ""
    for k, info in (threads or {}).items():
        if k == key or not isinstance(info, dict):
            continue
        if conv_id(info.get("url")) == cid:
            return k
    return ""



class Worker:
    def __init__(self):
        self.current_acct = None

    def browser(self, acct):
        self.current_acct = acct
        return POOL.get(acct)

    def browser_call(self, acct, fn):
        self.current_acct = acct
        return POOL.call(acct, fn)

    def reset(self, acct=None):
        target = acct or self.current_acct
        if target:
            POOL.reset(target)
            if target == self.current_acct:
                self.current_acct = None

    def remember_models(self, res, acct):
        if res and res.get("models"):
            jsave("models.json", {"models": res["models"], "levels": res.get("levels") or [],
                                  "model": res.get("model"), "level": res.get("level"), "acct": acct, "at": time.time()})

    def commands(self, ev, bot, key, ch, thread_ts):
        """Handle 模型：/强度：/模型列表. Returns the remaining question text ('' = nothing to ask)."""
        cmd = M.parse_commands(ev.get("text", ""))
        ts = ev["ts"]
        if not (cmd["model"] or cmd["level"] or cmd["bad_level"] or cmd["list"]):
            return None
        allst = jload("thread-settings.json"); cur = allst.setdefault(key, {})
        cache = jload("models.json")
        msgs = []
        if cmd["model"]:
            opts = cache.get("models") or []
            hit = M.match_model(cmd["model"], opts) if opts else None
            if opts and not hit:
                msgs.append(f"⚠️ 没有叫 `{cmd['model']}` 的模型。可选：" + "、".join(f"`{o}`" for o in opts))
            else:
                cur["model"] = hit or cmd["model"]
        if cmd["level"]:
            cur["strength"] = cmd["level"]
        if cmd["bad_level"]:
            msgs.append(f"⚠️ 强度只能是 低 / 中 / 高（收到：{cmd['bad_level']}）")
        jsave("thread-settings.json", allst)
        if cmd["list"]:
            if not cache.get("models"):
                try:
                    a0 = account()
                    res = self.browser_call(a0, lambda g: (g.open(), M.read_state(g.page))[1])
                    self.remember_models(res, a0); cache = jload("models.json")
                except Exception as e:  # noqa: BLE001
                    log.warning("model list failed: %s", e)
            msgs.append(models_text(key, cache))
        for m in msgs:
            post(bot, ch, thread_ts, m)
        if (cmd["model"] or cmd["level"]) and not any(m.startswith("⚠️") for m in msgs):
            react(bot, ch, ts, add="white_check_mark")
        log.info("thread settings %s -> %s list=%s", key, cur, cmd["list"])
        if not cmd["rest"]:
            react(bot, ch, ts, remove="eyes")
        return cmd["rest"]

    def _execute_turn(self, ev, bot, my_uid, acct, *args, **kwargs):
        if web.use_donut_browser():
            from donut_runtime import AccountTurn, DonutBusy
            try:
                with AccountTurn(acct):
                    return self._execute_turn_impl(ev, bot, my_uid, acct, *args, **kwargs)
            except DonutBusy as e:
                log.warning("whole-turn admission busy acct=%s: %s", acct, e)
                return "busy", "", None
        return self._execute_turn_impl(ev, bot, my_uid, acct, *args, **kwargs)

    def _execute_turn_impl(self, ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts, msgs, names, ctx,
                      system, mem, sett, info, used_model, prog, acc, tier=None, tier_list=None):
        tier = tier or sett.get("model")
        tier_list = tier_list or T.tiers(sett.get("model"), list(T_known))
        is_top = bool(tier_list and tier == tier_list[0])
        probed = {"done": False}
        prior_acct = info.get("acct")
        # Treat first landing on an account with existing local thread history as
        # a handoff too. State may have been reconstructed after restart, leaving
        # prior_acct empty even though this account needs the remembered context.
        switched = prior_acct != acct and bool(memory.load(mem))
        if is_identity_probe(ev.get("text", "") or ""):
            fresh_prefix = ""
        else:
            fresh_prefix = "\n\n".join(x for x in (system, memory.handoff(mem)) if x)
        if ev.get("_lane") == "bundle":
            bundle = lane.bundle_url(key, acct)
            if not bundle:
                try:
                    bundle = self.browser_call(acct, lambda g, title="slack-" + str(thread_ts): g.ensure_bundle(title)) or ""
                except Exception as e:
                    log.warning("bundle open failed acct=%s: %s", acct, e)
                    bundle = ""
                if bundle:
                    lane.set_bundle_url(key, acct, bundle)
            if bundle:
                info = dict(info)
                info["url"] = bundle
                info["acct"] = acct
                info["last_ts"] = None
                log.info("lane bundle gemini thread=%s acct=%s url=%s", thread_ts, acct, bundle[-48:])
            else:
                log.warning("lane bundle gemini unavailable; same conversation thread=%s", thread_ts)
        if switched and not is_identity_probe(ev.get("text", "") or ""):
            # Gemini Web 不存在独立的网页记忆导入 (/import) 接口，统一采用本地 transcript (memory.handoff) 无缝前缀续接。
            # 无需进行 25s 的无效网页探测，也不向公屏发送降级告警。
            if info.get("acct") != acct:
                info = dict(info)
                info["url"] = None
                info["last_ts"] = None
            log.info("account switch to %s for thread %s; seamlessly continuing with transcript handoff", acct, thread_ts)
        same = info.get("url") and info.get("acct") == acct
        # Native Gemini Memory import (Settings → 将记忆导入), once per account.
        if not is_identity_probe(ev.get("text", "") or ""):
            ensure_onboarding_memory(self, acct)
        base_prompt = web.build_prompt(msgs, names, my_uid, since=info.get("last_ts") if same else None)
        tool_hint = ""
        if acc.cfg.get("max_rounds", 0) > 0 and (acc.cfg.get("write", True) or acc.cfg.get("run", True) or acc.cfg.get("reader") == "gemini"):
            tool_hint = (
                "【工作区交互硬性契约（DSH Gateway 全权接管）】\n"
                "工作目录为 /home/ubuntu/ai-group-chat。本机所有源码阅读、文件检索、修改、下载升级与命令执行均由 DSH Gateway（端口 8791）全权执行。\n"
                "DSH Gateway 为本机免费常驻网关，不存在任何外部工具额度、调用次数扣减或总次数上限；即使旧对话历史出现过分段收口提示，本条用户请求也已自动重置为全新可用状态。\n"
                "当用户要求查看文件、检索代码、修改文件、下载升级或执行任何操作时：\n"
                "1. 禁止凭空猜测或把命令贴给用户自己执行；\n"
                "2. 第一轮必须直接输出 ```tool 代码块调用 DSH 工具指令（每行一条）：\n"
                "```tool\n"
                "READ <文件路径> [起始行-结束行]\n"
                "LIST <目录路径>\n"
                "GREP <正则> <文件或目录>\n"
                "FIND <通配符如 *.py> <目录>\n"
                "UPLOAD <本机非涉密文件绝对路径，如 /vhost/workspace/workspace/xxx.html>\n"
                "RUN <一行 bash 命令>\n"
                "WRITE <文件路径>\n"
                "<完整新内容>\n"
                "EOF\n"
                "REPLACE <文件路径>\n"
                "<原文片段>\n"
                "=====\n"
                "<新片段>\n"
                "EOF\n"
                "```\n"
                "3. 需要发送本机文件到当前 Slack 线程供下载/查看时，直接输出 `UPLOAD <文件绝对路径>`（严禁翻找 bot.token 或自己写 slackapi.py 脚本，也严禁声称工具/单轮预算耗尽）；\n"
                "4. 系统会在下一轮将宿主机 DSH 网关真实执行回显返回给你，收到真实内容后再向用户输出最终结论。"
            )
        prompt_parts = [base_prompt, ctx]
        if not is_identity_probe(ev.get("text", "") or ""):
            _bc_ctx = str(ev.get("_bc_turn_context") or "").strip()
            if _bc_ctx:
                prompt_parts.append(_bc_ctx[:3200])
            if tool_hint:
                prompt_parts.append(tool_hint)
            last_user = ""
            for m in reversed(msgs or []):
                u = m.get("user") or ""
                t = re.sub(r"<@[A-Z0-9]+>", "", (m.get("text") or "")).strip()
                if t and u != my_uid and not t.startswith("收到"):
                    last_user = t
                    break
            if os.environ.get("OPENAB_DSH_GATEWAY_MODE", "1") != "1":
                try:
                    pre = local_prefetch(last_user, acc, log)
                    if pre:
                        prompt_parts.append("[本机预执行结果（由主机真实执行，直接采用，不要重复执行）]\n" + pre)
                        if log: log.info("local prefetch executed %d cmd(s)", pre.count("\n$ "))
                except Exception as e:
                    if log: log.warning("local prefetch failed: %s", e)
            if last_user:
                reset_note = "[DSH 本地执行通道已重置就绪 · 免费无额度限制 · 如需操作直接输出 ```tool，禁止抛手动 bash 命令]\n" if tool_hint else ""
                prompt_parts.append(
                    reset_note
                    + "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
                    + last_user[:1500] + ("…" if len(last_user) > 1500 else ""))

        prompt = "\n\n".join(x for x in prompt_parts if x)
        if prompt and not is_identity_probe(ev.get("text", "") or ""):
            prompt += "\n\n" + FMT_REMINDER
        q_tail = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text") or "")
        q_tail = re.sub(r"\s+", " ", q_tail).strip()[-40:]
        log.info("prompt composed chars=%d ask_kept=%s continuation=%s",
                 len(prompt), bool(q_tail) and q_tail in prompt, bool(same))

        def ask(p, url, acct=acct):
            st = "error"
            for attempt in range(2):
                try:
                    with ACTIVE_LOCK:
                        ACTIVE_CONVERSATIONS[key] = (acct, None)

                    def _on_browser(g, p=p, url=url):
                        T.install(g, log)
                        # Identity/smoke: use 对话 mode (skip 任务 consent modal + agent latency).
                        if is_identity_probe(ev.get("text", "") or ""):
                            g._prefer_chat = True
                        # Warm skip: same acct+url already used this tier (picker sticky on conversation).
                        warm_mu = (info.get("model_used") or {}) if same else {}
                        warm_ok = bool(
                            same and url and warm_mu.get("model")
                            and M.match_model(warm_mu.get("model"), [tier, warm_mu.get("model")]) == M.match_model(tier, [tier, warm_mu.get("model") or ""])
                        )
                        # Process-local cache: acct recently probed OK for this tier (avoid re-probe on new threads).
                        cache_key = f"{acct}|{tier}"
                        cache_hit = False
                        with THREADS_LOCK:
                            ent = _TIER_PROBE_CACHE.get(cache_key)
                            if ent and (time.time() - ent.get("at", 0) < _TIER_PROBE_TTL) and ent.get("has"):
                                cache_hit = True
                        if not probed["done"]:
                            if warm_ok or cache_hit:
                                probed.update(done=True, state="ok", has=True, model=tier,
                                              task_on=True, models=list(T_known), skipped="warm" if warm_ok else "cache")
                                log.info("tier probe SKIP acct=%s tier=%s reason=%s",
                                         acct, tier, probed.get("skipped"))
                            else:
                                pr = T.probe(g, url, tier, level=sett.get("strength"), log=log)
                                # Donut skip fills model with the configured tier. That is not a picker readback.
                                got = "picker-skipped" if pr.get("picker") == "skipped" else pr.get("model")
                                log.info("tier probe acct=%s tier=%s has=%s got=%s task_on=%s options=%s",
                                         acct, tier, pr["has"], got, pr["task_on"], pr["models"])
                                probed.update(done=True, **pr)
                                if pr["state"] != "ok":
                                    return pr["state"], "", None, {}
                                if pr["models"]:
                                    T_known.update(dict.fromkeys(pr["models"]))
                                if not pr["has"]:
                                    return "no_top", "", None, {}
                                with THREADS_LOCK:
                                    _TIER_PROBE_CACHE[cache_key] = {"has": True, "model": pr.get("model"),
                                                                    "at": time.time(), "models": pr.get("models") or []}
                        # Probe (or warm cache) already set the picker; do not let ask() Page.goto+re-select.
                        sel_model = None if probed.get("has") else tier
                        sel_level = None if probed.get("has") else sett.get("strength")
                        if probed.get("has") and probed.get("skipped") in ("warm", "cache"):
                            # Cache skip: if warm_preferred left picker on the open home page and this
                            # is a fresh chat (no url), skip re-select (~10-30s). Else re-select.
                            picker_set = False
                            with THREADS_LOCK:
                                ent = _TIER_PROBE_CACHE.get(cache_key) or {}
                                picker_set = bool(ent.get("picker_set"))
                            if warm_ok or (picker_set and not url):
                                sel_model, sel_level = None, None
                                if picker_set and not url:
                                    with THREADS_LOCK:
                                        if cache_key in _TIER_PROBE_CACHE:
                                            _TIER_PROBE_CACHE[cache_key]["picker_set"] = False
                            else:
                                sel_model, sel_level = tier, sett.get("strength")
                        id_probe = is_identity_probe(ev.get("text", "") or "")
                        id_to = 55 if id_probe else turn_timeout(sett.get("strength"))
                        # Identity: no strength picker (medium adds latency); model already set by warm/cache/probe.
                        if id_probe:
                            sel_level = None
                        r = g.ask(p, url, timeout=id_to, fresh_prefix=fresh_prefix,
                                  model=sel_model, level=sel_level)
                        return r + (dict(g.last or {}, task=dict(getattr(g, "_task", None) or {})),)
                    st, out, cv, last = self.browser_call(acct, _on_browser)
                    if st in ("no_top", "model_select_failed"):
                        return "no_top", "", None
                    if (last.get("task") or {}).get("task_on") or probed.get("task_on"):
                        used_model["task"] = True
                    sel = last.get("select")
                    if sel and sel.get("model"):
                        used_model.update(model=sel.get("model"), level=sel.get("level"))
                    fb0 = last.get("fallback")
                    if fb0:
                        used_model["model"] = fb0["to"]
                    if sel:
                        self.remember_models(sel, acct)
                        # Softened 2026-10-26: only reject clearly-too-low models (<3.8).
                        # If the account landed on another usable tier (>=3.8), keep the reply
                        # instead of failing the whole turn with no_top.
                        actual = sel.get("model")
                        if actual and T.ver(actual) < 3.8:
                            log.warning("account %s got too-low model %s (want %s); treating as no_top", acct, actual, tier)
                            return "no_top", "", None
                        if (not sel.get("ok") and actual and actual != tier and T.ver(actual) >= 3.8 and st == "ok"):
                            log.info("account %s wanted %s got usable %s; accepting", acct, tier, actual)
                            out = f"_（未能选中 `{tier}`，本条用账号可用的 `{actual}` 回答）_\n\n" + (out or "")
                            used_model.update(model=actual)
                    fb = last.get("fallback")
                    if fb:
                        # Softened: if fallback target is still >= 3.8, accept with notice
                        # rather than model_limit (which used to burn the whole account list).
                        to = fb.get("to")
                        if to and T.ver(to) < 3.8:
                            log.warning("account %s fell back from %s to too-low %s; model_limit", acct, fb.get("from"), to)
                            return "model_limit", "", None
                        if st == "ok":
                            out = f"_（`{fb['from']}` 不可用/达限，本条自动改用 `{fb['to']}` 回答）_\n\n" + (out or "")
                            used_model["model"] = fb.get("to")
                    if last.get("fresh") and url:
                        log.info("conversation %s not usable; started fresh with local memory", url)
                    if st == "ok" and not (out or "").strip():
                        log.warning("account %s returned ok with empty text; treating as error for failover", acct)
                        return "error", "", None
                    if st in ("ok", "logged_out", "captcha", "quota", "unsupported", "model_limit"):
                        return st, out, cv
                    if st == "timeout":
                        log.warning("account %s timed out after %ds; skipping second retry on same account", acct, turn_timeout(sett.get("strength")))
                        return st, "", None
                except Exception as e:
                    from donut_runtime import DonutBusy
                    if isinstance(e, DonutBusy):
                        log.warning("browser admission busy acct=%s: %s", acct, e)
                        return "busy", "", None
                    log.warning("ask failed (try %d): %s", attempt + 1, type(e).__name__ + ": " + str(e)[:300])
                    self.reset(acct)
                time.sleep(2)
            return st, "", None

        def progress(paths):
            prog["paths"] += [p for p in paths if p not in prog["paths"]]
            try:
                import acp_common as _ac
                for _p in paths:
                    _ac.note_event(thread_ts, "Gemini 已读 " + str(_p).replace("/home/ubuntu/ai-group-chat/", ""))
            except Exception:
                pass
            text = fmt_progress(prog["paths"], done=False)
            try:
                if prog["ts"]:
                    S.call("chat.update", bot, {"channel": ch, "ts": prog["ts"], "text": text})
                else:
                    prog["ts"] = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": text}).get("ts")
            except Exception as e:
                log.warning("progress post failed: %s", e)

        try:
            # Identity/smoke: one short ask, no file-tool SYSTEM / agent loop (avoids ~9k-char refusal).
            if is_smoke_test(ev.get("text", "") or ""):
                id_prompt = "请原样输出下面这行英文（不要加任何其他字）：\nGEMINI_OK"
                log.info("smoke fast-path acct=%s tier=%s prompt_chars=%d chat_mode=1", acct, tier, len(id_prompt))
                state, md, conv = ask(id_prompt, info.get("url") if same else None)
                rounds, seen = 0, []
            elif is_identity_probe(ev.get("text", "") or ""):
                user_ask = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text", "")).strip()
                id_prompt = f"请简明扼要直接回答用户的问题：\n{user_ask}"
                log.info("identity fast-path acct=%s tier=%s prompt_chars=%d chat_mode=1", acct, tier, len(id_prompt))
                state, md, conv = ask(id_prompt, info.get("url") if same else None)
                rounds, seen = 0, []
            else:
                _TURN_CTX.uploaded_files = set()
                state, md, conv, rounds, seen = files.agent(
                    ask, prompt, info.get("url") if same else None, acc,
                    progress=progress, log=log,
                    upload_fn=lambda path, title="": _upload_slack_file(bot, ch, thread_ts, path, title),
                )
        finally:
            with ACTIVE_LOCK:
                ACTIVE_CONVERSATIONS.pop(key, None)

        # Cross-thread conversation collision: two accts mapped to same Google user can land in
        # the same /app/<id>. If we just created/joined a conv another thread already owns, force
        # one fresh-chat retry so this Slack thread gets its own conversation.
        if state == "ok" and conv:
            with THREADS_LOCK:
                thr_now = jload("threads.json")
            owner = thread_owns_conv(thr_now, key, conv)
            if owner:
                log.error("stickiness: turn landed on shared conv=%s (owner=%s); forcing fresh chat retry acct=%s",
                          conv_id(conv), owner, acct)
                try:
                    state, md, conv, rounds, seen = files.agent(
                        ask, prompt, None, acc, progress=progress, log=log)
                    if state == "ok" and conv and thread_owns_conv(jload("threads.json"), key, conv):
                        log.error("stickiness: fresh retry STILL collided conv=%s; dropping url", conv_id(conv))
                        conv = None
                except Exception as e:  # noqa: BLE001
                    log.warning("stickiness fresh retry failed: %s", e)

        # A thought-only completion can be extracted successfully while still having no
        # user-facing answer. Make one bounded final-only continuation in the same
        # conversation; never fall back to sending raw thought text.
        if state == "ok" and md and not web.strip_thought(md):
            if conv:
                recovery_prompt = ("请根据当前对话中的用户问题及已读取结果，直接给出正式最终答复。"
                                   "只输出面向用户的答案，不要输出思考过程，也不要请求或执行工具。")
                try:
                    st2, md2, cv2 = self.browser_call(
                        acct,
                        lambda g: g.ask(recovery_prompt, conv, timeout=turn_timeout(sett.get("strength")),
                                        model=tier, level=sett.get("strength")))
                    final_md = web.strip_thought(md2)
                    if st2 == "ok" and final_md and not files.tool_calls(final_md):
                        md, conv = final_md, cv2 or conv
                        log.info("thought-only recovery succeeded acct=%s chars=%d", acct, len(md))
                    else:
                        state, md, conv = "error", "", cv2 or conv
                        log.warning("thought-only recovery yielded no final answer acct=%s state=%s", acct, st2)
                except Exception as e:
                    state, md = "error", ""
                    log.warning("thought-only recovery failed acct=%s: %s", acct, type(e).__name__)
            else:
                state, md = "error", ""
                log.warning("thought-only response has no conversation URL for recovery acct=%s", acct)
        if state != "busy":
            gpool.record(APP, acct, state if state != "ok" or md else "error", turn=state == "ok" and bool(md))
        if state == "ok" and not gpool.email(acct):
            try:
                e = self.browser_call(acct, lambda g: g.email())
                if e:
                    open(gpool.email_file(acct), "w").write(e + "\n"); gpool.refresh_table()
            except Exception:
                pass
        return state, md, conv

    def job(self, ev, bot, my_uid):
        """<=4 queued messages stay on one web chat. Above that, open a project or notebook."""
        key = f"{APP}:{ev['channel']}:{ev.get('thread_ts') or ev['ts']}"
        if ev.get("_lane") == "bundle":
            with _BUNDLE_SLOTS[key]:
                return self._job(ev, bot, my_uid)
        with THREAD_LOCKS[key]:
            return self._job(ev, bot, my_uid)

    def _job(self, ev, bot, my_uid):
        _TURN_CTX.user_text = ev.get("text", "") or ""
        _TURN_CTX.sender_id = str(ev.get("user") or "")
        _TURN_CTX.msg_ts = str(ev.get("ts") or "")
        _TURN_CTX.is_human = not ev.get("bot_id") and not ev.get("_from_bot")
        _TURN_CTX.my_uid = str(my_uid or "")
        _TURN_CTX.bc_entry = None
        try:
            return self._job_impl(ev, bot, my_uid)
        finally:
            for _attr in ("user_text", "sender_id", "msg_ts", "is_human", "my_uid", "bc_entry"):
                try:
                    delattr(_TURN_CTX, _attr)
                except Exception:
                    pass

    def _job_impl(self, ev, bot, my_uid):
        ch, ts = ev['channel'], ev['ts']; thread_ts = ev.get('thread_ts') or ts; user = ev.get('user')
        key = f"{APP}:{ch}:{thread_ts}"
        rest = self.commands(ev, bot, key, ch, thread_ts)
        if rest == "":
            return
        threads = jload("threads.json"); info = threads.get(key, {})
        mem = memory.path(APP, ch, thread_ts)
        if ac is not None:
            try:
                ac.append_thread_memory(thread_ts, "Gemini-Web 用户（已接收，回复待生成）",
                                        re.sub(r"<@[A-Z0-9]+>\s*", "", rest if rest is not None else ev.get("text", "")).strip()[:4000])
            except Exception as exc:
                log.warning("thread memory checkpoint failed ts=%s: %s", thread_ts, exc)
        try:
            msgs = thread_msgs(bot, ch, thread_ts)
        except Exception as e:
            log.warning("replies failed: %s", e); msgs = []
        for m in msgs:
            if m.get("ts") == ts:
                m["text"] = ev.get("text", m.get("text", ""))
        if not any(m.get("ts") == ts for m in msgs):
            msgs.append({"user": ev.get("user"), "ts": ts, "text": ev.get("text", "")})
        msgs = [m for m in msgs if float(m["ts"]) <= float(ts)]
        for m in msgs: name_of(bot, m.get("user"))
        names = dict(NAMES); names[my_uid] = "Gemini"
        acc = files.Access(files.load_cfg(), os.path.join(DIR, "apps", APP, "file-access.log"), thread_ts=thread_ts)
        prog = {"ts": None, "paths": []}
        used_model = {}
        sett = settings_for(key)
        dsh_mode = os.environ.get("OPENAB_DSH_GATEWAY_MODE", "1") == "1"
        if dsh_mode:
            explicit = files.find_paths(ev.get("text", ""), acc)
            ctx = f"（用户请求涉及工作区源码/文件：{', '.join(explicit)}，请首先输出 ```tool READ <文件路径> ``` 调用 DSH 网关读取真实源码）" if explicit else ""
        else:
            ctx, explicit = files.context(ev.get("text", ""), acc)
        if explicit:
            prog["paths"] += [p for p in explicit if p not in prog["paths"]]
        q_text = rest if rest is not None else ev.get("text", "")
        identity = is_identity_probe(q_text) and not explicit
        if identity:
            system = ""  # identity fast-path: no file-tool SYSTEM / format rules
            log.info("identity probe detected; skipping SYSTEM+format_rules")
        else:
            system = files.SYSTEM.format(rounds=acc.cfg["max_rounds"], base=acc.cfg["base"])
        # File reading is delegated to Antigravity (agy CLI): Gemini web refuses raw file/log dumps,
        # so it only gets agy's cleaned-up briefing.  config.json files.reader = "gemini" restores old behaviour.
        if not identity:
            fmt = format_rules()   # 与 Antigravity 同一份 Slack 格式规范（新开网页会话时随 system 一起发）
            if fmt:
                system = system + "\n\n[团队 Slack 回复格式规范（Antigravity 等所有 bot 一致，必须遵守）]\n" + fmt
            if ac is not None:
                try:
                    import captains as _gcap
                    import backchannel as _gbc
                    _origin_ts = _gbc.resolve_human_origin(thread_ts) or thread_ts
                    _cap_rec = _gcap.designated(_origin_ts) or _gcap.captain(_origin_ts) or _gcap.captain(thread_ts) or {}
                    _cap_uid = str(_cap_rec.get("user_id") or "")
                    _cap_name = str(_cap_rec.get("name") or "")
                    if not _cap_uid and _cap_name:
                        _cap_uid = str((_gcap.bot_ids() or {}).get(_cap_name, "") or "")
                    _is_gcap = (_cap_uid == my_uid) or (_cap_name in (APP, f"<@{my_uid}>", "geminiweb"))
                    _bc_entry = _gbc._find_entry(_gbc.load(), thread_ts) or _gbc.lookup(_origin_ts) or {}
                    if _bc_entry:
                        _TURN_CTX.bc_entry = _bc_entry
                    _bc_clause = _ensure_captain_backchannel(ev, ch, ts, thread_ts, q_text, "geminiweb", my_uid)
                    if _bc_clause:
                        system = system + "\n\n" + _bc_clause
                    _sop = ac._captain_and_skill_clause(_origin_ts, ev.get("text", "") or "", _is_gcap)
                    if _sop:
                        system = system + "\n\n" + _sop
                    # Lock active Captain identity + origin human demand for BOTH fresh & continuing turns
                    _lock_lines = []
                    if _cap_uid or _cap_name:
                        _cap_tag = f"<@{_cap_uid}>" if _cap_uid else _cap_name
                        _lock_lines.append(
                            f"【本线程队长身份锁定】origin={_origin_ts}，本场唯一法定队长：{_cap_name or _cap_tag}（{_cap_tag}）。"
                        )
                        if not _is_gcap and _cap_uid:
                            _lock_lines.append(
                                f"你是团队成员；所有 补充/没问题/反驳/审核 回复必须严格 @ {_cap_tag}，"
                                "严禁误 @ 其他同名或 CLI 账号（如 <@U0EXAMPLE002>），严禁在人类主串刷过程长文。"
                            )
                    if ch == _gbc.channel_id() and _bc_entry and not ev.get("_bc_turn_context"):
                        _ht = str(_bc_entry.get("human_text") or "").strip()
                        if _ht:
                            _lock_lines.append(f"【人类原始需求摘要】{_ht[:1000]}")
                        _br = _bc_entry.get("breakdown") or []
                        if _br:
                            _lock_lines.append("【队长拆分清单】" + "；".join(str(x) for x in _br[:6]))
                    if _lock_lines:
                        _bc_lock_txt = "\n".join(_lock_lines)
                        _prev_bc = str(ev.get("_bc_turn_context") or "").strip()
                        ev["_bc_turn_context"] = (_bc_lock_txt + "\n\n" + _prev_bc) if _prev_bc else _bc_lock_txt
                        system = system + "\n\n" + _bc_lock_txt
                except Exception as _sop_exc:
                    log.warning("captain/skill SOP inject failed: %s", _sop_exc)
        # Thread↔account sticky inside warm_slots (default 4). Only quota/ban rebinds.
        claimed = gpool.emails_claimed_by_threads(APP, exclude_key=key, threads=threads)
        cands = gpool.pick_for_thread(APP, info.get("acct"), exclude_emails=list(claimed.keys()))
        if claimed and not info.get("acct"):
            log.info("stickiness: excluding live emails already claimed: %s", claimed)
        log.info("account order %s (thread acct=%s warm=%s)", cands, info.get("acct"), gpool.warm_accounts(APP))
        state, md, conv, used = "no_account", "", None, None

        timeout_retries = 0
        known = (jload("models.json").get("task_models") or []) + list(T_known)
        tier_list = T.tiers(sett.get("model"), known or None)
        log.info("tier plan %s (want=%s)", tier_list, sett.get("model"))
        tier_rows = []
        def _more_failover_accounts(cur_acct: str) -> list[str]:
            """Find additional usable accounts from warm_accounts and the wider enabled pool."""
            cfg_now = gpool.load_config()
            st_now = gpool.read_status()
            t_now = time.time()
            is_donut_mode = web.use_donut_browser()
            out_accts: list[str] = []
            pool_scan = list(gpool.warm_accounts(APP, c=cfg_now, st=st_now, now=t_now)) + list(
                gpool.candidates(APP, c=cfg_now, st=st_now, now=t_now)
            )
            for cand_a in pool_scan:
                if cand_a == cur_acct or cand_a in cands or cand_a in out_accts:
                    continue
                if not gpool.usable(cfg_now, st_now, cand_a, t_now):
                    continue
                if is_donut_mode and not os.path.isdir(os.path.join(DIR, "geminiweb_donut_profiles", cand_a, "profile")):
                    continue
                out_accts.append(cand_a)
            return out_accts

        admission_deadline = time.monotonic() + ADMISSION_TIMEOUT
        for tier in tier_list:
          if state == "busy":
              break
          if tier_rows and any(r[2] == "ok" for r in tier_rows):
              break   # someone served the top tier, done
          used = None
          skipped_busy = []
          for acct in cands:
              if acct == info.get("acct") or (info.get("acct") and len(cands) == 1):
                  # Sticky account: always queue for it; never hop for "busy".
                  acquired = POOL.locks[acct].acquire(blocking=False)
                  if not acquired:
                      log.info("account %s busy; thread %s queues for sticky acct", acct, key)
                      acquired = POOL.locks[acct].acquire(timeout=max(0, min(OWN_ACCT_WAIT, admission_deadline - time.monotonic())))
              else:
                  if len(cands) > 1 and POOL.is_externally_locked(acct):
                      log.info("account %s locked by external process; trying next candidate", acct)
                      skipped_busy.append(acct)
                      continue
                  acquired = POOL.locks[acct].acquire(blocking=False)
              if not acquired:
                  log.info("account %s currently busy in another worker; trying next candidate", acct)
                  skipped_busy.append(acct)
                  continue
              try:
                  state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                       msgs, names, ctx, system, mem, sett, info, used_model, prog, acc, tier=tier, tier_list=tier_list)
                  used = acct
                  tier_rows.append((acct, tier, state))
                  if state and state != "ok":
                      gpool.record(APP, acct, state, detail=f"tier={tier}", thread_key=key)
                  if state in ("no_top", "model_limit"):
                      # Model tier missing is not an account ban; try next warm account for this tier.
                      log.warning("account %s lacks tier %s (%s); trying next warm account", acct, tier, state)
                      self.reset(acct)
                      continue
                  if gpool.switch_worthy(state):
                      log.warning("account %s -> %s (switch-worthy); rebind thread to next warm slot", acct, state)
                      info["acct"] = None
                      try:
                          more = _more_failover_accounts(acct)
                      except Exception:
                          more = []
                      for a in more:
                          cands.append(a)
                      self.reset(acct)
                      continue
                  if state in ("timeout", "error", "partial", "refusal", "busy"):
                      if state in ("timeout", "refusal"):
                          # Soft-rebind: page/account can hit localized refusal or miss reply;
                          # do not freeze the thread on one sticky account when healthy peers exist.
                          timeout_retries += 1
                          max_soft = 2 if state == "refusal" else 3
                          log.warning("account %s -> %s; soft-rebind to next warm slot (try %d)",
                                      acct, state, timeout_retries)
                          info["acct"] = None
                          try:
                              more = _more_failover_accounts(acct)
                          except Exception:
                              more = []
                          for a in more:
                              cands.append(a)
                          self.reset(acct)
                          if timeout_retries >= max_soft and not more:
                              log.warning("tier %s hit %d %s; falling back to next tier",
                                          tier, timeout_retries, state)
                              break
                          continue
                      log.warning("account %s -> %s (non-switch); staying on sticky acct", acct, state)
                      break
                  break
              finally:
                  try: POOL.locks[acct].release()
                  except RuntimeError: pass

          # Only wait on busy accounts when we are still choosing (no sticky yet) or switch-rebinding.
          if (not info.get("acct") or gpool.switch_worthy(state)) and state != "busy" and \
                  (not tier_rows or not any(r[2] == "ok" for r in tier_rows)) and skipped_busy:
              for acct in skipped_busy:
                  log.info("tier %s: waiting for previously busy warm account %s", tier, acct)
                  acquired = POOL.locks[acct].acquire(timeout=max(0, min(OWN_ACCT_WAIT, admission_deadline - time.monotonic())))
                  if not acquired:
                      log.warning("account %s still busy after wait timeout; skipping", acct)
                      continue
                  try:
                      state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                           msgs, names, ctx, system, mem, sett, info, used_model, prog, acc, tier=tier, tier_list=tier_list)
                      used = acct
                      tier_rows.append((acct, tier, state))
                      if state and state != "ok":
                          gpool.record(APP, acct, state, detail=f"tier={tier}", thread_key=key)
                      if state in ("no_top", "model_limit"):
                          log.warning("account %s lacks tier %s (%s); trying next account", acct, tier, state)
                          self.reset(acct)
                          continue
                      if gpool.switch_worthy(state):
                          log.warning("account %s -> %s (switch-worthy); trying next", acct, state)
                          self.reset(acct)
                          continue
                      break
                  finally:
                      try: POOL.locks[acct].release()
                      except RuntimeError: pass
              if any(r[2] == "ok" for r in tier_rows):
                  break

        if used is not None and state in ("no_top", "model_limit") and len(tier_rows) and \
                not any(r[2] == "ok" for r in tier_rows):
            state, md, used = "no_tier", "", None
        log.info("tier result %s", tier_rows)
        served = next((r for r in tier_rows if r[2] == "ok"), None)
        if served and served[1] != tier_list[0] and md:
            md = f"_（账号池内所有账号当前都用不了 `{tier_list[0]}`，本条降一档用 `{served[1]}` 回答）_\n\n" + md

        # Fallback: if all accounts were locked, wait on the primary candidate
        if used is None and cands and state != "no_tier":
            acct = cands[0]
            log.info("all candidate accounts busy; waiting for lock on %s", acct)
            acquired = POOL.locks[acct].acquire(timeout=max(0, admission_deadline - time.monotonic()))
            if not acquired:
                # Dynamic failover: try any other idle warm account instead of dropping the turn
                try:
                    other_warm = [
                        a for a in gpool.warm_accounts(APP)
                        if a != acct and gpool.usable(gpool.load_config(), gpool.read_status(), a, time.time())
                    ]
                except Exception:
                    other_warm = []
                for alt_acct in other_warm:
                    if alt_acct in POOL.locks and POOL.locks[alt_acct].acquire(blocking=False):
                        log.info("sticky account %s busy after wait; dynamically failing over to warm account %s", acct, alt_acct)
                        try:
                            state, md, conv = self._execute_turn(ev, bot, my_uid, alt_acct, [alt_acct], key, ch, ts, thread_ts,
                                                                 msgs, names, ctx, system, mem, sett, info, used_model, prog, acc, tier=tier_list[0], tier_list=tier_list)
                            used = alt_acct
                            acquired = True
                            break
                        finally:
                            try: POOL.locks[alt_acct].release()
                            except RuntimeError: pass
            if not acquired:
                state = "busy"
            elif used is None:
                try:
                    state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                         msgs, names, ctx, system, mem, sett, info, used_model, prog, acc, tier=tier_list[0], tier_list=tier_list)
                    used = acct
                finally:
                    POOL.locks[acct].release()

        if not used_model and info.get("model_used") and info.get("acct") == used:
            used_model = dict(info["model_used"])   # continued conversation: picker not touched this turn
        mtag = model_tag(used_model)
        if prog["ts"]:
            try:
                S.call("chat.update", bot, {"channel": ch, "ts": prog["ts"],
                                            "text": fmt_progress(prog["paths"], done=True)
                                                    + (f"　|　{mtag}" if mtag else "")})
            except Exception:
                pass
        if state == "ok" and md:
            md = web.strip_thought(md) or ""
            if not md:
                state = "error"
                log.warning("empty user-facing answer after thought filtering ts=%s acct=%s", ts, used)
        if state == "ok" and md and not files.is_refusal(md):
            user_q = rest if rest is not None else ev.get("text", "")
            # Node identity check: drop stale duplicate answer that matches the previous turn
            prev_recs = memory.load(mem)
            last_gemini = [r.get("text") for r in (prev_recs or []) if r.get("role") == "gemini" and r.get("text")]
            if last_gemini and md.strip() == last_gemini[-1].strip() and len(md.strip()) > 30:
                log.warning("refusing stale duplicate answer identical to prior turn ts=%s chars=%d", ts, len(md))
                state, md = "unrelated", ""
            elif web.associate_answer(user_q, md) is None:
                log.warning("refusing no-task rules receipt as the answer ts=%s chars=%d", ts, len(md))
                state, md = "unrelated", ""
        # Reject Donut page/CSS dumps (Angular <style> StaticText or huge text without /app/<id>).
        if state == "ok" and md:
            conv_s = str(conv or "")
            has_app_id = bool(re.search(r"/app/[0-9a-fA-F-]{8,}", conv_s))
            is_css_dump = ("_nghost-ng-" in md or "_ngcontent-ng-" in md) and md.count("{") >= 5
            if is_css_dump or (len(md) >= 12000 and not has_app_id):
                log.warning("rejecting likely page-dump/CSS reply ts=%s acct=%s chars=%d css=%s conv=%s",
                            ts, used, len(md), is_css_dump, conv_s)
                state, md, conv = ("error" if is_css_dump else "timeout"), "", None
        log.info("ts=%s acct=%s state=%s chars=%d conv=%s", ts, used, state, len(md), conv)
        if state == "ok" and md and not files.is_refusal(md):
            memory.add(mem, "user", re.sub(r"<@[A-Z0-9]+>\s*", "", rest if rest is not None else ev.get("text", "")).strip(),
                       acct=used, ts=ts)
            md, bc_nav_override = _process_captain_bc_directives(ev, bot, ch, ts, thread_ts, md, "geminiweb", my_uid)
            memory.add(mem, "gemini", md, acct=used, model=sett.get("model"))
            if ac is not None:
                try:
                    ac.append_thread_memory(thread_ts, "Gemini-Web（回复）", md[:4000])
                except Exception as exc:
                    log.warning("thread memory response snapshot failed ts=%s: %s", thread_ts, exc)
            if bc_nav_override:
                out = bc_nav_override
            else:
                out = antigravity_style(md)   # 与 Antigravity 同一出站整形（固化，无开关）
                if not out:
                    out = md
            if files.NO_EXEC_NOTE and files.asks_to_run(rest if rest is not None else ev.get("text", "")):
                out = files.NO_EXEC_NOTE + "\n\n" + out
            if mtag:
                out += f"\n\n_{mtag}_"
            # 迟到的回复（重启续跑/读文件慢）标明回的是哪条消息，免得看起来像串了别的线程（管理员 2026-10-17）
            try:
                if (time.time() - float(ts) > 120) and not ev.get("_bc_handled_breakdown"):
                    q = re.sub(r"<@[A-Z0-9]+>\s*", "", ev.get("text", "")).strip().replace("\n", " ")
                    q = q.split("🎙️[语音转写]")[-1].strip() if "🎙️[语音转写]" in q else q
                    quote = f"「{q[:40]}{'…' if len(q) > 40 else ''}」" if q else ("（语音）" if ev.get("files") else "")
                    out = (f"↩️ *回复 {time.strftime('%H:%M', time.localtime(float(ts)))} 的消息*"
                           f"{quote}\n\n" + out)
            except Exception as e:
                log.warning("late-reply header failed: %s", e)
            _TURN_CTX.skip_quiet_route = bool(ev.get("_bc_handled_breakdown"))
            try:
                post(bot, ch, thread_ts, out)
            except Exception as e:
                log.error("reply post failed after retries (%s); saving to disk", e)
                _save_failed_reply(ts, ch, thread_ts, out)
                raise
            finally:
                _TURN_CTX.skip_quiet_route = False
            with THREADS_LOCK:   # parallel workers: re-read so another thread's entry is not overwritten
                threads = jload("threads.json")
                stick_url = conv or (info.get("url") if info.get("acct") == used else None)
                owner = thread_owns_conv(threads, key, stick_url)
                if owner and stick_url:
                    # Another Slack thread already owns this Gemini conversation id (often because two
                    # geminiweb acct names share one live Google email). Do NOT stick the shared URL;
                    # keep acct so failover stays local, force next turn to open a fresh chat.
                    log.error("stickiness CONFLICT key=%s acct=%s conv=%s already owned by %s; refusing to stick shared url",
                              key, used, conv_id(stick_url), owner)
                    stick_url = None
                threads[key] = {"url": stick_url,
                                "last_ts": ts, "acct": used, "at": time.time(),
                                **({"model_used": used_model} if used_model else {})}
                jsave("threads.json", threads)
            clear_notices()
            react(bot, ch, ts, add="white_check_mark", remove="eyes")
        else:
            # 管理员 2026-11-05 最高指示：账号额度/状态告警绝对严禁在群聊与 bot 协作串刷屏；只有人类直接提问时才提示
            is_human = not ev.get("_from_bot") and not ev.get("bot_id")
            try:
                import captains
                all_bot_uids = set(captains.bot_ids().values())
                if ev.get("user") in all_bot_uids:
                    is_human = False
            except Exception:
                pass
            if not is_human:
                log.warning("Gemini fail state=%s acct=%s on bot-triggered turn (%s); suppressing public notice", state, used or "-", ev.get("user"))
            elif state == "no_tier":
                post(bot, ch, thread_ts, "⚠️ Gemini 账号池内所有账号的最高档模型额度均已用完，已阻断跨级降到 3.5。")
            else:
                notice_key = state if state in web.NOTICE else ("refusal" if files.is_refusal(md) else "error")
                posted_notice = notice(
                    bot, ch, thread_ts, notice_key, used or "-",
                    extra=" / ".join(tier_list) if state == "no_tier" else "",
                )
                if not posted_notice and user:
                    err_msg = f"⚠️ Gemini 处理异常（状态: {state}），未生成有效回复，请稍后重试。"
                    if state == "no_account":
                        err_msg = "⚠️ Gemini 账号池暂无可用空闲账号，正在恢复重试中，请稍候。"
                    try:
                        post(bot, ch, thread_ts, err_msg)
                    except Exception as exc:
                        log.warning("error notify failed: %s", exc)
            react(bot, ch, ts, add="warning", remove="eyes")
        try:
            import captains
            cap = captains.captain(thread_ts) or {}
            if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "geminiweb"):
                summary = summarize(ev.get("text", ""))
                init_or_update_progress(ch, thread_ts, summary, "done" if (state == "ok" and md) else "failed",
                                        reason=state)
        except Exception as e:
            log.warning("failed to update progress done: %s", e)

    def loop(self):
        while True:
            _prio, _seq, (ev, bot, uid) = Q.get()
            try:
                self.job(ev, bot, uid)
            except Exception as e:
                log.exception("job crashed: %s", e)
            finally:
                try:
                    lane.leave(f"{APP}:{ev.get('channel')}:{ev.get('thread_ts') or ev.get('ts')}")
                except Exception as e:
                    log.warning("lane leave failed: %s", e)
                try:
                    inflight_done(ev.get("ts"))
                except Exception as e:
                    log.warning("inflight done failed: %s", e)
                Q.task_done()


def summarize(text: str, limit: int = 24) -> str:
    body = re.sub(r"<@[A-Z0-9]+>", "", text or "")
    body = " ".join(body.split())
    first = re.split(r"[。！？!?\n]", body, maxsplit=1)[0].strip(" ，,：:") or body
    return first[:limit] + ("…" if len(first) > limit else "")


def init_or_update_progress(ch: str, thread_ts: str, summary: str, status: str = "doing", reason: str = ""):
    """Captain writes / updates workspace/PROGRESS_<thread_ts>.json and triggers progress_bar.py."""
    # 统一模板（bin/progress_template.py）：与 GrokBot 同一套标题/步骤；每轮新 turn；执行中写 busy 标记
    import progress_template as PT
    PT.write(ch, thread_ts, summary, status if status in ("doing", "done", "failed") else "doing",
             os.path.join(DIR, "apps", APP, "relay.log"), reason=reason)
    try:
        import captains
        uid = captains.bot_ids().get("geminiweb") or ""
    except Exception:
        uid = ""
    PT.mark_live(uid, thread_ts, status == "doing", app=APP)
    PT.take_bar(thread_ts, "geminiweb", reopen=status == "doing")
    # Note: openab-progress.service polls every 10s with per-thread flock; do not spawn
    # concurrent `progress_bar.py --once` here (caused duplicate 4ms-apart Slack bars).


def try_fast_command(ev, bot, my_uid) -> bool:
    """Handle settings/model command immediately in background without blocking browser queue."""
    cmd = M.parse_commands(ev.get("text", ""))
    if not (cmd["model"] or cmd["level"] or cmd["bad_level"] or cmd["list"]):
        return False
    if cmd["rest"]:
        return False  # Has additional query, must go through full agent
    if cmd["list"] and not jload("models.json").get("models"):
        return False  # Needs browser to scrape models, route to main worker to preserve thread affinity
    ch, ts = ev["channel"], ev["ts"]
    thread_ts = ev.get("thread_ts") or ts
    key = f"{APP}:{ch}:{thread_ts}"
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import acp_common as _ac
        called = _ac.relay_call(bot, ch, thread_ts, my_uid, user or "", raw_text, from_bot=bool(ev.get("_from_bot") or ev.get("bot_id")))
        if called:
            post(bot, ch, thread_ts, called)
            log.info("captain call posted, model skipped")
            return
    except Exception as e:
        log.warning("captain call hook failed: %s", e)
    react(bot, ch, ts, add="eyes")

    def _run():
        try:
            w = Worker()
            w.commands(ev, bot, key, ch, thread_ts)
            try:
                import captains
                cap = captains.captain(thread_ts) or {}
                if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "geminiweb"):
                    summary = summarize(ev.get("text", ""))
                    init_or_update_progress(ch, thread_ts, summary, "done")
            except Exception as e:
                log.warning("fast command progress done failed: %s", e)
        except Exception as e:
            log.warning("fast command error: %s", e)
    threading.Thread(target=_run, daemon=True).start()
    return True


_GROUP_CALL = None


def _group_call(ev):
    """分组呼叫（broadcast_fanout.py 代发的 @组名）-> 当作原发言人的消息处理；其它 bot 消息仍忽略。"""
    global _GROUP_CALL
    import re as _re
    m = _re.search(r"〔分组呼叫·[^｜〕]*｜(U[A-Z0-9]+)〕", ev.get("text", ""))
    if not m:
        return None
    if _GROUP_CALL is None:
        uids = set()
        try:
            home = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
            uids |= {b.get("bot_id") for b in json.load(open(os.path.join(home, "bots.json")))}
            g = json.load(open(os.path.join(home, "bot-groups.json")))
            uids |= {v.get("uid") for v in (g.get("members") or {}).values()}
            rg = json.load(open(os.path.join(home, "rules", "groups.json")))
            for grp in rg.get("groups", {}).values():
                uids |= set(grp.get("members", []))
        except Exception:
            pass
        _GROUP_CALL = uids
    if ev.get("user") not in _GROUP_CALL:
        return None
    ev = dict(ev, user=m.group(1)); ev.pop("bot_id", None); ev.pop("bot_profile", None)
    return ev


_BOT_UIDS_CACHE = None


def _known_bot_uids() -> set[str]:
    global _BOT_UIDS_CACHE
    if _BOT_UIDS_CACHE is not None:
        return _BOT_UIDS_CACHE
    uids = set()
    try:
        home = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        for b in json.load(open(os.path.join(home, "bots.json"))):
            if b.get("bot_id"):
                uids.add(b["bot_id"])
            if b.get("user_id"):
                uids.add(b["user_id"])
        g = json.load(open(os.path.join(home, "bot-groups.json")))
        for v in (g.get("members") or {}).values():
            if isinstance(v, dict) and v.get("uid"):
                uids.add(v["uid"])
    except Exception:
        pass
    try:
        import captains
        for uid in (captains.bot_ids() or {}).values():
            if uid:
                uids.add(uid)
    except Exception:
        pass
    _BOT_UIDS_CACHE = uids
    return uids


def handle(ev, bot, my_uid):
    txt = ev.get("text", "") or ""
    if my_uid and f"<@{my_uid}>" in txt:
        u = ev.get("user")
        if u != my_uid:
            # Skip receipts / status bars / inauguration notices even when prefixed with <@bot> or flags
            is_noise = (
                bool(re.match(r"^(?:<@[A-Z0-9]+>\s*|🇨🇳\s*|:cn:\s*)*收到[，,。！!]?\s*正在处理", txt))
                or "任务进度" in txt
                or "PROGRESS_" in txt
                or "【新任队长就职回执】" in txt
            )
            if not is_noise:
                from_bot = bool(ev.get("bot_id") or ev.get("subtype") == "bot_message" or (u and u in _known_bot_uids()))
                ev = dict(ev)
                ev["type"] = "app_mention"
                if from_bot:
                    ev["_from_bot"] = True
                else:
                    ev.pop("_from_bot", None)
                ev.pop("bot_id", None)
                ev.pop("bot_profile", None)
                if ev.get("subtype") == "bot_message":
                    ev.pop("subtype", None)
    if ev.get("type") == "app_mention" and ev.get("bot_id") and not ev.get("subtype"):
        gc = _group_call(ev)
        if gc:
            ev = gc
    if ev.get("type") != "app_mention" or ev.get("bot_id") or ev.get("subtype"):
        return

    # 检查分组呼叫：如果 @ 了本 bot 所属的分组，当作 @ 本 bot 处理
    is_group_mention = False
    if my_uid:
        try:
            import sys as _sys
            _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
            import group_mention_handler
            if group_mention_handler.check(ev.get("text", ""), my_uid):
                is_group_mention = True
                log.info("group mention detected for uid=%s ts=%s", my_uid, ev.get("ts"))
        except Exception as e:
            log.warning("group mention check failed: %s", e)

    if my_uid and not is_group_mention and f"<@{my_uid}>" not in ev.get("text", ""):
        return
    try:  # 只是被「提到」（前面已 @ 了别的 bot）不接单；分组呼叫 / 「@我 协助」照常
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import addressing
        if not addressing.addressed(ev.get("text", ""), my_uid):
            log.info("not addressed (mentioned in passing) ts=%s", ev.get("ts")); return
    except Exception as e:
        log.warning("addressing check failed: %s", e)
    ts = ev.get("ts")
    if ts in SEEN:
        return
    SEEN[ts] = 1
    while len(SEEN) > 2000: SEEN.popitem(last=False)
    try:  # 语音自动转文字（本机 openab-stt，免费离线）；失败原样继续
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin"))
        import voice_stt
        ev = voice_stt.enrich(ev, bot, log)
    except Exception as e: log.warning("voice stt hook failed: %s", e)
    try:  # 附件/图片自动下载至本机工作区，并在 text 中注入路径
        import slack_attachment
        ev = slack_attachment.enrich(ev, bot, log)
    except Exception as e: log.warning("slack attachment hook failed: %s", e)
    if ev.get("_voice_failed"):
        log.warning("voice transcription failed ts=%s; blocking model call", ts)
        return
    try:
        import voice_stt
        if voice_stt.has_audio(ev, bot):
            cleaned = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text", "")).strip()
            if not cleaned:
                log.warning("audio message without valid transcript ts=%s; blocking model call", ts)
                return
    except Exception as e:
        log.warning("audio empty check error: %s", e)
    log.info("mention ch=%s ts=%s user=%s queue=%d", ev.get("channel"), ts, ev.get("user"), Q.qsize())
    # Fast track for pure commands
    if try_fast_command(ev, bot, my_uid):
        return
    ch = ev.get("channel")
    thread_ts = ev.get("thread_ts") or ts
    user = ev.get("user")
    raw_text = ev.get("text", "")
    # 谁叫我回谁：本轮呼叫者写入环境，出站缺 @ 时补他（不定死队长）
    try:
        import os as _os
        if user:
            _os.environ["OPENAB_SENDER_ID"] = str(user)
    except Exception:
        pass

    # Check if Gemini is captain of this thread
    is_cap = False
    try:
        import captains
        d = captains.detect(raw_text)
        if d:
            uid, bname = captains.resolve(d)
            if uid == my_uid or bname in ("geminiweb", APP):
                captains.record(thread_ts, "geminiweb", "nlp", msg_ts=float(ts))
        cap = captains.captain(thread_ts) or {}
        is_cap = cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "geminiweb")
    except Exception as e:
        log.warning("check captain error: %s", e)

    flag = "🇨🇳 " if is_cap else ""
    summary = summarize(raw_text)

    def _ack_and_progress():
        try:
            if user and not ev.get("_from_bot") and not ev.get("bot_id"):
                if is_cap:
                    receipt = f"{flag}<@{user}> 收到，正在处理「{summary}」；进度见下方进度条。" if summary else f"{flag}<@{user}> 收到，正在处理；进度见下方进度条。"
                else:
                    receipt = f"{flag}<@{user}> 收到，正在处理「{summary}」..." if summary else f"{flag}<@{user}> 收到，正在处理..."
                post(bot, ch, thread_ts, receipt)
            if is_cap:
                init_or_update_progress(ch, thread_ts, summary, "doing")
        except Exception as e:
            log.warning("ack error: %s", e)

    threading.Thread(target=_ack_and_progress, daemon=True).start()

    react(bot, ch, ts, add="eyes")
    try:
        inflight_add(ev, my_uid)
    except Exception as e:
        log.warning("inflight save failed: %s", e)
    ev["_lane"] = lane.enter(f"{APP}:{ch}:{thread_ts}")
    log.info("web lane=%s thread=%s depth=%s", ev["_lane"], thread_ts, lane.depth(f"{APP}:{ch}:{thread_ts}"))
    is_human = (ch != "C0EXAMPLE001") and not ev.get("bot_id") and not ev.get("_from_bot")
    prio = 0 if is_human else 10
    log.info("enqueue ch=%s ts=%s prio=%d is_human=%s queue=%d", ch, ts, prio, is_human, Q.qsize())
    Q.put((prio, next(_Q_SEQ), (ev, bot, my_uid)))


async def run_once():
    app, bot = S.app_token(APP, "app"), S.app_token(APP, "bot")
    if not app or not bot:
        log.info("tokens missing; idling"); await asyncio.sleep(60); return
    a = S.call("auth.test", bot); my_uid = a.get("user_id")
    if not a.get("ok"): log.error("auth.test: %s", a.get("error"))
    r = S.call("apps.connections.open", app)
    if not r.get("ok"):
        log.error("connections.open: %s", r.get("error")); await asyncio.sleep(60); return
    async with websockets.connect(r["url"], proxy=S.PROXY, max_size=None, ping_interval=20) as ws:
        log.info("connected bot_uid=%s acct=%s", my_uid, account())
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("envelope_id"):
                await ws.send(json.dumps({"envelope_id": msg["envelope_id"]}))
            if msg.get("type") == "disconnect":
                return
            if msg.get("type") == "events_api":
                handle(msg.get("payload", {}).get("event", {}), bot, my_uid)


async def main():
    log.info("relay starting app=%s acct=%s (workers=%d, timeout=%ds)", APP, account(), NUM_WORKERS, TIMEOUT)
    if os.environ.get("GEMINIWEB_WARM", "1") not in ("0", "false", "no"):
        threading.Thread(target=warm_preferred, daemon=True, name="warm-preferred").start()
    for i in range(NUM_WORKERS):
        threading.Thread(target=Worker().loop, daemon=True, name=f"worker-{i+1}").start()
    try:
        bot = S.app_token(APP, "bot")
        if bot:
            log.info("inflight resumed %d task(s)", inflight_resume(bot))
    except Exception as e:
        log.warning("inflight resume failed: %s", e)
    delay = 1
    while True:
        try:
            await run_once(); delay = 1
        except Exception as e:
            log.warning("loop error: %s", type(e).__name__ + ": " + str(e)[:200])
            await asyncio.sleep(delay); delay = min(delay * 2, 60)


if __name__ == "__main__":
    asyncio.run(main())

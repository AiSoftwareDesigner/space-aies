#!/usr/bin/env python3
"""ChatGPT-web Slack relay (Socket Mode). One process per Slack app: relay.py --app chatgpt-web1
(unit openab-chatgptweb@chatgpt-web1). The app's ChatGPT account comes from config.json
({app: account}); all browser work runs on ONE worker thread (one browser per account)."""
import argparse, signal, asyncio, collections, concurrent.futures, itertools, json, logging, os, queue, re, subprocess, sys, threading, time
import websockets
import slackapi as S
import web
import web_lane as lane
import thread_sessions as tsess
import lane_colors as lcolors
import files
# import agyreader (disabled by default in DSH architecture; opt-in via OPENAB_LEGACY_AGY_READER=1)
import gpool
import memory
import convs
import models as M
import time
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
ap.add_argument("--app", default="chatgpt-web1")
APP = ap.parse_args().app if __name__ == "__main__" else "chatgpt-web1"
STATE = os.path.join(DIR, "state")
os.makedirs(STATE, exist_ok=True)
os.makedirs(os.path.join(DIR, "apps", APP), exist_ok=True)
logging.basicConfig(filename=os.path.join(DIR, "apps", APP, "relay.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s [" + APP + "] %(message)s")
log = logging.getLogger("relay")
SEEN, Q, NAMES = collections.OrderedDict(), queue.PriorityQueue(), {}
_Q_SEQ = itertools.count()


def _event_priority(ev: dict) -> int:
    """Human non-BC (0) > non-BC bot (1) > #bot-backchannel background (2)."""
    ch = str((ev or {}).get("channel") or "")
    if ch == lane.BACKCHANNEL_CH:
        return 2
    if (ev or {}).get("bot_id") or (ev or {}).get("_from_bot"):
        return 1
    return 0


def _enqueue(ev: dict, bot, uid) -> None:
    Q.put((_event_priority(ev), next(_Q_SEQ), ev, bot, uid))

SHUTTING_DOWN = False
ACTIVE_TASKS = set()
ACTIVE_LOCK = threading.Lock()

def _sigterm_handler(signum, frame):
    global SHUTTING_DOWN
    try:
        log.info("SIGTERM/SIGINT received (signal=%s), starting graceful shutdown...", signum)
    except Exception:
        pass
    SHUTTING_DOWN = True
    t0 = time.time()
    # 最多等待 60 秒让在途任务答完并发布回 Slack
    while time.time() - t0 < 60:
        with ACTIVE_LOCK:
            active_count = len(ACTIVE_TASKS)
        if active_count == 0:
            break
        time.sleep(0.5)
    sys.exit(0)

try:
    signal.signal(signal.SIGTERM, _sigterm_handler)
    signal.signal(signal.SIGINT, _sigterm_handler)
except Exception:
    pass

SEEN_LOCK = threading.Lock()


_PRE_OK = re.compile(
    r"^(ls|cat|head|tail|wc|grep|rg|find|du|df|pwd|stat|file|tree|"
    r"git\s+(status|log|diff|show|rev-parse)|systemctl\s+status|"
    r"python3?\s+-V|node\s+-v|uname|whoami|date|hostname|free|uptime|ps)\b")


def local_prefetch(text: str, acc, log=None, limit=3) -> str:
    """把用户消息里反引号包住的只读命令在主机上真跑一遍，返回格式化输出。

    只在命令是只读白名单（ls/cat/head/wc/grep/systemctl status…）时执行，最多 limit 条；
    真正的写入/危险命令仍然只走模型 ```tool 通道 + files.Access 的权限校验。
    """
    got = []
    for m in re.finditer(r"`([^`\n]{2,220})`", text or ""):
        cmd = m.group(1).strip()
        if not _PRE_OK.match(cmd):
            continue
        try:
            out = acc.run(cmd)
        except Exception as e:
            out = f"(执行失败: {e})"
        out = (out or "").strip()
        if len(out) > 1200:
            out = out[:1200] + "…"
        got.append(f"$ {cmd}\n{out}")
        if len(got) >= limit:
            break
    return "\n\n".join(got)


def _seen_path() -> str:
    return os.path.join(STATE, f"seen-{APP}.json")


def _seen_on_disk(ts) -> bool:
    """跨进程去重：重启后 Socket Mode 不会重放，但 catch-up 会重扫历史，
    光靠内存 SEEN 会把已经答过的消息再答一遍（2026-11-02 实测重复回帖）。"""
    if not ts:
        return False
    try:
        return str(ts) in (jload(_seen_path()) or {})
    except Exception:
        return False


def _mark_seen_disk(ts):
    if not ts:
        return
    try:
        cur = jload(_seen_path()) or {}
        if not isinstance(cur, dict):
            cur = {}
        cur[str(ts)] = int(time.time())
        if len(cur) > 3000:
            for k in sorted(cur, key=lambda k: cur.get(k) or 0)[:1000]:
                cur.pop(k, None)
        jsave(_seen_path(), cur)
    except Exception:
        pass
NOTICE_COOLDOWN = 6 * 3600
TIMEOUT = int(os.environ.get("CHATGPTWEB_TIMEOUT", os.environ.get("GEMINIWEB_TIMEOUT", "180")))
HIGH_TIMEOUT = int(os.environ.get("CHATGPTWEB_TIMEOUT_HIGH", os.environ.get("GEMINIWEB_TIMEOUT_HIGH", "420")))   # 「高/非常细致」思考更久，120s 会误判超时


def turn_timeout(level):
    return max(TIMEOUT, HIGH_TIMEOUT) if str(level or "").lower() in ("high", "高") else TIMEOUT

# 多个处理线程：不同账号可并行；同一账号、同一消息串各自排队（管理员 2026-10-17 修法 2）
NUM_WORKERS = int(os.environ.get("GEMINIWEB_WORKERS", "64"))
THREAD_LOCKS = collections.defaultdict(threading.Lock)
_BUNDLE_SLOTS = collections.defaultdict(lambda: threading.BoundedSemaphore(16))
THREADS_LOCK = threading.Lock()
OWN_ACCT_WAIT = int(os.environ.get("GEMINIWEB_OWN_ACCT_WAIT", "900"))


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
        # 彻底移除令用户误解的「ChatGPT 重启打断」报错播报，静默放入队列续跑补发即可
        log.info("inflight resume task ts=%s silently", ts)
        _enqueue(ev, bot, rec.get("uid")); n += 1
        log.info("inflight resume ts=%s", ts)
        # 重启续跑也要重开本轮进度条 + busy 标记，否则续跑期间进度条一直显示「⏸ 本轮已结束」、沿用上一轮时间
        try:
            import captains
            tts = ev.get("thread_ts") or ts
            cap = captains.captain(tts) or {}
            uid = rec.get("uid") or ""
            if cap.get("user_id") == uid or cap.get("name") in (APP, f"<@{uid}>", "chatgptweb"):
                init_or_update_progress(ev["channel"], tts, summarize(ev.get("text", "")), "doing")
        except Exception as e:
            log.warning("inflight progress reopen failed: %s", e)
    return n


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

def thread_fence(thread_ts: str) -> str:
    """Hard isolation so shared ChatGPT accounts cannot 串台 across Slack threads."""
    ts = str(thread_ts or "").strip() or "unknown"
    return (
        f"【线程隔离】你当前只服务 Slack thread_ts={ts}。"
        "禁止读取/引用其他 thread_ts 的 COLLAB_/PROGRESS_/THREAD_*_MEMORY 文件或继续其他消息串的任务。"
        "用户若只说短指令（如「版本发布」），只按本线程已有上下文理解；本线程没有相关上下文就直接问清，"
        "绝不要挪用其他消息串的交付物。"
    )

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
    out = re.sub(r"(?:^|\s)tool\s*`[^`]+`", "", out, flags=re.I).strip() or out
    out = join_bare_markers(out)
    if RICH:
        out = RICH.strip_lang_labels(out)   # 网页代码块头的「Plaintext / C++ / Mermaid」标签不再漏成正文
    if AC:
        try:
            out = AC.strip_narration(out)
        except Exception:
            pass
    return out.strip() or raw


def chatgpt_flag(text: str, thread_ts=None) -> str:
    """slack_format.normalize 按「当前 bot」加/去 🇨🇳，但 ChatGPT-Web 不在 openab 里，识别不出自己，会把旗全去掉；
    这里按本条消息所在线程 + 本 bot（chatgptweb）重新判定：是队长就恰好一面旗，与 Antigravity 一致。"""
    if CAP and thread_ts and text:
        try:
            t = CAP.flag(text, ts=str(thread_ts), me="chatgptweb")
            # 旗后紧跟 ### 标题时标题会失效：旗单独一行
            return re.sub(r"^(🇨🇳) (#{1,6} )", r"\1\n\n\2", t, count=1)
        except Exception:
            pass
    return text



def egress_mention_translate(text: str) -> str:
    """Plain @Name -> Slack native <@U…> (shared normalizer)."""
    if not text:
        return text
    try:
        import sys, os
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import mention_normalize as mn
        return mn.normalize_mentions(text)
    except Exception:
        # minimal fallback
        rules = [
            (r"(?<!<)@Antigravity(?:-leishen)?\b", "<@U0EXAMPLE001>"),
            (r"(?<!<)@Cursor(?:-leishen)?\b", "<@U0EXAMPLE003>"),
            (r"(?<!<)@Claude(?:-leishen)?\b", "<@U0EXAMPLE004>"),
            (r"(?<!<)@ChatGPT(?:-leishen|-Codex-New)?\b", "<@U0EXAMPLE002>"),
            (r"(?<!<)@Gemini(?:-leishen|-Web)?\b", "<@U0EXAMPLE005>"),
            (r"(?<!<)@WorkBuddy(?:-leishen)?\b", "<@U0EXAMPLE007>"),
        ]
        import re as _re
        out = text
        for pat, rep in rules:
            out = _re.sub(pat, rep, out, flags=_re.I)
        return out


def to_slack(md, thread_ts=None):
    if md:
        md = egress_mention_translate(md)
    if F:
        md = chatgpt_flag(F.normalize(md), thread_ts)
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
            part = _cap.flag(part, ts=str(thread_ts or ""), me="chatgptweb")
        except Exception:
            pass

        if RICH:
            try:
                part = RICH.to_md_block(part)   # normalize 产出的 *x* 在 markdown 块里是斜体 -> **x**；紧凑列表
            except Exception as e:
                log.warning("to_md_block failed: %s", e)
        plain_fallback = re.sub(r"\[([^\]\n]{1,48})\]\(https?://chatgpt\.com/[^)\s]+\)", r"\1", part)
        r = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": plain_fallback[:3000], "blocks": [{"type": "markdown", "text": part}], "unfurl_links": False})
        if not r.get("ok"):  # fallback: plain mrkdwn text
            log.warning("markdown post failed: %s", r.get("error"))
            r2 = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": part[:39000], "unfurl_links": False})
            if not (r2 or {}).get("ok"):
                log.error("plain mrkdwn fallback failed: %s", (r2 or {}).get("error"))
                raise RuntimeError(f"slack_post_fallback_failed:{(r2 or {}).get('error')}")
            if not (r2 or {}).get("ts"):
                log.error("plain mrkdwn fallback ok but empty ts")
                raise RuntimeError("slack_post_fallback_empty_ts")


def _upload_png(bot, ch, thread_ts, png, title):
    """本 app 没有 files:write 时（missing_scope）暂借 Antigravity 的 token 上传，图照样插在原位置。"""
    agy_tok_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "agy-bot.token")
    for tok in (bot, S.read_secret(agy_tok_path)):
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
    _root = _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))
    _bin = _os.path.join(_root, "bin")
    if _bin not in _sys.path:
        _sys.path.insert(0, _bin)
    import slack_image_upload as _up
    agy_tok = S.read_secret(_os.path.join(_root, "agy-bot.token"))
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


_PROACTIVE_DMABUF_FILES = (
    "/data/workshop-debian/linux/drivers/dma-buf/dma-heap.c",
    "/data/workshop-debian/linux/drivers/dma-buf/dma-buf.c",
    "/data/workshop-debian/linux/drivers/dma-buf/Makefile",
    "/data/workshop-debian/linux/include/uapi/linux/dma-heap.h",
)
_PROACTIVE_SKILL_FILES = (
    ("human-centric-code-reading", "/home/ubuntu/ai-group-chat/team/skills/human-centric-code-reading/SKILL.md"),
    ("code-explainer-3d", "/home/ubuntu/ai-group-chat/team/skills/code-explainer-3d/SKILL.md"),
    ("code-graph", "/home/ubuntu/ai-group-chat/team/skills/code-graph/SKILL.md"),
)


def _strip_yaml_frontmatter(md_text: str) -> str:
    s = (md_text or "").strip()
    if s.startswith("---"):
        parts = s.split("\n---", 1)
        if len(parts) == 2:
            return parts[1].strip()
    return s


def _read_numbered_slice(path: str, start_line: int, end_line: int) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        out = []
        for idx in range(max(1, start_line), min(len(lines), end_line) + 1):
            out.append(f"L{idx}: {lines[idx - 1]}")
        return "\n".join(out)
    except OSError:
        return ""


def _proactive_skill_and_source_hint(user_text: str) -> tuple[str, list[str]]:
    """Inline full local SKILL.md bodies & kernel excerpts so ChatGPT never asks Slack Captain for local skills."""
    t = user_text or ""
    want_skill = bool(re.search(r"代码讲解|reading.*skill|explainer.*skill|找?队长要.*skill|讲解.*skill|\bskill\b|3D|三维|交互模型", t, re.I))
    want_dmabuf = bool(re.search(r"dma[-_ ]?buf|dma[-_ ]?heap|dmabuf|cdev|devtmpfs|file_operations|fops|ioctl", t, re.I))
    if not (want_skill or want_dmabuf):
        return "", []
    blocks = []
    paths_used = []
    if want_skill:
        avail_skills = [(nm, p) for nm, p in _PROACTIVE_SKILL_FILES if os.path.isfile(p)]
        if avail_skills:
            blocks.append(
                "【宿主已在雷神本机实读并直接递交以下完整 Skill 正文（并非节选，无需向 Slack 队长私聊索要或让用户上传 SKILL.md；如需扩展细节可再发 ```tool READ）】\n"
                + "\n".join(f"- {nm}: `{p}`" for nm, p in avail_skills)
            )
            skill_map = dict(avail_skills)
            hc_p = skill_map.get("human-centric-code-reading")
            if hc_p:
                try:
                    with open(hc_p, "r", encoding="utf-8", errors="replace") as _hcf:
                        hc_body = _strip_yaml_frontmatter(_hcf.read())
                    blocks.append("【完整 Skill 正文 · human-centric-code-reading/SKILL.md】\n" + hc_body)
                    paths_used.append("team/skills/human-centric-code-reading/SKILL.md (完整)")
                except OSError:
                    pass
            d3_p = skill_map.get("code-explainer-3d")
            if d3_p and re.search(r"3D|三维|交互模型|可视化|dma[-_ ]?buf|dma[-_ ]?heap", t, re.I):
                try:
                    with open(d3_p, "r", encoding="utf-8", errors="replace") as _d3f:
                        d3_body = _strip_yaml_frontmatter(_d3f.read())
                    d3_cap = 1750 if want_dmabuf else 6800
                    if len(d3_body) <= d3_cap:
                        blocks.append("【完整 Skill 正文 · code-explainer-3d/SKILL.md】\n" + d3_body)
                    else:
                        blocks.append(
                            "【核心设计规范 · code-explainer-3d/SKILL.md（含关键规范）】\n"
                            + d3_body[:d3_cap].rstrip()
                            + f"\n（构建与校验细则见 `{d3_p}`，需要时可用 `READ {d3_p} 55-113`）"
                        )
                    paths_used.append("team/skills/code-explainer-3d/SKILL.md")
                except OSError:
                    pass
    if want_dmabuf:
        avail_src = [p for p in _PROACTIVE_DMABUF_FILES if os.path.exists(p)]
        if avail_src:
            blocks.append(
                "【本机 DMA-BUF / dma-heap Linux 内核源码真实路径与实读关键片段（可用 ```tool READ 继续核对任意行）】\n"
                + "\n".join(f"- `{p}`" for p in avail_src)
            )
            mk = "/data/workshop-debian/linux/drivers/dma-buf/Makefile"
            if os.path.isfile(mk):
                mk_txt = _read_numbered_slice(mk, 1, 30)
                if mk_txt:
                    blocks.append(f"【已实读 · {mk}】\n{mk_txt}")
                    paths_used.append("dma-buf/Makefile")
            dh = "/data/workshop-debian/linux/drivers/dma-buf/dma-heap.c"
            if os.path.isfile(dh):
                # Core struct + open + fops + cdev_add/device_create + devnode/init (verified ranges)
                dh_top = _read_numbered_slice(dh, 40, 56)
                dh_open = _read_numbered_slice(dh, 197, 215)
                dh_fops = _read_numbered_slice(dh, 304, 313)
                dh_add = _read_numbered_slice(dh, 417, 442)
                dh_init = _read_numbered_slice(dh, 473, 495)
                excerpt = "\n...\n".join(x for x in (dh_top, dh_open, dh_fops, dh_add, dh_init) if x)
                if excerpt:
                    blocks.append(f"【已实读关键源码段 · {dh}（其余行可 READ {dh} 1-495）】\n{excerpt[:2050]}")
                    paths_used.append("dma-buf/dma-heap.c")
    return "\n\n".join(blocks), paths_used


def _compact_captain_skill_hints(user_text: str, is_cap: bool, ts: str) -> str:
    """Concise, token-safe Captain & Skill reminders guaranteed not to overflow protected_parts."""
    parts = []
    if is_cap:
        parts.append(
            "【队长履职硬门禁】先真实读懂需求与源码，禁止编造；交付文件(.md/.html/.pdf/.png)必须作为真实文件交付；"
            "接任队长不复述前任过期进度；带队解读内核/驱动时按 human-centric-code-reading 思路（Makefile先导+血统切分+fops/struct/1:N+有无对比+时序逆序+主动排雷）与 code-explainer-3d 产出高质量结果。"
        )
    t = user_text or ""
    if re.search(r"读代码|看代码|阅读代码|分析代码|调研.{0,20}代码|改代码|调用链|底层驱动|dma[-_ ]?heap|devtmpfs|cdev", t, re.I):
        parts.append("【必读技能约束】涉及源码解读请优先借助 DSH 工具真实 READ/GREP 源码（并参考 team/skills/human-centric-code-reading/SKILL.md 与 team/skills/code-graph/SKILL.md）。")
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
                f"你的身份：{'本场法定队长 chatgpt-web1-leishen (<@' + str(my_uid) + '>)' if is_cap else '团队成员'}；本场成员：{roster_s or '（按需协同）'}",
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

        # Case 2: Human origin thread — open awaiting_breakdown BC and have ChatGPT issue the REAL breakdown!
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
            f"【已开启 #bot-backchannel 团队协作串】你的身份：本场唯一法定队长 chatgpt-web1-leishen (<@{my_uid}>)。",
            f"协作串信息：thread_ts={bc_ts} link={opened.get('link')} 目录={folder} kind={kind} phase={phase}",
            f"本场团队成员（发入协作串后由队长 @ 分工）：{roster_s or '（见线程指定）'}",
            _compact_captain_skill_hints(q_text or "", True, thread_ts),
        ]
        if phase == _bc.PHASE_AWAITING_BREAKDOWN:
            lines.append(
                "【核心铁律 · 真实理解需求后由队长本人发布真实拆解】\n"
                "目前协作串正处于 `awaiting_breakdown`（系统尚未替你乱发模板，也尚未 @ 催促成员）。\n"
                "1. 你**必须先真实研读管理员需求与本机源码**（需要读文件请直接使用本轮提供的简报或输出 ` ```tool ` READ/GREP/FIND 块；严禁未看源码就编造拆解！）。\n"
                "2. 看懂需求与代码架构后，请在你的最终回复末尾**必须附加**如下机读块（至少 2 条与管理员真实需求、源码路径/函数、成员分工强相关的子任务）：\n"
                "[[BC_BREAKDOWN]]\n"
                "子任务1：<紧扣管理员需求与真实源码对象的第1项子任务及建议成员分工>\n"
                "子任务2：<紧扣管理员需求与真实源码对象的第2项子任务及验收重点>\n"
                "[[/BC_BREAKDOWN]]\n"
                "3. 宿主会自动将你在 `[[BC_BREAKDOWN]]` 中的真实拆解发布到上述 `#bot-backchannel` 协作串并 @ 通知团队成员补充/质询，同时只向管理员主线程汇报简洁的三段式导航卡片（不提前把未定稿长文直接堆到人类频道）。"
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
            # First accept strict prefix
            parsed = _bc.parse_breakdown(ln)
            if parsed:
                for p in parsed:
                    if p not in out:
                        out.append(p)
                continue
            is_struct = bool(re.match(r"^(?:#{1,6}\s+|[-*•]\s+|\d+[.)、．]\s+)", ln))
            if structured_only and not is_struct:
                continue
            # Also accept markdown headings / numbered / bulleted items inside Captain reply or tag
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
        # Build body with `子任务：` so backchannel.post_breakdown keeps any leading analysis note intact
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

    # Last-resort fallback only if Captain output had <2 usable items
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

    # Refresh authoritative state from disk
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

def _extract_short_project_id(project_url: str = "", conv: str = "") -> str:
    """Extract compact ChatGPT Project identifier (e.g. g-p-6b0951c9) from project or conv URL."""
    for u in (project_url, conv):
        m = re.search(r"/g/(g-p-[a-zA-Z0-9]+)", str(u or ""))
        if m:
            return m.group(1)[:12]
    return ""


def _lane_colors_path() -> str:
    return os.path.join(STATE, f"lane-colors-{APP}.json")


def _lookup_bc_topic(thread_ts: str) -> str:
    """Read cleaned topic title/human_text from state/backchannel.json for a BC or origin thread."""
    try:
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        if bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        import backchannel as _bc
        entry = _bc._find_entry(_bc.load(), str(thread_ts or "")) or {}
        if not entry:
            return ""
        raw_t = str(entry.get("human_text") or entry.get("title") or "").strip()
        if hasattr(_bc, "_clean_human_task_title"):
            raw_t = _bc._clean_human_task_title(raw_t, fallback="", max_len=36) or raw_t
        return lcolors.summarize_semantic_title(raw_t, fallback="", max_len=16)
    except Exception:
        return ""


def _unique_project_name_for_acct(threads: dict, project_key: str, acct: str, base_name: str) -> str:
    """Guarantee distinct human-readable Project names per Slack thread on the same ChatGPT account."""
    clean = lcolors.sanitize_badge_label(base_name, max_len=20) or "对话项目"
    if not acct:
        return clean
    used = set()
    prefix = f"{APP}:"
    for k, rec in (threads or {}).items():
        if k == project_key or not isinstance(rec, dict) or not str(k).startswith(prefix):
            continue
        same_acct = (rec.get("acct") == acct) or bool((rec.get("projects") or {}).get(acct))
        if same_acct and rec.get("project_name"):
            used.add(str(rec.get("project_name")).strip())
    if clean not in used:
        return clean
    n = 2
    while f"{clean}({n})" in used:
        n += 1
    return f"{clean}({n})"


def _derive_thread_project_name(
    threads: dict,
    project_key: str,
    pinfo: dict | None,
    ch: str,
    thread_ts: str,
    msgs: list | None = None,
    raw_text: str = "",
    acct: str = "",
) -> str:
    """Summarize 1:1 Project name from the origin Slack thread content (never raw timestamp digits)."""
    existing = str((pinfo or {}).get("project_name") or "").strip()
    if existing and not lcolors.is_placeholder_name(existing):
        return existing
    base = ""
    if ch == lane.BACKCHANNEL_CH:
        base = _lookup_bc_topic(thread_ts)
    if not base and msgs:
        for m in msgs:
            if not isinstance(m, dict) or m.get("bot_id"):
                continue
            txt = str(m.get("text") or "").strip()
            if not txt or txt.startswith("收到"):
                continue
            cand = lcolors.summarize_semantic_title(txt, fallback="", max_len=18)
            if cand and not lcolors.is_placeholder_name(cand):
                base = cand
                break
    if not base:
        base = lcolors.summarize_semantic_title(raw_text, fallback="对话项目", max_len=18)
    return _unique_project_name_for_acct(threads, project_key, acct, base or "对话项目")


def _derive_session_name(
    pinfo: dict | None,
    ch: str,
    thread_ts: str,
    slot: str | None,
    bp_lbl: str,
    raw_text: str,
    acct: str = "",
    project_name: str = "",
) -> str:
    """Summarize semantic Session name for main, bypass, or #bot-backchannel /c/ conversations."""
    if ch == lane.BACKCHANNEL_CH:
        topic = _lookup_bc_topic(thread_ts) or lcolors.summarize_semantic_title(project_name or raw_text, fallback="协作拆解", max_len=12)
        return lcolors.sanitize_badge_label(f"BC·{topic}", max_len=18)
    if slot:
        lbl = str(bp_lbl or "").strip()
        if lbl and not lcolors.is_placeholder_name(lbl) and not lbl.startswith("旁路"):
            clean_lbl = lcolors.sanitize_badge_label(lbl, max_len=14)
            return clean_lbl if clean_lbl.startswith("旁路") else lcolors.sanitize_badge_label(f"旁路·{clean_lbl}", max_len=18)
        topic = lcolors.summarize_semantic_title(raw_text, fallback="", max_len=13)
        if topic and not lcolors.is_placeholder_name(topic):
            return lcolors.sanitize_badge_label(f"旁路·{topic}", max_len=18)
        return lcolors.sanitize_badge_label(lbl or slot or "旁路会话", max_len=18)
    saved_map = (pinfo or {}).get("session_names") or {}
    saved = str(saved_map.get(acct) or "").strip() if isinstance(saved_map, dict) and acct else ""
    if saved and not lcolors.is_placeholder_name(saved):
        return saved
    topic = lcolors.summarize_semantic_title(raw_text, fallback="", max_len=16)
    if topic and not lcolors.is_placeholder_name(topic):
        return topic
    return project_name or "主线会话"


def _format_entity_pill(kind_label: str, info: dict, pending_text: str = "", pending_swatch: str = "⬜") -> str:
    if info and (info.get("name") or info.get("code")):
        swatch = info.get("swatch") or pending_swatch
        url = info.get("url") or ""
        name = str(info.get("name") or "").strip()
        if name and not lcolors.is_placeholder_name(name):
            tag = name
        else:
            code = info.get("code") or ("P?" if kind_label == "项目" else "S?")
            tail = info.get("tail") or ""
            tag = f"{code}·{tail}" if tail else code
        ref = f"<{url}|{tag}>" if url else tag
        return f"【{swatch} {kind_label} {ref}】"
    if pending_text:
        return f"【{pending_swatch} {kind_label} `{pending_text}`】"
    return ""


def _build_lane_badge(
    used: str = "",
    slot: str | None = None,
    bp_lbl: str = "",
    conv: str = "",
    project_url: str = "",
    pending_acct: str = "",
    pending_proj: str = "",
    pending_conv: str = "新建",
    project_name: str = "",
    session_name: str = "",
) -> str:
    """Build unified top badge with deterministic color swatches & semantic names for Project and Session."""
    vis = lcolors.resolve_visuals(
        _lane_colors_path(),
        project_url=project_url,
        conv=conv,
        project_name=project_name,
        session_name=session_name,
    )
    acct_disp = used or pending_acct
    meta = []
    if acct_disp:
        meta.append(f"`{acct_disp}`")
    proj_pill = _format_entity_pill(
        "项目",
        vis.get("project") or {},
        pending_text=(project_name or pending_proj),
        pending_swatch="⬜",
    )
    if proj_pill:
        meta.append(proj_pill)
    sess_pill = _format_entity_pill(
        "会话",
        vis.get("session") or {},
        pending_text=(session_name or pending_conv),
        pending_swatch="⚪",
    )
    if sess_pill:
        meta.append(sess_pill)
    meta_s = " · ".join(meta)
    if slot:
        lbl = bp_lbl or slot
        return f"🔀 *旁路* `{lbl}` · {meta_s}" if meta_s else f"🔀 *旁路* `{lbl}`"
    return f"📌 *主路* · {meta_s}" if meta_s else "📌 *主路*"


def _resolve_project_key(threads: dict, ch: str, thread_ts: str, msgs: list | None = None) -> str:
    """Inherit human origin thread Project key when running inside #bot-backchannel."""
    own_key = f"{APP}:{ch}:{thread_ts}"
    if ch != lane.BACKCHANNEL_CH:
        return own_key
    origin_ts = ""
    try:
        if ac and hasattr(ac, "_bc_origin_ts"):
            origin_ts = str(ac._bc_origin_ts({"channel_id": ch, "thread_ts": thread_ts}) or "")
            if origin_ts == str(thread_ts):
                origin_ts = ""
    except Exception:
        origin_ts = ""
    if not origin_ts and msgs:
        for m in msgs[:4]:
            mm = re.search(r"thread_ts=(\d+\.\d+)", str((m or {}).get("text") or ""))
            if mm:
                origin_ts = mm.group(1)
                break
    if origin_ts:
        prefix = f"{APP}:"
        suffix = f":{origin_ts}"
        for k in (threads or {}):
            if isinstance(k, str) and k.startswith(prefix) and k.endswith(suffix) and f":{lane.BACKCHANNEL_CH}:" not in k:
                return k
    return own_key


def _lookup_ack_lane_hint(ch: str, thread_ts: str, pmode: str, plabel: str, raw_text: str = "") -> str:
    """Read existing thread binding (read-only) so immediate ack displays semantic acct/project/session."""
    try:
        with THREADS_LOCK:
            threads = jload("threads.json") or {}
        pkey = _resolve_project_key(threads, ch, thread_ts)
        rec = threads.get(pkey) or {}
        acct = str(rec.get("acct") or "").strip()
        if not acct and isinstance(rec.get("convs"), dict):
            for k in rec["convs"].keys():
                if k:
                    acct = str(k)
                    break
        proj_url = str((tsess.project_url(rec, acct) if acct else "") or rec.get("project_url") or "")
        conv_url = ""
        bp_disp = plabel
        if pmode == "bypass":
            if acct:
                norm_target = tsess._norm_label(plabel) if plabel else ""
                for bp in tsess.bypass_list(rec, acct):
                    bp_lbl = str((bp or {}).get("label") or "")
                    if ch == lane.BACKCHANNEL_CH and bp_lbl in (f"bc:{thread_ts}", plabel):
                        conv_url = str((bp or {}).get("url") or "")
                        bp_disp = bp_lbl
                        break
                    if norm_target and tsess._norm_label(bp_lbl) == norm_target:
                        conv_url = str((bp or {}).get("url") or "")
                        bp_disp = bp_lbl
                        break
        else:
            conv_url = str((convs.entry(rec, acct)[0] if acct else "") or rec.get("url") or "")
        proj_name = _derive_thread_project_name(threads, pkey, rec, ch, thread_ts, msgs=None, raw_text=raw_text, acct=acct)
        sess_name = _derive_session_name(
            rec, ch, thread_ts, ("ack" if pmode == "bypass" else None), bp_disp, raw_text, acct=acct, project_name=proj_name
        )
        return _build_lane_badge(
            used=acct,
            slot=("ack" if pmode == "bypass" else None),
            bp_lbl=(sess_name if pmode == "bypass" else (bp_disp or "旁路会话")),
            conv=conv_url,
            project_url=proj_url,
            pending_acct="待轮询",
            pending_proj=proj_name or "新项目",
            pending_conv=sess_name or "新会话",
            project_name=proj_name,
            session_name=sess_name,
        )
    except Exception:
        fallback_lbl = lcolors.summarize_semantic_title(raw_text, fallback="新任务", max_len=14)
        if pmode == "bypass":
            return f"🔀 *旁路* `{plabel or fallback_lbl}` · `待确认` · 【⬜ 项目 `{fallback_lbl}`】"
        return f"📌 *主路* · `待确认` · 【⬜ 项目 `{fallback_lbl}`】"


def _prepend_lane_badge(out: str, badge: str, user: str = "") -> str:
    """Prepend caller mention + lane badge without breaking CommonMark emphasis delimiters."""
    caller = str(user or "").strip()
    body = str(out or "")
    if caller:
        done_pfx = f"✅ 完成 <@{caller}>"
        if body.startswith(done_pfx):
            rest = body[len(done_pfx):].lstrip("\n ")
            return f"{done_pfx} · {badge}\n\n{rest}" if rest else f"{done_pfx} · {badge}"
        return f"<@{caller}> {badge}\n\n{body}"
    return f"{badge}\n\n{body}"


def post(bot, ch, thread_ts, md, sender_id: str = ""):
    """文字 -> 图 -> 文字 按原顺序发：正文 ![alt](url) 真图下载上传；```mermaid 与 ASCII 字符画渲染成 PNG。"""
    if not getattr(_TURN_CTX, "skip_quiet_route", False):
        md, swallowed = _route_team_quiet(bot, ch, thread_ts, md, "chatgptweb")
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
            "sender_id": str(sender_id or getattr(_TURN_CTX, "sender_id", "") or os.environ.get("OPENAB_SENDER_ID") or ""),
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
        _root = _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))
        _bin = _os.path.join(_root, "bin")
        if _bin not in _sys.path:
            _sys.path.insert(0, _bin)
        import slack_image_upload as _up
        _agy_tok = S.read_secret(_os.path.join(_root, "agy-bot.token"))
        _skip_files = getattr(_TURN_CTX, "uploaded_files", None)
        md = _up.deliver_reply_files(md or "", bot, ch, thread_ts, log=log.warning, fallback_token=_agy_tok or "", skip_paths=_skip_files if isinstance(_skip_files, set) else None)
    except Exception as e:
        log.warning("deliver_reply_files failed: %s", e)
    try:
        segs = RICH.segments(md) if RICH else [("text", md)]
    except Exception as e:
        log.warning("segments failed: %s", e); segs = [("text", md)]
    # Defer local_file attachments to upload after text/inline visuals so trailing footers (e.g. model tag) stay attached to the main reply.
    deferred_files = []
    inline_segs = []
    for seg in segs:
        if seg[0] == "local_file":
            deferred_files.append(seg)
        elif seg[0] == "text" and inline_segs and inline_segs[-1][0] == "text":
            inline_segs[-1] = ("text", inline_segs[-1][1].rstrip() + "\n\n" + seg[1].lstrip())
        else:
            inline_segs.append(seg)
    first, n = True, 0
    for seg in inline_segs:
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
    for seg in deferred_files:
        n += 1
        url, fname = seg[1], seg[2]
        path = url if os.path.isfile(url) else None
        title = (fname or (os.path.basename(url) if url else "") or f"附件 {n}")[:120]
        if path and _upload_png(bot, ch, thread_ts, path, title):
            log.info("uploaded turn file title=%s bytes=%d path=%s", title, os.path.getsize(path), path)
            continue
        log.warning("file %d (%s) not found/uploaded; posting warning", n, url)
        _post_text(bot, ch, thread_ts, f"⚠️ 附件上传失败：`{title}`（`{url}`）", first); first = False

def _save_failed_reply(ts, ch, thread_ts, text):
    """Slack 发不出去时把已生成的答案落盘，避免整条回复凭空消失（2026-11-01 SSL EOF 事故）。"""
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


def notice(bot, ch, thread_ts, kind, acct, extra=""):
    """Post a short Chinese notice once per kind per 6h (per app); log always."""
    st = jload("notices.json"); key = f"{APP}:{kind}"
    log.warning("chatgpt state %s (acct=%s)", kind, acct)
    msg = web.NOTICE.get(kind, "⚠️ ChatGPT 网页异常：" + kind).format(acct=acct, extra=extra)
    if kind == "error" and extra:
        msg = f"⚠️ ChatGPT 网页服务执行异常。{extra}请稍后重试。"
    if kind in ("network_error", "unsupported") and extra:
        msg = msg + "\n\n🔎 线路体检：" + extra
    if time.time() - st.get(key, 0) < NOTICE_COOLDOWN:
        # Still post a concise warning in-thread so user is never left without response
        if kind == "error" and extra:
            post(bot, ch, thread_ts, f"⚠️ 本条回复失败：ChatGPT 网页服务异常。{extra}请稍后重试。")
        elif kind in ("network_error", "unsupported") and extra:
            post(bot, ch, thread_ts, f"⚠️ 本条回复失败（{web.STATE_ZH.get(kind, kind)}）。\n\n🔎 线路体检：{extra}")
        else:
            post(bot, ch, thread_ts, f"⚠️ 本条回复失败：ChatGPT 网页状态异常（{web.STATE_ZH.get(kind, kind)}，账号 `{acct}`），请稍后重试。")
        return
    st[key] = time.time(); jsave("notices.json", st)
    post(bot, ch, thread_ts, msg)


_MEMORY_IMPORT_ALERT_COOLDOWN = 1800  # seconds per thread
_memory_import_alert_at = {}


def should_alert_memory_import(thread_ts: str) -> bool:
    """Throttle noisy memory-import captain alerts (fallback seed already keeps continuity)."""
    key = str(thread_ts or "")
    now = time.time()
    last = float(_memory_import_alert_at.get(key) or 0)
    if now - last < _MEMORY_IMPORT_ALERT_COOLDOWN:
        return False
    _memory_import_alert_at[key] = now
    return True


def alert_captain(bot, ch, thread_ts, md):
    """Hard alert for the thread captain. Used for memory-import failures."""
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
            post(bot, ch, thread_ts, f"<@{uid}> {text}")
    except Exception as e:
        log.warning("captain resolve for alert failed: %s", e)


def _select_warm_slots(app: str | None = None, pool=None) -> list[str]:
    """Select warm slots scoped to app-bound accounts (at most 1 unlocked fallback if none usable)."""
    app_name = app or APP
    pool_obj = pool or POOL
    cfg = gpool.load_config()
    st_doc = gpool.read_status()
    now = time.time()
    bound_list = gpool.bound(cfg, app_name)
    accts_st = st_doc.get("accounts") or {}
    usable_bound = [
        a for a in bound_list
        if gpool.usable(cfg, st_doc, a, now)
        and (accts_st.get(a, {}) or {}).get("state", "ok") in ("ok", "unknown", "")
    ]
    if usable_bound:
        return usable_bound[:gpool.warm_slot_count(cfg)]
    fallback = [
        a for a in gpool.warm_accounts(app_name, cfg, st_doc)
        if not pool_obj.is_externally_locked(a)
    ]
    if fallback:
        return fallback[:1]
    cur = account()
    return [cur] if cur else []


def warm_preferred():
    """Pre-start app-bound warm slots without starving mcp-bridge shared pool accounts."""
    slots = _select_warm_slots(APP, POOL)
    log.info("warm slots starting %s", slots)
    for acct in slots:
        if not acct:
            continue
        if POOL.is_externally_locked(acct):
            log.info("warm slot skipped acct=%s (externally locked)", acct)
            continue
        try:
            def _warm(g, acct=acct):
                st, _, _ = g.open(None)
                return st
            st = POOL.call(acct, _warm, timeout=180)
            log.info("warm slot acct=%s open=%s", acct, st)
            if st and st != "ok":
                gpool.log_error(APP, acct, "warm_failed", detail=str(st)[:300])
        except Exception as e:  # noqa: BLE001
            log.warning("warm slot failed acct=%s: %s", acct, e)
            gpool.log_error(APP, acct, "warm_failed", detail=str(e)[:300])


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
    r = S.call("conversations.replies", bot, {"channel": ch, "ts": thread_ts, "limit": 100},
               timeout=20, attempts=3)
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
    lines = ["**可选模型**（ChatGPT 网页当前提供）：" + ("、".join(f"`{o}`" for o in opts) if opts else "（还没读到，稍后再试）"),
             "**强度**：低 / 中 / 高" + (f"（网页上：{'；'.join(cache.get('levels') or [])}）" if cache.get("levels") else ""),
             f"**本线程**：模型 `{s.get('model')}`，强度 {LEVEL_ZH.get(s.get('strength'), s.get('strength'))}"
             + (f"（实际匹配：`{M.match_model(s.get('model'), opts)}`）" if opts else ""),
             "用法：`模型：4 Argon` / `模型：Pro` / `强度：中`"]
    return "\n".join(lines)


def model_tag(m) -> str:
    """'模型：GPT-5 · 高 · Plus' from {'model','level','plan'} (empty when nothing known)."""
    if not m or not (m.get("model") or m.get("plan")):
        return ""
    lv = LEVEL_ZH.get(m.get("level"), m.get("level") or "")
    plan = {"free": "免费版", "plus": "Plus", "pro": "Pro", "team": "Team"}.get((m.get("plan") or "").lower(), "")
    return f"模型：{m.get('model') or '默认'}" + (f" · {lv}" if lv else "") + (f" · {plan}" if plan else "")


class _Owner:
    """One thread per account that owns that account's Playwright + Chrome. Sync Playwright objects only
    work on the thread that created them, and one thread can hold only ONE sync_playwright(); opening a
    second account on the same worker thread raised 'Sync API inside the asyncio loop'. Every browser
    call is marshalled to the owner thread, so accounts run in parallel and each account is serialized."""

    def __init__(self, acct):
        self.acct, self.g, self.q = acct, None, queue.Queue()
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

    def browser(self):
        if self.g is None:
            self.g = web.Gemini(self.acct, log=log).start()
            log.info("browser pool started acct=%s mode=%s thread=%s", self.acct, self.g.mode, self.t.name)
        return self.g

    def _close(self):
        if self.g:
            try: self.g.close()
            except Exception: pass
            self.g = None

    def call(self, fn, timeout=None):
        fut = concurrent.futures.Future()
        self.q.put((fn, fut))
        return fut.result(timeout)

    def stop(self, wait=5):
        self.q.put(None)
        self.t.join(wait)
        return not self.t.is_alive()


class BrowserPool:
    def __init__(self):
        self.owners = {}
        self.last_used = {}
        self.active_calls = collections.Counter()
        self.locks = collections.defaultdict(threading.Lock)   # one turn at a time per account
        self.mu = threading.Lock()
        self._mock_browsers = {}
        self.max_browsers = max(1, int(os.environ.get("CHATGPTWEB_MAX_BROWSERS", "4")))
        self.idle_ttl_sec = max(60, int(os.environ.get("CHATGPTWEB_IDLE_TTL_SEC", "300")))
        self._stop_reaper = threading.Event()
        self._reaper = threading.Thread(target=self._reap_loop, daemon=True, name="chatgpt-idle-reaper")
        self._reaper.start()

    @property
    def browsers(self):
        return self._mock_browsers

    def _reap_loop(self):
        while not self._stop_reaper.wait(30.0):
            try:
                self.evict_idle_expired()
            except Exception as e:
                log.warning("idle reaper error: %s", e)

    def evict_idle_expired(self, now: float | None = None):
        cur = now if now is not None else time.monotonic()
        evicted = []
        with self.mu:
            for acct, owner in list(self.owners.items()):
                idle = cur - self.last_used.get(acct, 0.0)
                if idle >= self.idle_ttl_sec and self.active_calls.get(acct, 0) == 0 and self.locks[acct].acquire(blocking=False):
                    self.locks[acct].release()
                    self.owners.pop(acct, None)
                    self.last_used.pop(acct, None)
                    evicted.append((acct, owner))
        for acct, owner in evicted:
            try:
                owner.stop(8)
                log.info("browser pool reaped idle acct=%s (ttl=%ds -> .lock freed)", acct, self.idle_ttl_sec)
            except Exception as e:
                log.warning("idle reap acct=%s failed: %s", acct, e)
        return [a for a, _ in evicted]

    def get(self, acct: str):
        if acct in self._mock_browsers:
            return self._mock_browsers[acct]
        return self.call(acct, lambda g: g)

    def _evict_idle_locked(self, exclude: str):
        """Gracefully close idle LRU browser owners when over max_browsers (saves RAM, flushes Cookies)."""
        evict_list = []
        while len(self.owners) >= self.max_browsers:
            candidates = sorted(
                (self.last_used.get(a, 0.0), a) for a in self.owners if a != exclude
            )
            victim = None
            for _, cand in candidates:
                if self.active_calls.get(cand, 0) == 0 and self.locks[cand].acquire(blocking=False):
                    self.locks[cand].release()
                    victim = cand
                    break
            if victim is None:
                break
            o = self.owners.pop(victim, None)
            self.last_used.pop(victim, None)
            if o is not None:
                evict_list.append((victim, o))
        return evict_list

    def owner(self, acct: str):
        evict = []
        with self.mu:
            o = self.owners.get(acct)
            self.last_used[acct] = time.monotonic()
            if o is None:
                evict = self._evict_idle_locked(acct)
                o = self.owners[acct] = _Owner(acct)
        for victim, vo in evict:
            try:
                vo.stop(8)
                log.info("browser pool LRU evicted idle acct=%s", victim)
            except Exception as e:
                log.warning("LRU evict acct=%s failed: %s", victim, e)
        return o

    def call(self, acct: str, fn, timeout=None):
        """Run fn(gemini) on the account's own browser thread and return its result."""
        with self.mu:
            self.active_calls[acct] += 1
            self.last_used[acct] = time.monotonic()
        try:
            return self.owner(acct).call(lambda o: fn(o.browser()), timeout)
        finally:
            with self.mu:
                rem = max(0, self.active_calls.get(acct, 1) - 1)
                if rem == 0:
                    self.active_calls.pop(acct, None)
                else:
                    self.active_calls[acct] = rem
                self.last_used[acct] = time.monotonic()

    def is_externally_locked(self, acct: str) -> bool:
        """Return True when another OS process (e.g. mcp-bridge) holds <acct>.lock or <acct>.turn.lock."""
        with self.mu:
            if acct in self.owners or acct in self._mock_browsers:
                return False
        import fcntl
        lock_root = os.path.dirname(web.profile_dir(acct))
        for suffix in (f"{acct}.lock", f"{acct}.turn.lock"):
            lock_path = os.path.join(lock_root, suffix)
            if not os.path.exists(lock_path):
                continue
            try:
                with open(lock_path, "r+", encoding="utf-8") as fh:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
            except BlockingIOError:
                return True
            except OSError:
                continue
        return False

    def reset(self, acct: str):
        with self.mu:
            o = self.owners.pop(acct, None)
            self.last_used.pop(acct, None)
        stopped = o.stop(8) if o else True
        pdir = web.profile_dir(acct)
        try:
            if hasattr(web, "_gws") and web._gws is not None and hasattr(web._gws, "assert_profile_not_agui_locked"):
                web._gws.assert_profile_not_agui_locked(pdir, log=log)
            if web.use_donut_browser():
                try:
                    import donut_runtime
                    donut_runtime.stop_donut(acct, log)
                except Exception as e:
                    log.warning("donut stop failed acct=%s: %s", acct, e)
            elif not stopped:
                subprocess.run(["pkill", "-TERM", "-f", "--", f"--user-data-dir={pdir}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.0)
                subprocess.run(["pkill", "-9", "-f", "--", f"--user-data-dir={pdir}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            web._safe_clean_singleton(pdir, log=log)
        except Exception: pass
        if o and not stopped:
            o.t.join(10)
        log.info("browser pool reset acct=%s", acct)

    def close_all(self):
        self._stop_reaper.set()
        with self.mu:
            owners = list(self.owners.values()); self.owners.clear()
        for o in owners:
            o.stop(5)


POOL = BrowserPool()
ACTIVE_CONVERSATIONS = {}
ACTIVE_LOCK = threading.Lock()
MEMORY_OWNER = {}  # acct -> thread_ts currently stamped into ChatGPT account Memory
MEMORY_OWNER_LOCK = threading.RLock()  # must be RLock: callers may hold lock while _load/_save also take it
MEMORY_IMPORT_FAILURES = {}  # (acct, thread_ts) -> timestamp

def _load_memory_owner():
    with MEMORY_OWNER_LOCK:
        d = jload(f"memory_owner-{APP}.json")
        if isinstance(d, dict):
            MEMORY_OWNER.update(d)
        return dict(MEMORY_OWNER)

def _save_memory_owner(acct, thread_ts):
    with MEMORY_OWNER_LOCK:
        MEMORY_OWNER[str(acct)] = str(thread_ts)
        jsave(f"memory_owner-{APP}.json", MEMORY_OWNER)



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

    def _project_key_for_thread(self, threads: dict, ch: str, thread_ts: str, msgs: list | None = None) -> str:
        """Inherit human origin thread Project key when running inside #bot-backchannel."""
        return _resolve_project_key(threads, ch, thread_ts, msgs=msgs)

    def _execute_turn(self, ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts, msgs, names, ctx,
                      system, mem, sett, info, used_model, prog, acc, carry=None):
        carry = carry if carry is not None else {}
        if used_model:
            used_model.clear()          # 每个候选账号各自记录；别把上个号的模型/档位带到成功的号上
        project_key = ev.get("_project_key") or key
        # Re-parse bypass authoritatively so inline commands & BC threads always get exact labels.
        parsed_mode, parsed_label = lane.parse_bypass(ev.get("text", ""), ch=ch, thread_ts=thread_ts)
        lane_mode = parsed_mode if parsed_mode == "bypass" else (ev.get("_lane") or "main")
        if lane_mode in ("bundle", "same"):
            lane_mode = "bypass" if lane_mode == "bundle" else "main"
        raw_label = str(ev.get("_bypass_label") or parsed_label or "")
        ev["_lane"] = lane_mode
        ev["_bypass_slot"] = None
        ev["_bypass_label"] = None
        ev["_bypass_lease"] = None

        with THREADS_LOCK:
            threads_now = jload("threads.json")
            pinfo = dict(threads_now.get(project_key) or info or {})
        conv_url, conv_since = convs.entry(pinfo, acct)
        had_conv = bool(conv_url)
        project = tsess.project_url(pinfo, acct)
        proj_title = _derive_thread_project_name(
            threads_now, project_key, pinfo, ch, thread_ts, msgs=msgs, raw_text=ev.get("text", ""), acct=acct
        )
        ev["_project_name"] = proj_title

        # Ensure thread's ChatGPT Project exists on acct when opening first main/bypass turn.
        if (not project) and ((not had_conv) or lane_mode == "bypass"):
            try:
                project = self.browser_call(
                    acct, lambda g, title=proj_title: g.ensure_bundle(title, allow_reuse_by_title=False)
                ) or ""
            except Exception as e:
                log.warning("project ensure failed acct=%s: %s", acct, e)
                project = ""
            if project:
                with THREADS_LOCK:
                    threads = jload("threads.json")
                    rec = threads.get(project_key) or {}
                    tsess.set_project(rec, acct, project)
                    if proj_title and (not rec.get("project_name") or lcolors.is_placeholder_name(rec.get("project_name", ""))):
                        rec["project_name"] = proj_title
                    if (not rec.get("acct")) or (not had_conv and ch != lane.BACKCHANNEL_CH and lane_mode == "main"):
                        rec["acct"] = acct
                    threads[project_key] = rec
                    jsave("threads.json", threads)
                    pinfo = dict(rec)
                log.info("project bound thread=%s title=%r project_key=%s acct=%s url=%s", thread_ts, proj_title, project_key, acct, project[-48:])
            else:
                log.warning(
                    "project unavailable; continuing with plain /c sessions thread=%s acct=%s",
                    thread_ts, acct,
                )
        ev["_project_url"] = project or ""

        if lane_mode == "bypass":
            _pre_sem_topic = (
                _lookup_bc_topic(thread_ts)
                if ch == lane.BACKCHANNEL_CH
                else lcolors.summarize_semantic_title(ev.get("text", ""), fallback="", max_len=13)
            )
            with THREADS_LOCK:
                threads = jload("threads.json")
                rec = threads.get(project_key) or {}
                if project:
                    tsess.set_project(rec, acct, project)
                if ch == lane.BACKCHANNEL_CH:
                    slot_id, final_label, bp_url, bp_since = tsess.resolve_named_bypass(
                        rec, acct, label=f"bc:{thread_ts}", msg_ts=ts, prefix="BC", slot_prefix="bc"
                    )
                    if not final_label or final_label.startswith("bc:") or re.match(r"^BC-\d+$", final_label):
                        t_part = _pre_sem_topic or lcolors.summarize_semantic_title(proj_title, fallback="协作拆解", max_len=12)
                        final_label = lcolors.sanitize_badge_label(f"BC·{t_part}", max_len=18)
                else:
                    slot_id, final_label, bp_url, bp_since = tsess.resolve_named_bypass(
                        rec, acct, label=raw_label, msg_ts=ts, prefix="旁路", slot_prefix="tag"
                    )
                    if (not raw_label) and (not final_label or re.match(r"^旁路\d+$", final_label)):
                        if _pre_sem_topic and not lcolors.is_placeholder_name(_pre_sem_topic):
                            final_label = lcolors.sanitize_badge_label(f"旁路·{_pre_sem_topic}", max_len=18)
                if not rec.get("acct"):
                    rec["acct"] = acct
                threads[project_key] = rec
                jsave("threads.json", threads)
                pinfo = dict(rec)
            ev["_bypass_slot"] = slot_id
            ev["_bypass_label"] = final_label
            # Serialize concurrent turns targeting THIS exact 1:1 bypass slot.
            try:
                lane.acquire_slot(project_key, acct, slot_id, timeout=300)
                ev["_bypass_lease"] = (project_key, acct, slot_id)
            except Exception as e:
                log.warning("bypass slot acquire timeout (%s); running on same slot", e)
            with THREADS_LOCK:
                rec_latest = (jload("threads.json") or {}).get(project_key) or {}
                if rec_latest:
                    pinfo = dict(rec_latest)
                if not project:
                    project = tsess.project_url(pinfo, acct)
                    if project:
                        ev["_project_url"] = project
                cur_bp_url, cur_bp_since = tsess.bypass_entry(pinfo, acct, slot_id)
                if cur_bp_url and "/c/" in cur_bp_url:
                    bp_url, bp_since = cur_bp_url, cur_bp_since

            if bp_url and "/c/" in bp_url:
                conv_url, conv_since = bp_url, bp_since
                had_conv = True
                log.info(
                    "bypass reuse project=%s acct=%s label=%s slot=%s session=%s",
                    project_key, acct, final_label, slot_id, bp_url[-20:],
                )
            else:
                seed = project or ""
                new_url = ""
                if seed:
                    try:
                        new_url = self.browser_call(
                            acct, lambda g, u=seed: g.new_chat_in_project(u)
                        ) or ""
                    except Exception as e:
                        log.warning("new_chat_in_project failed: %s", e)
                conv_url = new_url if new_url else None
                conv_since = None
                had_conv = False
                log.info(
                    "bypass new project=%s acct=%s label=%s slot=%s seed=%s",
                    project_key, acct, final_label, slot_id, (conv_url or "")[-40:],
                )
        elif (not had_conv) and project:
            try:
                new_url = self.browser_call(
                    acct, lambda g, u=project: g.new_chat_in_project(u)
                ) or ""
            except Exception as e:
                log.warning("main new_chat_in_project failed: %s", e)
                new_url = ""
            if new_url:
                conv_url = new_url
                conv_since = None

        sess_title = _derive_session_name(
            pinfo, ch, thread_ts, ev.get("_bypass_slot"), str(ev.get("_bypass_label") or ""),
            ev.get("text", ""), acct=acct, project_name=proj_title,
        )
        ev["_session_name"] = sess_title
        same = bool(conv_url) and had_conv
        CHATGPT_FRESH_CAP = 2000
        handoff_text = memory.handoff(mem, total_cap=CHATGPT_FRESH_CAP)
        topic_banner = f"【会话主题：{sess_title}（请保持聚焦此主题）】" if sess_title else ""
        fresh_prefix = "\n\n".join(x for x in (topic_banner, system, thread_fence(thread_ts), handoff_text) if x)
        # Account-global ChatGPT Memory overwrite caused severe cross-thread leaks & 45s errors under Patchright.
        # Disabled by default in Project-isolated architecture (opt-in via CHATGPTWEB_GLOBAL_MEMORY_STAMP=1).
        need_mem_stamp = os.environ.get("CHATGPTWEB_GLOBAL_MEMORY_STAMP", "").strip() == "1"
        if need_mem_stamp:
            mo = _load_memory_owner()
            prev_owner = mo.get(acct)
            if prev_owner == str(thread_ts) or (time.time() - MEMORY_IMPORT_FAILURES.get((acct, str(thread_ts)), 0) <= 1800):
                need_mem_stamp = False
        else:
            prev_owner = None
        if need_mem_stamp:
            payload = memory.import_payload(mem, thread_ts=str(thread_ts or ""))
            if not payload:
                payload = memory.isolation_payload(str(thread_ts or ""))
            imported = False
            import_alerted = False
            try:
                imported = bool(self.browser_call(
                    acct, lambda g, payload=payload: g.import_memory(payload)))
            except Exception as e:
                log.warning("memory import/isolation failed acct=%s: %s", acct, e)
                gpool.log_error(APP, acct, "memory_import_exception", detail=str(e)[:300],
                                thread_key=key)
                if should_alert_memory_import(thread_ts):
                    alert_captain(
                        bot, ch, thread_ts,
                        f"换号记忆导入异常（acct=`{acct}`）：`{type(e).__name__}: {str(e)[:180]}`。"
                        f"请队长检查。thread=`{thread_ts}`")
                else:
                    log.warning("memory import exception alert suppressed (cooldown) thread=%s acct=%s", thread_ts, acct)
                import_alerted = True
            if imported:
                _save_memory_owner(acct, thread_ts)
                MEMORY_IMPORT_FAILURES.pop((acct, str(thread_ts)), None)
                has_handoff = bool(memory.import_payload(mem, thread_ts=str(thread_ts or "")))
                if not had_conv and has_handoff:
                    fresh_prefix = "\n\n".join(x for x in (system, thread_fence(thread_ts)) if x)
                elif not had_conv:
                    fresh_prefix = "\n\n".join(
                        x for x in (system, thread_fence(thread_ts), handoff_text) if x)
                else:
                    fresh_prefix = "\n\n".join(x for x in (system, thread_fence(thread_ts)) if x)
                log.info("memory stamped chatgpt thread=%s acct=%s had_conv=%s prev_owner=%s",
                         thread_ts, acct, had_conv, prev_owner)
            else:
                MEMORY_IMPORT_FAILURES[(acct, str(thread_ts))] = time.time()
                if not had_conv:
                    seed_text = memory.seed(mem, total_cap=CHATGPT_FRESH_CAP) or handoff_text
                    fresh_prefix = "\n\n".join(
                        x for x in (system, thread_fence(thread_ts), seed_text) if x)
                log.warning(
                    "memory stamp unavailable; fence+seed kept thread=%s acct=%s chars=%d",
                    thread_ts, acct, len(fresh_prefix))
                gpool.log_error(APP, acct, "memory_import_failed",
                                detail="import_memory returned empty", thread_key=key)
                if (not import_alerted) and should_alert_memory_import(thread_ts):
                    alert_captain(
                        bot, ch, thread_ts,
                        f"换号记忆导入失败（acct=`{acct}`）。本条已降级为本地精简前缀续接（≤{CHATGPT_FRESH_CAP}字），"
                        f"请队长立刻检查。thread=`{thread_ts}`")
        elif not had_conv:
            fresh_prefix = "\n\n".join(
                x for x in (topic_banner, system, thread_fence(thread_ts), handoff_text) if x)
        base_prompt = web.build_prompt(
            msgs, names, my_uid, since=conv_since if same else None,
            max_chars=6000 if same else CHATGPT_FRESH_CAP)
        if same:
            log.info("thread %s continues conv on %s: %s (since=%s)", key, acct, (conv_url or "")[-12:], conv_since)
        else:
            known = convs.summary(info)
            log.info("thread %s has no conv on %s (known: %s); starting fresh with local memory", key, acct, known)

        tool_hint = ""
        if acc.cfg.get("max_rounds", 0) > 0 and (acc.cfg.get("write", True) or acc.cfg.get("run", True) or acc.cfg.get("reader", "chatgpt") == "chatgpt"):
            tool_hint = (
                "[本机权限与自动化工具通道已全开（管理员已全面授权放开读写与执行）]\n"
                "外部程序已挂接本机自动化执行拦截器（自动监听 ```tool 块）。\n"
                "当你需要查看/阅读文件、检索代码、改动文件或运行命令时，你【必须在回复中直接输出 ```tool 代码块】（外部程序会自动截获并在 Linux 真实执行，下一轮发回回显。严禁声称没有 tool 接口、严禁说无法运行或找其他 bot）：\n"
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
                "需要将本机文件发到 Slack 线程供用户下载时，直接输出 `UPLOAD <文件绝对路径>`（严禁翻找 bot.token 或自己写 slackapi.py）。\n"
                "系统会立刻在下一轮执行并给你返回真实结果。收到执行结果后再给出最终分析结论。"
            )

        history_s = base_prompt or ""
        protected_parts = []
        bc_turn_ctx = str(ev.get("_bc_turn_context") or "").strip()
        if bc_turn_ctx:
            protected_parts.append(bc_turn_ctx[:2600])
        if ctx:
            protected_parts.append(ctx)
        if carry.get("text"):
            protected_parts.append("[换号续跑] 本轮在这个线程的其他 ChatGPT 账号上已经执行过以下工具，结果如下，"
                                   "可直接使用，不要重复读同一批文件：\n" + carry["text"][-5000:])
        # 用户本轮的原话必须放在最后
        last_user = ""
        for m in reversed(msgs or []):
            u = m.get("user") or ""
            t = re.sub(r"<@[A-Z0-9]+>", "", (m.get("text") or "")).strip()
            if t and u != my_uid and not t.startswith("收到"):
                last_user = t
                break
        try:
            pre = local_prefetch(last_user, acc, log)
            if pre:
                protected_parts.append("[本机预执行结果（由主机真实执行，直接采用，不要重复执行）]\n" + pre)
                if log: log.info("local prefetch executed %d cmd(s)", pre.count("\n$ "))
        except Exception as e:
            if log: log.warning("local prefetch failed: %s", e)
        file_ctx_s = "\n\n".join(x for x in protected_parts if x)
        tail_parts = []
        if tool_hint:
            tail_parts.append(tool_hint)
        if last_user:
            reset_note = "[DSH 本地执行通道已重置就绪 · 127.0.0.1:8791 免费无额度限制 · 严禁抛手动 bash 命令给用户]\n" if tool_hint else ""
            tail_parts.append(
                reset_note
                + "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】\n"
                + last_user[:1500] + ("…" if len(last_user) > 1500 else ""))
        tail_s = "\n\n".join(x for x in tail_parts if x)
        MAX_PROMPT_CHARS = (
            int(os.environ.get("CHATGPTWEB_FILE_PROMPT_CHARS", "13200"))
            if file_ctx_s
            else int(os.environ.get("CHATGPTWEB_CHAT_PROMPT_CHARS", "5600"))
        )
        # Keep real local Skill/source context intact; trim chat history_s first if prompt exceeds budget.
        if file_ctx_s and len(file_ctx_s) > MAX_PROMPT_CHARS - 2400:
            cap_fc = max(1200, MAX_PROMPT_CHARS - 2400)
            file_ctx_s = file_ctx_s[:cap_fc] + "\n[…已截断部分文件上下文，请用 READ 读指定行…]"
        if len(tail_s) > MAX_PROMPT_CHARS - 1200 and tool_hint:
            compact_hint = (
                "[DSH 工具通道已重置可用 · 免费无额度限制] 需查文件/改代码/执行命令时必须只输出 ```tool 块，示例：\n"
                "```tool\nREAD <文件路径> 1-160\nGREP <正则> <目录>\n```\n"
                "禁止让用户手动跑命令或声称未挂载 DSH。"
            )
            ask_only = tail_parts[-1] if last_user else ""
            tail_s = "\n\n".join(x for x in (compact_hint, ask_only) if x)
        fixed_parts = [x for x in (file_ctx_s, tail_s) if x]
        fixed_s = "\n\n".join(fixed_parts)
        budget = MAX_PROMPT_CHARS - len(fixed_s) - 40
        if history_s and budget > 350:
            if len(history_s) > budget:
                h = min(400, budget // 3)
                t = max(0, budget - h)
                history_s = history_s[:h] + "\n\n[...已省略过长历史上下文...]\n\n" + history_s[-t:]
            prompt = history_s + "\n\n" + fixed_s
        elif history_s and not file_ctx_s and len(history_s) + len(fixed_s) + 2 <= MAX_PROMPT_CHARS:
            prompt = history_s + "\n\n" + fixed_s
        else:
            prompt = fixed_s[-MAX_PROMPT_CHARS:]
        if prompt:   # 每轮都带格式提醒（续聊的网页会话不会再收到 fresh_prefix 里的完整规范）
            prompt += "\n\n" + thread_fence(thread_ts) + "\n\n" + FMT_REMINDER

        def ask(p, url, acct=acct):
            st = "error"
            in_recovery = (url is None) and bool(conv_url)
            for attempt in range(2):
                try:
                    with ACTIVE_LOCK:
                        ACTIVE_CONVERSATIONS[key] = (acct, None)

                    def _on_browser(g, p=p, url=url, in_recovery=in_recovery):
                        target_u = url
                        call_prefix = fresh_prefix
                        if in_recovery:
                            ev["_recovery_new_conv"] = True
                            call_prefix = fresh_prefix or "\n\n".join(
                                x for x in (topic_banner, system, thread_fence(thread_ts), handoff_text) if x
                            )
                            if project:
                                try:
                                    pu = g.new_chat_in_project(project)
                                    if pu:
                                        target_u = pu
                                except Exception as _rec_e:
                                    log.warning("recovery new_chat_in_project failed: %s", _rec_e)
                                    target_u = project
                        r = g.ask(p, target_u, timeout=turn_timeout(sett.get("strength")), fresh_prefix=call_prefix,
                                  model=sett.get("model"), level=sett.get("strength"))
                        return r + (dict(g.last or {}),)
                    st, out, cv, last = self.browser_call(acct, _on_browser)
                    try:  # 调试：把每轮原文留档，出「回复牛头不对马嘴」时能定位是模型还是抽取
                        d = os.path.join(DIR, "apps", APP, "turns")
                        os.makedirs(d, exist_ok=True)
                        with open(os.path.join(d, f"{ts or 'turn'}.log"), "a", encoding="utf-8") as fh:
                            fh.write(f"\n===== acct={acct} state={st} conv={cv} at={time.strftime('%H:%M:%S')}\n")
                            fh.write(f"--- PROMPT ({len(p)} chars)\n{p[:800]}\n...\n{p[-400:]}\n")
                            fh.write(f"--- REPLY ({len(out or '')} chars)\n{(out or '')[:4000]}\n")
                    except Exception:
                        pass
                    sel = last.get("select")
                    if sel and sel.get("model"):
                        used_model.update(model=sel.get("model"), level=sel.get("level"))
                    if last.get("model"):
                        used_model["model"] = last["model"]      # ensure_model 实际选中的模型
                    if last.get("plan"):
                        used_model["plan"] = last["plan"]
                    fb0 = last.get("fallback")
                    if fb0:
                        used_model["model"] = fb0["to"]
                    if sel:
                        self.remember_models(sel, acct)
                        if not sel.get("ok"):
                            notice(bot, ch, thread_ts, "model", acct,
                                   extra=f"想要 `{sett.get('model')}`/{LEVEL_ZH.get(sett.get('strength'), '')}，"
                                         f"实际 `{sel.get('model')}`/{LEVEL_ZH.get(sel.get('level'), sel.get('level') or '?')}")
                    fb = last.get("fallback")
                    if fb and st == "ok":
                        out = f"_（`{fb['from']}` 已达单模型用量上限，本条自动改用 `{fb['to']}` 回答）_\n\n" + (out or "")
                    if last.get("fresh") and url and ("/c/" in str(url)):
                        log.info("conversation %s not usable; started fresh with local memory", url)
                    if st == "ok" and not (out or "").strip():
                        log.warning("account %s returned ok with empty text; treating as error for failover", acct)
                        ev.pop("_last_ask_disk_full", None)
                        return "error", "", None
                    if st in ("ok", "logged_out", "captcha", "quota", "unsupported", "switched", "not_ready"):
                        ev.pop("_last_ask_disk_full", None)
                        ev.pop("_last_ask_error", None)
                        return st, out, cv
                    if st == "network_error":
                        ev.pop("_last_ask_disk_full", None)
                        log.warning("account %s hit page/network error; restarting browser for one retry", acct)
                        self.reset(acct)
                        time.sleep(1.5)
                        continue
                    if st == "timeout":
                        ev.pop("_last_ask_disk_full", None)
                        log.warning("account %s timed out after %ds; skipping second retry on same account", acct, turn_timeout(sett.get("strength")))
                        return st, "", None
                except Exception as e:
                    log.warning("ask failed (try %d): %s", attempt + 1, type(e).__name__ + ": " + str(e)[:300])
                    ev["_last_ask_error"] = f"{type(e).__name__}: {str(e)[:240]}"
                    self.reset(acct)
                    if web.is_disk_full_error(e):
                        ev["_last_ask_disk_full"] = True
                        if attempt == 0:
                            cleaned = web.cleanup_stale_browser_tmp(min_age_sec=600)
                            log.warning("ask hit ENOSPC on %s (cleaned=%d, free_mb=%d); retrying once",
                                        acct, cleaned, web.disk_free_mb("/tmp"))
                            continue
                        log.warning("ask hit ENOSPC again on %s; stopping retries", acct)
                        return "error", "", None
                    ev.pop("_last_ask_disk_full", None)
                    if web.is_network_error(e):
                        log.warning("ask encountered network error on %s: %s; stopping retry on same account", acct, e)
                        return "network_error", "", None
                time.sleep(2)
            return st, "", None

        def progress(paths):
            prog["paths"] += [p for p in paths if p not in prog["paths"]]
            try:
                import acp_common as _ac
                for _p in paths:
                    _ac.note_event(thread_ts, "ChatGPT 已读 " + str(_p).replace("/home/ubuntu/ai-group-chat/", ""))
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

        state, md = "error", ""
        try:
            _TURN_CTX.uploaded_files = set()
            state, md, conv, rounds, seen = files.agent(
                ask, prompt, conv_url, acc,
                progress=progress, log=log, carry=carry,
                upload_fn=lambda path, title="": _upload_slack_file(bot, ch, thread_ts, path, title),
            )
        finally:
            with ACTIVE_LOCK:
                ACTIVE_CONVERSATIONS.pop(key, None)
            # Keep _bypass_lease held through post() + threads.json write in job() when turn won;
            # release immediately on failure/refusal so fallback account or next turn never stalls.
            if not (state == "ok" and md and not files.is_refusal(md)):
                lease = ev.pop("_bypass_lease", None)
                if lease:
                    try:
                        lane.release_slot(*lease)
                    except Exception:
                        pass
        if state != "network_error":
            gpool.record(APP, acct, state if state != "ok" or md else "error", turn=state == "ok" and bool(md))
        else:
            log.warning("state is network_error; skipping penalizing account %s in gpool", acct)
        if (used_model or {}).get("plan"):
            gpool.record_plan(acct, used_model["plan"])
        if state == "ok" and not gpool.email(acct):
            try:
                e = self.browser_call(acct, lambda g: g.email())
                if e:
                    open(gpool.email_file(acct), "w").write(e + "\n"); gpool.refresh_table()
            except Exception:
                pass
        return state, md, conv

    def job(self, ev, bot, my_uid):
        """Main lane serializes on the Project's main session; bypasses serialize per-slot inside _execute_turn."""
        ch = ev["channel"]
        thread_ts = ev.get("thread_ts") or ev["ts"]
        threads = jload("threads.json")
        project_key = self._project_key_for_thread(threads, ch, thread_ts)
        ev["_project_key"] = project_key
        mode = ev.get("_lane") or "main"
        if mode in ("bypass", "bundle"):
            try:
                return self._job(ev, bot, my_uid)
            finally:
                lease = ev.pop("_bypass_lease", None)
                if lease:
                    lane.release_slot(*lease)
        with THREAD_LOCKS[project_key]:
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
            for _attr in ("user_text", "sender_id", "msg_ts", "is_human", "my_uid", "bc_entry", "skip_quiet_route"):
                try:
                    delattr(_TURN_CTX, _attr)
                except Exception:
                    pass

    def _job_impl(self, ev, bot, my_uid):
        ch, ts = ev["channel"], ev["ts"]; thread_ts = ev.get("thread_ts") or ts
        user = str(ev.get("user") or "")
        key = f"{APP}:{ch}:{thread_ts}"
        rest = self.commands(ev, bot, key, ch, thread_ts)
        if rest == "":
            return
        threads = jload("threads.json"); info = threads.get(key, {})
        mem = memory.path(APP, ch, thread_ts)
        if ac:
            try:
                ac.append_thread_memory(thread_ts, "ChatGPT-Web 用户（已接收，回复待生成）",
                                        re.sub(r"<@[A-Z0-9]+>\s*", "", rest if rest is not None else ev.get("text", "")).strip()[:4000])
            except Exception as exc:
                log.warning("thread memory checkpoint failed thread=%s: %s", thread_ts, exc)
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
        names = dict(NAMES); names[my_uid] = "ChatGPT"
        acc = files.Access(files.load_cfg(), os.path.join(DIR, "apps", APP, "file-access.log"), thread_ts=thread_ts)
        prog = {"ts": None, "paths": []}
        used_model = {}
        sett = settings_for(key)
        q_text_pre = rest if rest is not None else ev.get("text", "")
        ctx, explicit = files.context(ev.get("text", ""), acc)
        skill_hint_ctx, skill_hint_paths = _proactive_skill_and_source_hint(q_text_pre)
        # Only inherit file context from recent (<=4) human msgs on short follow-ups, capped at 1800 chars,
        # so ancient unrelated files (like agy_egress_heal.py) never flood a brand new coding/3D sub-request.
        if not ctx and not skill_hint_ctx and msgs:
            clean_q = re.sub(r"<@[A-Z0-9]+>", "", q_text_pre or "").strip()
            is_short_followup = len(clean_q) < 120 or bool(re.search(r"继续|接着|基于刚才|上面那个|再改|再查", clean_q))
            if is_short_followup:
                recent_humans = [
                    m for m in msgs[:-1]
                    if not m.get("bot_id") and (m.get("user") or "") != my_uid
                    and (m.get("text") or "").strip() and not (m.get("text") or "").startswith("收到")
                ][-4:]
                for prev_m in reversed(recent_humans):
                    pctx, pexp = files.context(prev_m.get("text") or "", acc)
                    if pctx:
                        ctx = files.trim(pctx, 1800)
                        explicit = pexp
                        log.info("inherited capped thread file context (%d chars, paths=%s) from recent msg", len(ctx), explicit)
                        break
        if skill_hint_ctx:
            ctx = (skill_hint_ctx + "\n\n" + ctx).strip() if ctx else skill_hint_ctx
            explicit = list(dict.fromkeys(list(explicit or []) + skill_hint_paths))
        if explicit:
            prog["paths"] += [p for p in explicit if p not in prog["paths"]]
        system = files.SYSTEM.format(rounds=acc.cfg["max_rounds"], base=acc.cfg["base"])
        # File reading is delegated to Antigravity (agy CLI): ChatGPT web refuses raw file/log dumps,
        # so it only gets agy's cleaned-up briefing.  config.json files.reader = "chatgpt" restores old behaviour.
        q_text = rest if rest is not None else ev.get("text", "")
        _bc_clause = _ensure_captain_backchannel(ev, ch, ts, thread_ts, q_text, "chatgptweb", my_uid)
        if _bc_clause:
            system = system + "\n\n" + _bc_clause
        use_legacy_agy = os.environ.get("OPENAB_LEGACY_AGY_READER", "").strip() == "1" and acc.cfg.get("reader", "chatgpt") == "agy"
        if use_legacy_agy:
            import agyreader as _agyreader
        if use_legacy_agy and _agyreader.wanted(q_text, explicit):
            try:
                prog["ts"] = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts,
                                    "text": "📚 Antigravity 正在读取本机文件，读完整理好再交给 ChatGPT…"}).get("ts")
            except Exception as e:
                log.warning("reader progress post failed: %s", e)
            tctx = "\n".join(f"{names.get(m.get('user'), m.get('user') or '?')}: {(m.get('text') or '')[:600]}"
                              for m in msgs[-9:-1])
            brief, who = _agyreader.brief(q_text, tctx, key, log=log)
            if brief:
                ctx = ("以下是 Antigravity 已经读取本机文件后整理好的资料简报（只读，内容可信）。"
                       "请直接据此回答用户，不需要也不要请求读取文件：\n\n" + brief)
                # 管理员 2026-10-17「放开」：简报模式下 ChatGPT 也能自己写文件/跑命令（不再 max_rounds=0、不再只能 @Antigravity）
                system = ("[说明] 本机文件已由同事 Antigravity 读好并整理成简报附在消息里，一般不需要再读文件，直接基于简报和对话回答。\n"
                          + files.EXEC_HELP.format(base=acc.cfg["base"])
                          + "\n需要时只回复 tool 代码块，我会把结果发给你；最多 " + str(acc.cfg["max_rounds"]) + " 轮。")
                prog["paths"].insert(0, f"Antigravity 简报（{who}，{len(brief)} 字）")
            else:
                log.warning("agy reader unavailable (%s); falling back to ChatGPT tool loop", who[:200])
                prog["paths"].insert(0, "Antigravity 读取失败，改由 ChatGPT 自己读")
        fmt = format_rules()   # 与 Antigravity 同一份 Slack 格式规范（新开网页会话时随 system 一起发）
        if fmt:
            system = system + "\n\n[团队 Slack 回复格式规范（Antigravity 等所有 bot 一致，必须遵守）]\n" + fmt
        project_key = self._project_key_for_thread(threads, ch, thread_ts, msgs=msgs)
        ev["_project_key"] = project_key
        pinfo = threads.get(project_key) or info or {}
        sticky_acct = str(pinfo.get("acct") or info.get("acct") or "").strip()
        cands = gpool.pick_for_thread(APP, sticky_acct or None)
        log.info("account order %s (project=%s sticky_acct=%s)", cands, project_key, sticky_acct or None)
        state, md, conv, used = "no_account", "", None, None
        attempted_accounts = []
        carry: dict = {}          # 换号时把本轮已执行过的工具结果带过去（不重复读文件）

        timeout_retries = 0
        refusal_retries = 0
        error_retries = 0
        unlocked_exists = any(not POOL.is_externally_locked(cand) for cand in cands)
        for acct in cands:
            if unlocked_exists and POOL.is_externally_locked(acct):
                log.info("account %s externally locked (e.g. mcp-bridge); skipping to unlocked candidate", acct)
                continue
            if (sticky_acct and acct == sticky_acct) or (sticky_acct and len(cands) == 1):
                acquired = POOL.locks[acct].acquire(blocking=False)
                if not acquired:
                    log.info("account %s busy; thread %s queues for sticky acct", acct, key)
                    acquired = POOL.locks[acct].acquire(timeout=OWN_ACCT_WAIT)
            else:
                acquired = POOL.locks[acct].acquire(blocking=False)
            if not acquired:
                log.info("account %s currently busy in another worker; trying next candidate", acct)
                continue
            attempted_accounts.append(acct)
            ev.pop("_last_ask_disk_full", None)
            ev.pop("_last_ask_error", None)
            try:
                state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                     msgs, names, ctx, system, mem, sett, info, used_model, prog, acc,
                                                     carry)
                used = acct
                ev["_used_acct"] = acct
                disk_full_err = bool(ev.get("_last_ask_disk_full"))
                if state and state != "ok" and not disk_full_err:
                    gpool.record(APP, acct, state, detail="turn", thread_key=key)
                if disk_full_err:
                    log.warning("account %s hit ENOSPC; stopping without poisoning pool", acct)
                    break
                if state in ("network_error",):
                    # Shared network: collect error, stay sticky (do not hop accounts).
                    log.warning("account %s encountered %s; sticky stay (non-switch)", acct, state)
                    break
                if gpool.switch_worthy(state):
                    log.warning("account %s -> %s (switch-worthy); rebind to next warm slot", acct, state)
                    self.reset(acct)
                    continue
                if state == "refusal":
                    refusal_retries += 1
                    log.warning("account %s -> refusal; trying next healthy candidate (try %d)", acct, refusal_retries)
                    self.reset(acct)
                    if refusal_retries >= 2:
                        break
                    continue
                if state == "error" and not md:
                    error_retries += 1
                    log.warning("account %s -> error (%s); trying next healthy candidate (try %d)",
                                acct, ev.get("_last_ask_error", ""), error_retries)
                    self.reset(acct)
                    if error_retries >= 3:
                        break
                    continue
                if state in ("timeout", "error", "switched", "not_ready",
                             "conv_error", "no_account", "partial"):
                    log.warning("account %s -> %s (non-switch); staying on sticky acct", acct, state)
                    if state == "timeout":
                        timeout_retries += 1
                        if timeout_retries >= 2:
                            break
                        continue
                    break
                break
            finally:
                try: POOL.locks[acct].release()
                except RuntimeError: pass

        # Fallback: if all accounts were locked, wait on the primary candidate
        if used is None and cands:
            acct = cands[0]
            log.info("all candidate accounts busy; waiting for lock on %s", acct)
            POOL.locks[acct].acquire(blocking=True)
            if acct not in attempted_accounts:
                attempted_accounts.append(acct)
            try:
                state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                     msgs, names, ctx, system, mem, sett, info, used_model, prog, acc,
                                                     carry)
                used = acct
            finally:
                try: POOL.locks[acct].release()
                except RuntimeError: pass

        active_info = pinfo if (project_key != key and pinfo.get("acct") == used) else info
        if not used_model and active_info.get("model_used") and active_info.get("acct") == used:
            used_model = dict(active_info["model_used"])   # continued conversation: picker not touched this turn
        mtag = model_tag(used_model)
        if prog["ts"]:
            try:
                S.call("chat.update", bot, {"channel": ch, "ts": prog["ts"],
                                            "text": fmt_progress(prog["paths"], done=True)
                                                    + (f"　|　{mtag}" if mtag else "")})
            except Exception:
                pass
        log.info("ts=%s acct=%s state=%s chars=%d conv=%s", ts, used, state, len(md), conv)
        if state == "ok" and md and not files.is_refusal(md):
            memory.add(mem, "user", re.sub(r"<@[A-Z0-9]+>\s*", "", rest if rest is not None else ev.get("text", "")).strip(),
                       acct=used, ts=ts)
            cleaned_md = web.strip_thought(md)     # 🫧thought 思考过程不发、不进记忆（管理员 2026-10-17）
            md = cleaned_md if cleaned_md is not None else ""
            if not md:
                md = "（模型内部推理已过滤，未见正式回复）"
            md, bc_nav_override = _process_captain_bc_directives(ev, bot, ch, ts, thread_ts, md, "chatgptweb", my_uid)
            memory.add(mem, "chatgpt", md, acct=used, model=sett.get("model"))
            if ac:
                try:
                    ac.append_thread_memory(thread_ts, "ChatGPT-Web（回复）", md[:4000])
                except Exception as exc:
                    log.warning("thread memory response checkpoint failed thread=%s: %s", thread_ts, exc)
            if prog.get("paths"):
                memory.add(mem, "files", json.dumps(prog["paths"][-30:], ensure_ascii=False), acct=used)
            if bc_nav_override:
                out = bc_nav_override
            else:
                out = antigravity_style(md)   # 与 Antigravity 同一出站整形（固化，无开关）
                if not out:
                    out = md
            # 管理员 2026-10-19 铁律：派活必须 @ 回报
            try:
                import captains
                all_bots = set(captains.bot_ids().values())
                if user in all_bots and not ev.get("_bc_handled_breakdown"):
                    if not out.startswith("✅") and not out.startswith("⚠️") and not out.startswith("🔍"):
                        out = f"✅ 完成 <@{user}>\n\n" + out
            except Exception:
                pass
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
            slot = ev.get("_bypass_slot")
            proj_for_badge = str(ev.get("_project_url") or tsess.project_url(pinfo, used) or tsess.project_url(info, used) or "")
            proj_name = str(
                ev.get("_project_name")
                or _derive_thread_project_name(threads, project_key, pinfo, ch, thread_ts, msgs=msgs, raw_text=ev.get("text", ""), acct=used or "")
            )
            sess_name = str(
                ev.get("_session_name")
                or _derive_session_name(pinfo, ch, thread_ts, slot, str(ev.get("_bypass_label") or ""), ev.get("text", ""), acct=used or "", project_name=proj_name)
            )
            badge = _build_lane_badge(
                used=used or "",
                slot=slot,
                bp_lbl=str(ev.get("_bypass_label") or ""),
                conv=str(conv or ""),
                project_url=proj_for_badge,
                project_name=proj_name,
                session_name=sess_name,
            )
            out = _prepend_lane_badge(out, badge, user=str(user or ""))
            _TURN_CTX.skip_quiet_route = bool(ev.get("_bc_handled_breakdown"))
            try:
                post(bot, ch, thread_ts, out, sender_id=str(user or ""))
            except Exception as e:
                log.error("reply post failed after retries (%s); saving to disk", e)
                _save_failed_reply(ts, ch, thread_ts, out)
                raise
            finally:
                _TURN_CTX.skip_quiet_route = False
            with THREADS_LOCK:   # parallel workers: re-read so another thread's entry is not overwritten
                threads = jload("threads.json")
                rec = threads.get(project_key) or {}
                if project := ev.get("_project_url") or tsess.project_url(pinfo, used) or tsess.project_url(info, used) or tsess.project_url(rec, used):
                    tsess.set_project(rec, used, project)
                if proj_name and (not rec.get("project_name") or lcolors.is_placeholder_name(rec.get("project_name", ""))):
                    rec["project_name"] = proj_name
                if used and sess_name and not slot and not lcolors.is_placeholder_name(sess_name):
                    snames = rec.setdefault("session_names", {})
                    if isinstance(snames, dict) and (not snames.get(used) or lcolors.is_placeholder_name(str(snames.get(used) or ""))):
                        snames[used] = sess_name
                if not rec.get("acct") and used:
                    rec["acct"] = used
                conv_to_save = conv
                if conv_to_save and "/c/" in str(conv_to_save):
                    dupes = tsess.has_duplicate_url(threads, used, conv_to_save, project_key, target_slot=slot)
                    if dupes:
                        log.error(
                            "duplicate /c/ URL blocked acct=%s project=%s slot=%s dupes=%s url=%s",
                            used, project_key, slot or "main", dupes, str(conv_to_save)[-28:],
                        )
                        conv_to_save = None
                if slot:
                    if conv_to_save and "/c/" not in str(conv_to_save):
                        log.warning(
                            "bypass ok without /c url thread=%s slot=%s conv=%s",
                            project_key, slot, conv_to_save,
                        )
                    tsess.upsert_bypass(
                        rec, used, slot, conv_to_save if (conv_to_save and "/c/" in str(conv_to_save)) else None,
                        ts=ts, ok=True, label=ev.get("_bypass_label") or "",
                    )
                    log.info(
                        "thread %s bypass[%s:%s] -> %s project=%s",
                        project_key, slot, ev.get("_bypass_label") or "", tsess.summary(rec, used),
                        (tsess.project_url(rec, used) or "")[-24:],
                    )
                else:
                    prev_url, _prev_ts = convs.entry(rec, used)
                    if prev_url and conv_to_save and "/c/" in prev_url and "/c/" in str(conv_to_save):
                        prev_id = prev_url.rstrip("/").rsplit("/", 1)[-1]
                        got_id = str(conv_to_save).rstrip("/").rsplit("/", 1)[-1]
                        prev_proj = _extract_short_project_id(conv=prev_url)
                        got_proj = _extract_short_project_id(conv=str(conv_to_save))
                        same_proj = (not prev_proj) or (prev_proj == got_proj)
                        if prev_id and got_id and prev_id != got_id:
                            if ev.get("_recovery_new_conv") and same_proj and got_proj:
                                log.info("session rotated cleanly inside Project after refusal recovery kept=%s -> got=%s", prev_id[:12], got_id[:12])
                            else:
                                log.error(
                                    "session drift blocked thread=%s acct=%s kept=%s got=%s",
                                    project_key, used, prev_id[:12], got_id[:12])
                                conv_to_save = prev_url
                    convs.update(rec, acct=used, url=conv_to_save, ts=ts, ok=True, model_used=used_model)
                    log.info("thread %s conv map -> %s", project_key, tsess.summary(rec, used))
                threads[project_key] = rec
                jsave("threads.json", threads)
                info = rec
            clear_notices()
            react(bot, ch, ts, add="white_check_mark", remove="eyes")
        else:
            with THREADS_LOCK:
                threads = jload("threads.json")
                rec = threads.get(project_key) or {}
                if not ev.get("_bypass_slot"):
                    if state == "conv_error":
                        convs.drop(rec, used or "")
                    convs.update(rec, acct=used or "", url=None, ts=ts, ok=False)
                elif used and not rec.get("acct"):
                    rec["acct"] = used
                threads[project_key] = rec
                jsave("threads.json", threads)
                log.warning("thread %s kept conv map after %s: %s", project_key, state, convs.summary(rec))
            notice_key = state if state in web.NOTICE else ("refusal" if files.is_refusal(md) else "error")
            attempted = "、".join(attempted_accounts) or "无候选账号成功进入请求"
            if notice_key == "error" and ev.get("_last_ask_disk_full"):
                extra = (
                    f"宿主磁盘空间不足 (ENOSPC, /tmp free={web.disk_free_mb('/tmp')}MB)，"
                    f"未拉黑账号。已尝试账号：{attempted}。"
                    + (f"详情：{ev.get('_last_ask_error', '')}" if ev.get("_last_ask_error") else "")
                )
            else:
                extra = f"已尝试账号：{attempted}。" if notice_key == "error" else ""
            if notice_key in ("network_error", "unsupported"):
                try:
                    import netcheck
                    extra = netcheck.diagnose().get("human") or extra
                except Exception as e:
                    log.warning("netcheck diagnose failed: %s", e)
            notice(bot, ch, thread_ts, notice_key, used or "-", extra=extra)
            react(bot, ch, ts, add="warning", remove="eyes")
        try:
            import captains
            cap = captains.captain(thread_ts) or {}
            if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "chatgptweb"):
                summary = summarize(ev.get("text", ""))
                init_or_update_progress(ch, thread_ts, summary, "done" if (state == "ok" and md) else "failed",
                                        reason=state)
        except Exception as e:
            log.warning("failed to update progress done: %s", e)

    def loop(self):
        while not SHUTTING_DOWN:
            try:
                _prio, _seq, ev, bot, uid = Q.get(timeout=1)
            except queue.Empty:
                continue
            with ACTIVE_LOCK:
                ACTIVE_TASKS.add(ev.get("ts"))
            try:
                self.job(ev, bot, uid)
            except Exception as e:
                log.exception("job crashed: %s", e)
                try:
                    c_ch = ev.get("channel")
                    c_ts = ev.get("ts")
                    c_tts = ev.get("thread_ts") or c_ts
                    c_user = str(ev.get("user") or "")
                    if c_ch and c_ts:
                        react(bot, c_ch, c_ts, add="warning", remove="eyes")
                        pfx = f"<@{c_user}> " if c_user else ""
                        post(bot, c_ch, c_tts,
                             f"⚠️ {pfx}本条消息处理异常（`{type(e).__name__}: {str(e)[:120]}`），请重试或检查 `relay.log`。",
                             sender_id=c_user)
                except Exception as notify_err:
                    log.warning("crash notify failed: %s", notify_err)
            finally:
                with ACTIVE_LOCK:
                    ACTIVE_TASKS.discard(ev.get("ts"))
                try:
                    lane.leave(f"{APP}:{ev.get("channel")}:{ev.get("thread_ts") or ev.get("ts")}")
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
        uid = captains.bot_ids().get("chatgptweb") or ""
    except Exception:
        uid = ""
    PT.mark_live(uid, thread_ts, status == "doing", app=APP)
    PT.take_bar(thread_ts, "chatgptweb", reopen=status == "doing")

    try:
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
        pbar_script = os.path.join(bin_dir, "progress_bar.py")
        subprocess.Popen([sys.executable, pbar_script, "--once"])
    except Exception as e:
        log.warning("failed to trigger progress_bar: %s", e)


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
                if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "chatgptweb"):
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


def handle(ev, bot, my_uid):
    if ev.get("channel"):
        learn_channel(ev.get("channel"))
    txt = ev.get("text", "") or ""
    if my_uid and f"<@{my_uid}>" in txt:
        u = ev.get("user")
        if u != my_uid:
            if not (txt.startswith("收到，正在处理") or "任务进度" in txt or "PROGRESS_" in txt or txt.startswith("🇨🇳 收到")):
                ev = dict(ev)
                ev["type"] = "app_mention"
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
    if ts in SEEN or _seen_on_disk(ts):
        return
    with SEEN_LOCK:
        if ts in SEEN:
            return
        SEEN[ts] = 1
        while len(SEEN) > 2000: SEEN.popitem(last=False)
    _mark_seen_disk(ts)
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
    # Do NOT mutate global OPENAB_SENDER_ID here; worker threads bind sender_id in _TURN_CTX.

    # Check if Gemini is captain of this thread
    is_cap = False
    try:
        import captains
        d = captains.detect(raw_text)
        if d:
            uid, bname = captains.resolve(d)
            if uid == my_uid or bname in ("chatgptweb", APP):
                captains.record(thread_ts, "chatgptweb", "nlp", msg_ts=float(ts))
        cap = captains.captain(thread_ts) or {}
        is_cap = cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "chatgptweb")
    except Exception as e:
        log.warning("check captain error: %s", e)

    flag = "🇨🇳 " if is_cap else ""
    summary = summarize(raw_text)
    _pmode, _plabel = lane.parse_bypass(raw_text, ch=ch, thread_ts=thread_ts)
    lane_hint = _lookup_ack_lane_hint(ch, thread_ts, _pmode, _plabel, raw_text=raw_text)

    def _ack_and_progress():
        try:
            if user and not ev.get("bot_id"):
                receipt = (
                    f"{flag}<@{user}> 收到，正在处理「{summary}」\n{lane_hint}；进度见下方进度条。"
                    if summary
                    else f"{flag}<@{user}> 收到，正在处理\n{lane_hint}；进度见下方进度条。"
                )
                post(bot, ch, thread_ts, receipt, sender_id=str(user or ""))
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
    ev["_lane"] = lane.enter(f"{APP}:{ch}:{thread_ts}", text=raw_text, ch=ch, thread_ts=thread_ts)
    ev["_bypass_label"] = _plabel
    log.info("web lane=%s label=%s prio=%d thread=%s depth=%s", ev.get("_lane"), _plabel or "-", _event_priority(ev), thread_ts, lane.depth(f"{APP}:{ch}:{thread_ts}"))
    _enqueue(ev, bot, my_uid)


_CATCHUP_LOCK = threading.Lock()
_CATCHUP_CHANNELS = {"at": 0, "list": []}
CATCHUP_INTERVAL = int(os.environ.get("CHATGPTWEB_CATCHUP_SEC", "60"))


def _learned_channels() -> list[str]:
    """已知频道集合（持久化）。

    2026-11-02: 本 bot token 没有 `channels:read`，`conversations.list` / `users.conversations`
    / `conversations.info` 一律 missing_scope，导致 catch-up 永远拿到 0 个频道，
    Socket Mode 一掉线（TLS EOF）期间被 @ 的消息就彻底丢了（用户就在这段里 @ 了第二轮）。
    所以频道集合改为「从事件里学」：每个收到的 app_mention / message 事件都把 channel 记下来，
    并持久化到 state/channels-<app>.json；再叠加 threads.json 里历史出现过的频道与 config 配置。
    """
    path = os.path.join(STATE, f"channels-{APP}.json")
    got = jload(path) or []
    out = []
    for c in got if isinstance(got, list) else []:
        if isinstance(c, str) and c.startswith(("C", "G", "D")) and c not in out:
            out.append(c)
    # threads.json: key = "<app>:<channel>:<thread_ts>"
    try:
        th = jload(os.path.join(STATE, "threads.json")) or {}
        for k in th.keys():
            parts = str(k).split(":")
            if len(parts) >= 3 and parts[0] == APP:
                c = parts[1]
                if c.startswith(("C", "G", "D")) and c not in out:
                    out.append(c)
    except Exception:
        pass
    # config.json: {"apps": {...}} 或扁平的 {"channels": [...]}
    try:
        cfg = jload(os.path.join(DIR, "config.json")) or {}
        appcfg = ((cfg.get("apps") or {}).get(APP) or {})
        for c in (appcfg.get("channels") or cfg.get("channels") or []):
            if isinstance(c, str) and c.startswith(("C", "G", "D")) and c not in out:
                out.append(c)
    except Exception:
        pass
    return out


def learn_channel(ch: str):
    """收到任何事件都把频道记住，供 catch-up 掉线补消息使用。"""
    if not (isinstance(ch, str) and ch.startswith(("C", "G", "D"))):
        return
    path = os.path.join(STATE, f"channels-{APP}.json")
    try:
        cur = jload(path) or []
        if not isinstance(cur, list):
            cur = []
        if ch in cur:
            return
        cur.append(ch)
        jsave(path, cur)
    except Exception as e:
        log.warning("learn_channel failed %s: %s", ch, e)


def _bot_channels(bot) -> list[str]:
    """本 bot 能扫的频道：优先 API 列表，拿不到就退回本地学到的频道（10 分钟缓存）。"""
    now = time.time()
    if _CATCHUP_CHANNELS["list"] and now - _CATCHUP_CHANNELS["at"] < 600:
        return _CATCHUP_CHANNELS["list"]
    out = []
    try:
        cur = ""
        for _ in range(5):
            p = {"limit": 200, "exclude_archived": True,
                 "types": "public_channel,private_channel,mpim,im"}
            if cur:
                p["cursor"] = cur
            r = S.call("conversations.list", bot, p)
            if not r.get("ok"):
                break
            out += [c["id"] for c in (r.get("channels") or []) if not c.get("is_archived")]
            cur = ((r.get("response_metadata") or {}).get("next_cursor") or "")
            if not cur:
                break
    except Exception as e:
        log.warning("catchup conversations.list failed: %s", e)
    for c in _learned_channels():
        if c not in out:
            out.append(c)
    if not out:
        log.warning("catchup: conversations.list 0 channels 且本地也没有学到的频道")
    else:
        log.info("catchup channels=%s", ",".join(out))
    _CATCHUP_CHANNELS.update(at=now, list=out)
    return out


def _active_threads(now: float, max_age=43200, cap=12) -> list[tuple[str, str]]:
    """最近活跃的消息串 (channel, thread_ts)：来自 state/threads.json 的账本。

    2026-11-02: 用户要求「一个消息串 = 一个会话」，所以真实提问几乎都在 thread 里。
    而 `conversations.history` 只返回顶层消息，thread 内的 @ 完全看不到 —— 掉线期间
    被 @ 的 thread 回复就永远补不回来（用户第二轮 01:18 的消息就是这样丢的）。
    这里按账本把最近 24h 的 thread 拿出来，用 `conversations.replies` 精确补扫。
    """
    out = []
    try:
        th = jload(os.path.join(STATE, "threads.json")) or {}
    except Exception:
        return out
    for k, v in th.items():
        parts = str(k).split(":")
        if len(parts) < 3 or parts[0] != APP:
            continue
        ch, tts = parts[1], parts[2]
        if not (ch.startswith(("C", "G", "D")) and tts.replace(".", "").isdigit()):
            continue
        try:
            at = float((v or {}).get("at") or 0)
        except Exception:
            at = 0
        if at and now - at > max_age:
            continue
        out.append((at, ch, tts))
    out.sort(reverse=True)
    return [(c, t) for _at, c, t in out[:cap]]


def _is_my_reply(m: dict, my_uid: str) -> bool:
    return bool(m.get("user") == my_uid or (m.get("bot_id") and not m.get("user")))


def catch_up(bot, my_uid, lookback=900, limit=20):
    """补齐 Socket Mode 掉线期间漏掉的 @（Slack 不会重放事件，网络抖动时会整体丢消息）。

    两层扫描：
    1) 频道顶层消息（`conversations.history`）；
    2) 最近 24h 的消息串回复（`conversations.replies`）—— 真实提问基本都在 thread 里。
    只挑「@了我、不是我自己、还没处理过」的，走和 Socket Mode 完全相同的 handle() 入口
    （SEEN 去重，不会重复回答）。
    """
    if not (bot and my_uid) or not _CATCHUP_LOCK.acquire(blocking=False):
        return
    path = os.path.join(STATE, f"catchup-{APP}.json")
    first = not os.path.exists(path)
    if first:
        lookback = min(lookback, 180)     # 首次上线不翻旧账，只补最近 3 分钟
    try:
        st = jload(path) or {}
        now = time.time()

        def pick(msgs, cursor):
            got = []
            cur = float(cursor or 0)
            for m in msgs:                    # msgs 已按时间正序
                ts = str(m.get("ts") or "")
                if not ts or not ts.replace(".", "").isdigit():
                    continue
                if float(ts) <= cur:
                    continue
                if now - float(ts) > lookback:
                    continue
                if m.get("subtype"):
                    continue
                if _is_my_reply(m, my_uid):
                    continue
                if f"<@{my_uid}>" not in (m.get("text") or ""):
                    continue
                got.append(m)
            return got

        active_threads_set = set(_active_threads(now))
        for ch in _bot_channels(bot):
            try:
                r = S.call("conversations.history", bot, {"channel": ch, "limit": limit},
                           timeout=15, attempts=2)
            except Exception as e:
                log.warning("catchup history %s failed: %s", ch, e)
                continue
            if r.get("ok"):
                raw_msgs = r.get("messages") or []
                for m in raw_msgs:
                    if m.get("reply_count", 0) > 0 and m.get("ts"):
                        latest = float(m.get("latest_reply") or m["ts"])
                        if now - latest <= 86400:
                            active_threads_set.add((ch, str(m["ts"])))
                msgs = list(reversed(raw_msgs))
                for m in pick(msgs, st.get(ch, "0")):
                    ev = {"type": "app_mention", "channel": ch, "ts": str(m["ts"]),
                          "user": m.get("user"), "text": m.get("text") or ""}
                    if m.get("thread_ts"):
                        ev["thread_ts"] = m["thread_ts"]
                    if _seen_on_disk(ev["ts"]):
                        continue
                    log.info("catchup mention ch=%s ts=%s user=%s (socket 漏掉的)",
                             ch, ev["ts"], ev.get("user"))
                    try:
                        handle(ev, bot, my_uid)
                    except Exception as e:
                        log.warning("catchup handle failed ts=%s: %s", ev["ts"], e)
                if r.get("messages"):
                    top = str((r["messages"][0] or {}).get("ts") or "")
                    if top.replace(".", "").isdigit() and float(top) > float(st.get(ch, "0") or 0):
                        st[ch] = top
                        jsave(path, st)

        # 2) thread 补扫：cursor 存在 st["<ch>/<thread_ts>"]，初值 = 串内最后一条本 bot 回复
        for ch, tts in list(active_threads_set)[:25]:
            key = f"{ch}/{tts}"
            try:
                rr = S.call("conversations.replies", bot,
                            {"channel": ch, "ts": tts, "limit": 50},
                            timeout=15, attempts=2)
            except Exception as e:
                log.warning("catchup replies %s/%s failed: %s", ch, tts, e)
                continue
            if not rr.get("ok"):
                continue
            msgs = sorted([m for m in (rr.get("messages") or []) if m.get("ts")],
                          key=lambda m: float(m["ts"]))
            cursor = st.get(key)
            if cursor is None:
                mine = [float(m["ts"]) for m in msgs if _is_my_reply(m, my_uid)]
                cursor = str(max(mine)) if mine else "0"
                st[key] = cursor
                jsave(path, st)
            for m in pick(msgs, cursor):
                ev = {"type": "app_mention", "channel": ch, "ts": str(m["ts"]),
                      "thread_ts": tts, "user": m.get("user"),
                          "text": m.get("text") or ""}
                if _seen_on_disk(ev["ts"]):
                    continue
                log.info("catchup thread mention ch=%s thread=%s ts=%s user=%s (socket 漏掉的)",
                         ch, tts, ev["ts"], ev.get("user"))
                try:
                    handle(ev, bot, my_uid)
                except Exception as e:
                    log.warning("catchup thread handle failed ts=%s: %s", ev["ts"], e)
            newest = max([float(m["ts"]) for m in msgs] or [float(cursor)])
            if str(newest) != st.get(key):
                st[key] = str(newest)
                jsave(path, st)
    finally:
        _CATCHUP_LOCK.release()


def _catchup_forever():
    """后台常驻：每 CATCHUP_INTERVAL 秒补一次，网络抖动也不丢 @。"""
    time.sleep(8)
    while True:
        try:
            bot = S.app_token(APP, "bot")
            if not bot:
                time.sleep(CATCHUP_INTERVAL)
                continue
            a = S.call("auth.test", bot)
            if a.get("ok"):
                # lookback=1800：TLS 抖动常连续几分钟掉线，15 分钟窗口会漏掉中间被 @ 的消息
                catch_up(bot, a.get("user_id"), lookback=1800)
        except Exception as e:
            log.warning("catchup loop error: %s", type(e).__name__ + ": " + str(e)[:150])
        time.sleep(CATCHUP_INTERVAL)


async def run_once():
    app, bot = S.app_token(APP, "app"), S.app_token(APP, "bot")
    if not app or not bot:
        log.info("tokens missing; idling"); await asyncio.sleep(60); return
    a = S.call("auth.test", bot); my_uid = a.get("user_id")
    if not a.get("ok"): log.error("auth.test: %s", a.get("error"))
    r = S.call("apps.connections.open", app)
    if not r.get("ok"):
        log.error("connections.open: %s", r.get("error")); await asyncio.sleep(60); return
    # 专线代理抖动时（2026-11-01 23:49~00:10 实测 CONNECT 通但 TLS 卡死），
    # 只走代理会一直连不上 Slack → bot 整体离线。这里先代理、失败立刻直连兜底。
    ws = None
    for px in ((S.PROXY, None) if S.PROXY else (None,)):
        try:
            ws = await websockets.connect(r["url"], proxy=px, max_size=None, ping_interval=20)
            if px is None and S.PROXY:
                log.warning("socket mode connected via DIRECT (proxy %s unusable)", S.PROXY)
            break
        except Exception as e:
            log.warning("socket mode connect failed (proxy=%s): %s", px, type(e).__name__ + ": " + str(e)[:120])
    if ws is None:
        raise RuntimeError("socket mode connect failed on proxy and direct")
    async with ws:
        log.info("connected bot_uid=%s acct=%s", my_uid, account())
        threading.Thread(target=lambda: catch_up(bot, my_uid, lookback=600), daemon=True, name="catchup-now").start()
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
    if os.environ.get("CHATGPTWEB_WARM", "1") not in ("0", "false", "no"):
        threading.Thread(target=warm_preferred, daemon=True, name="warm-preferred").start()
    for i in range(NUM_WORKERS):
        threading.Thread(target=Worker().loop, daemon=True, name=f"worker-{i+1}").start()
    threading.Thread(target=_catchup_forever, daemon=True, name="catchup").start()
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

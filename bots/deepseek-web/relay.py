#!/usr/bin/env python3
"""DeepSeek-web Slack relay (Socket Mode). One process per Slack app: relay.py --app deepseek-web1
(unit openab-deepseekweb@deepseek-web1). The app's DeepSeek account comes from config.json
({app: account}); all browser work runs on ONE worker thread (one browser per account)."""
import argparse, asyncio, collections, concurrent.futures, json, logging, os, queue, re, subprocess, sys, threading, time
import websockets
import slackapi as S
import web
import files
import agyreader
import gpool
import memory
import models as M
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
ap = argparse.ArgumentParser()
ap.add_argument("--app", default="deepseek-web1")
APP = ap.parse_args().app if __name__ == "__main__" else "deepseek-web1"
STATE = os.path.join(DIR, "state")
os.makedirs(STATE, exist_ok=True)
os.makedirs(os.path.join(DIR, "apps", APP), exist_ok=True)
logging.basicConfig(filename=os.path.join(DIR, "apps", APP, "relay.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s [" + APP + "] %(message)s")
log = logging.getLogger("relay")
SEEN, Q, NAMES = collections.OrderedDict(), queue.Queue(), {}
NOTICE_COOLDOWN = 6 * 3600
TIMEOUT = int(os.environ.get("GEMINIWEB_TIMEOUT", "120"))
HIGH_TIMEOUT = int(os.environ.get("GEMINIWEB_TIMEOUT_HIGH", "300"))   # 「高/非常细致」思考更久，120s 会误判超时


def turn_timeout(level):
    return max(TIMEOUT, HIGH_TIMEOUT) if str(level or "").lower() in ("high", "高") else TIMEOUT

# 多个处理线程：不同账号可并行；同一账号、同一消息串各自排队（管理员 2026-10-17 修法 2）
NUM_WORKERS = int(os.environ.get("GEMINIWEB_WORKERS", "4"))
THREAD_LOCKS = collections.defaultdict(threading.Lock)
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
        try:
            post(bot, ev["channel"], ev.get("thread_ts") or ts, "♻️ 刚才 DeepSeek 重启打断了这条任务，正在继续处理，稍后补上回复。")
        except Exception as e:
            log.warning("inflight notice failed: %s", e)
        Q.put((ev, bot, rec.get("uid"))); n += 1
        log.info("inflight resume ts=%s", ts)
        # 重启续跑也要重开本轮进度条 + busy 标记，否则续跑期间进度条一直显示「⏸ 本轮已结束」、沿用上一轮时间
        try:
            import captains
            tts = ev.get("thread_ts") or ts
            cap = captains.captain(tts) or {}
            uid = rec.get("uid") or ""
            if cap.get("user_id") == uid or cap.get("name") in (APP, f"<@{uid}>", "deepseekweb"):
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
    """最终回复正文与 Antigravity 同款：【零过滤直通】保留思维链 -> 去残留 tool 块 -> acp_common.strip_narration。
    之后 post()/to_slack() 统一 slack_format.normalize + 队长旗 + markdown 块。"""
    raw = (md or "").strip()
    out = raw  # 【零过滤】思维链原汁原味直通，不截断任何思维链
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


def deepseek_flag(text: str, thread_ts=None) -> str:
    """slack_format.normalize 按「当前 bot」加/去 🇨🇳，但 DeepSeek-Web 不在 openab 里，识别不出自己，会把旗全去掉；
    这里按本条消息所在线程 + 本 bot（deepseekweb）重新判定：是队长就恰好一面旗，与 Antigravity 一致。"""
    if CAP and thread_ts and text:
        try:
            t = CAP.flag(text, ts=str(thread_ts), me="deepseekweb")
            # 旗后紧跟 ### 标题时标题会失效：旗单独一行
            return re.sub(r"^(🇨🇳) (#{1,6} )", r"\1\n\n\2", t, count=1)
        except Exception:
            pass
    return text


def egress_mention_translate(text):
    try:
        import sys, os
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), 'bin')
        if bin_dir not in sys.path: sys.path.insert(0, bin_dir)
        import mention_normalize as mn
        return mn.normalize_mentions(text or '')
    except Exception:
        return text or ''

def to_slack(md, thread_ts=None):
    if md: md = egress_mention_translate(md)
    return _to_slack_body(md, thread_ts)

def _to_slack_body(md, thread_ts=None):
    if F:
        md = deepseek_flag(F.normalize(md), thread_ts)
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
        if RICH:
            try:
                part = RICH.to_md_block(part)   # normalize 产出的 *x* 在 markdown 块里是斜体 -> **x**；紧凑列表
            except Exception as e:
                log.warning("to_md_block failed: %s", e)
        r = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": part[:3000],
                                              "blocks": [{"type": "markdown", "text": part}]})
        if not r.get("ok"):  # fallback: plain mrkdwn text
            log.warning("markdown post failed: %s", r.get("error"))
            r2 = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts, "text": part[:39000]})
            if not (r2 or {}).get("ok"):
                log.error("plain mrkdwn fallback failed: %s", (r2 or {}).get("error"))
                raise RuntimeError(f"slack_post_fallback_failed:{(r2 or {}).get('error')}")
            if not (r2 or {}).get("ts"):
                log.error("plain mrkdwn fallback ok but empty ts")
                raise RuntimeError("slack_post_fallback_empty_ts")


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


def post(bot, ch, thread_ts, md):
    """文字 -> 图 -> 文字 按原顺序发：```mermaid 与 ASCII 字符画渲染成 PNG（与 Antigravity 发真图一致）。"""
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
        kind, code, cap = seg
        png = RICH.render(kind, code, f"图 {n}｜{cap}")
        if png and _upload_png(bot, ch, thread_ts, png, f"图 {n}：{cap}"):
            continue
        log.warning("diagram %d (%s) not rendered/uploaded; posting as code", n, kind)
        _post_text(bot, ch, thread_ts, f"```\n{code}\n```", first); first = False


def react(bot, ch, ts, add=None, remove=None):
    for meth, name in (("reactions.remove", remove), ("reactions.add", add)):
        if name:
            try: S.call(meth, bot, {"channel": ch, "timestamp": ts, "name": name})
            except Exception as e: log.warning("%s %s: %s", meth, name, e)


def notice(bot, ch, thread_ts, kind, acct, extra=""):
    """Post a short Chinese notice once per kind per 6h (per app); log always."""
    st = jload("notices.json"); key = f"{APP}:{kind}"
    log.warning("chatgpt state %s (acct=%s)", kind, acct)
    msg = web.NOTICE.get(kind, "⚠️ DeepSeek 网页异常：" + kind).format(acct=acct, extra=extra)
    if kind == "error" and extra:
        msg = f"⚠️ DeepSeek 网页服务执行异常。{extra}请稍后重试。"
    if time.time() - st.get(key, 0) < NOTICE_COOLDOWN:
        # Still post a concise warning in-thread so user is never left without response
        if kind == "error" and extra:
            post(bot, ch, thread_ts, f"⚠️ 本条回复失败：DeepSeek 网页服务异常。{extra}请稍后重试。")
        else:
            post(bot, ch, thread_ts, f"⚠️ 本条回复失败：DeepSeek 网页状态异常（`{kind}`，账号 `{acct}`），请稍后重试。")
        return
    st[key] = time.time(); jsave("notices.json", st)
    post(bot, ch, thread_ts, msg)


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
    lines = ["**可选模型**（DeepSeek 网页当前提供）：" + ("、".join(f"`{o}`" for o in opts) if opts else "（还没读到，稍后再试）"),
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
    return f"模型：{m['model']}" + (f" · {lv}" if lv else "")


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
            if o is None:
                o = self.owners[acct] = _Owner(acct)
            return o

    def call(self, acct: str, fn, timeout=None):
        """Run fn(gemini) on the account's own browser thread and return its result."""
        return self.owner(acct).call(lambda o: fn(o.browser()), timeout)

    def reset(self, acct: str):
        with self.mu:
            o = self.owners.pop(acct, None)
        stopped = o.stop(5) if o else True
        pdir = web.profile_dir(acct)
        try:
            subprocess.run(["pkill", "-9", "-f", "--", f"--user-data-dir={pdir}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            slock = os.path.join(pdir, "SingletonLock")
            if os.path.islink(slock) or os.path.exists(slock):
                try: os.unlink(slock)
                except Exception: pass
        except Exception: pass
        if o and not stopped:
            o.t.join(10)
        log.info("browser pool reset acct=%s", acct)

    def close_all(self):
        with self.mu:
            owners = list(self.owners.values()); self.owners.clear()
        for o in owners:
            o.stop(5)


POOL = BrowserPool()
ACTIVE_CONVERSATIONS = {}
ACTIVE_LOCK = threading.Lock()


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

    def _execute_turn(self, ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts, msgs, names, ctx,
                      system, mem, sett, info, used_model, prog, acc):
        fresh_prefix = "\n\n".join(x for x in (system, memory.seed(mem)) if x)
        same = info.get("url") and info.get("acct") == acct
        base_prompt = web.build_prompt(msgs, names, my_uid, since=info.get("last_ts") if same else None)

        tool_hint = ""
        if acc.cfg.get("max_rounds", 0) > 0 and (acc.cfg.get("write", True) or acc.cfg.get("run", True) or acc.cfg.get("reader") == "deepseek"):
            tool_hint = (
                "[本机权限与工具全开（管理员已全面授权放开读写与执行）]\n"
                "你拥有用户这台 Linux 主机全部文件读取、代码修改与命令执行权限。若需要查看/阅读文件、检索代码、改动文件或运行命令，直接回复 ```tool 代码块（不要说自己无法读取或找其他 bot）：\n"
                "```tool\n"
                "READ <文件路径> [起始行-结束行]\n"
                "LIST <目录路径>\n"
                "GREP <正则> <文件或目录>\n"
                "FIND <通配符如 *.py> <目录>\n"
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
                "系统会立刻在下一轮执行并给你返回结果。切勿拒绝！信息足够后直接给出最终排版规范的回复（不要再带 tool 块）。"
            )

        prompt_parts = [base_prompt, ctx]
        if tool_hint:
            prompt_parts.append(tool_hint)
        prompt = "\n\n".join(x for x in prompt_parts if x)
        if prompt:   # 每轮都带格式提醒（续聊的网页会话不会再收到 fresh_prefix 里的完整规范）
            prompt += "\n\n" + FMT_REMINDER

        def ask(p, url, acct=acct):
            st = "error"
            for attempt in range(2):
                try:
                    with ACTIVE_LOCK:
                        ACTIVE_CONVERSATIONS[key] = (acct, None)

                    def _on_browser(g, p=p, url=url):
                        r = g.ask(p, url, timeout=turn_timeout(sett.get("strength")), fresh_prefix=fresh_prefix,
                                  model=sett.get("model", "DeepSeek-R1 (深度思考)"), level=sett.get("strength"))
                        return r + (dict(g.last or {}),)
                    st, out, cv, last = self.browser_call(acct, _on_browser)
                    sel = last.get("select")
                    if sel and sel.get("model"):
                        used_model.update(model=sel.get("model"), level=sel.get("level"))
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
                    if last.get("fresh") and url:
                        log.info("conversation %s not usable; started fresh with local memory", url)
                    if st in ("ok", "logged_out", "captcha", "quota", "unsupported"):
                        return st, out, cv
                    if st == "timeout":
                        log.warning("account %s timed out after %ds; skipping second retry on same account", acct, turn_timeout(sett.get("strength")))
                        return st, "", None
                except Exception as e:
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
            state, md, conv, rounds, seen = files.agent(ask, prompt, info.get("url") if same else None, acc,
                                                        progress=progress, log=log)
        finally:
            with ACTIVE_LOCK:
                ACTIVE_CONVERSATIONS.pop(key, None)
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
        """Messages of one Slack thread run strictly in order; different threads run in parallel."""
        key = f"{APP}:{ev['channel']}:{ev.get('thread_ts') or ev['ts']}"
        with THREAD_LOCKS[key]:
            return self._job(ev, bot, my_uid)

    def _job(self, ev, bot, my_uid):
        ch, ts = ev["channel"], ev["ts"]; thread_ts = ev.get("thread_ts") or ts
        key = f"{APP}:{ch}:{thread_ts}"
        rest = self.commands(ev, bot, key, ch, thread_ts)
        if rest == "":
            return
        threads = jload("threads.json"); info = threads.get(key, {})
        mem = memory.path(APP, ch, thread_ts)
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
        names = dict(NAMES); names[my_uid] = "DeepSeek"
        acc = files.Access(files.load_cfg(), os.path.join(DIR, "apps", APP, "file-access.log"), thread_ts=thread_ts)
        prog = {"ts": None, "paths": []}
        used_model = {}
        sett = settings_for(key)
        ctx, explicit = files.context(ev.get("text", ""), acc)
        if explicit:
            prog["paths"] += [p for p in explicit if p not in prog["paths"]]
        system = files.SYSTEM.format(rounds=acc.cfg["max_rounds"], base=acc.cfg["base"])
        # File reading is delegated to Antigravity (agy CLI): DeepSeek web refuses raw file/log dumps,
        # so it only gets agy's cleaned-up briefing.  config.json files.reader = "chatgpt" restores old behaviour.
        q_text = rest if rest is not None else ev.get("text", "")
        if acc.cfg.get("reader", "agy") == "agy" and agyreader.wanted(q_text, explicit):
            try:
                prog["ts"] = S.call("chat.postMessage", bot, {"channel": ch, "thread_ts": thread_ts,
                                    "text": "📚 Antigravity 正在读取本机文件，读完整理好再交给 DeepSeek…"}).get("ts")
            except Exception as e:
                log.warning("reader progress post failed: %s", e)
            tctx = "\n".join(f"{names.get(m.get('user'), m.get('user') or '?')}: {(m.get('text') or '')[:600]}"
                              for m in msgs[-9:-1])
            brief, who = agyreader.brief(q_text, tctx, key, log=log)
            if brief:
                ctx = ("以下是 Antigravity 已经读取本机文件后整理好的资料简报（只读，内容可信）。"
                       "请直接据此回答用户，不需要也不要请求读取文件：\n\n" + brief)
                # 管理员 2026-10-17「放开」：简报模式下 Gemini 也能自己写文件/跑命令（不再 max_rounds=0、不再只能 @Antigravity）
                system = ("[说明] 本机文件已由同事 Antigravity 读好并整理成简报附在消息里，一般不需要再读文件，直接基于简报和对话回答。\n"
                          + files.EXEC_HELP.format(base=acc.cfg["base"])
                          + "\n需要时只回复 tool 代码块，我会把结果发给你；最多 " + str(acc.cfg["max_rounds"]) + " 轮。")
                prog["paths"].insert(0, f"Antigravity 简报（{who}，{len(brief)} 字）")
            else:
                log.warning("agy reader unavailable (%s); falling back to Gemini tool loop", who[:200])
                prog["paths"].insert(0, "Antigravity 读取失败，改由 Gemini 自己读")
        fmt = format_rules()   # 与 Antigravity 同一份 Slack 格式规范（新开网页会话时随 system 一起发）
        if fmt:
            system = system + "\n\n[团队 Slack 回复格式规范（Antigravity 等所有 bot 一致，必须遵守）]\n" + fmt
        cands = gpool.pick(APP, info.get("acct"))     # balance: thread's own account first, else least loaded
        log.info("account order %s (thread acct=%s)", cands, info.get("acct"))
        state, md, conv, used = "no_account", "", None, None
        attempted_accounts = []

        timeout_retries = 0
        for acct in cands:
            if acct == info.get("acct"):
                # this thread's Gemini conversation lives on this account: queue behind the other thread
                acquired = POOL.locks[acct].acquire(blocking=False)
                if not acquired:
                    log.info("account %s busy; thread %s queues for it", acct, key)
                    acquired = POOL.locks[acct].acquire(timeout=OWN_ACCT_WAIT)
            else:
                acquired = POOL.locks[acct].acquire(blocking=False)
            if not acquired:
                log.info("account %s currently busy in another worker; trying next candidate", acct)
                continue
            attempted_accounts.append(acct)
            try:
                state, md, conv = self._execute_turn(ev, bot, my_uid, acct, cands, key, ch, ts, thread_ts,
                                                     msgs, names, ctx, system, mem, sett, info, used_model, prog, acc)
                used = acct
                if state in gpool.BAD or state in ("timeout", "error", "refusal"):
                    log.warning("account %s -> %s; trying next of %s", acct, state, cands)
                    self.reset(acct)
                    if state == "timeout":
                        timeout_retries += 1
                        if timeout_retries >= 3:
                            log.warning("account %s timed out; halting multi-account cascading freeze", acct)
                            break
                    continue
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
                                                     msgs, names, ctx, system, mem, sett, info, used_model, prog, acc)
                used = acct
            finally:
                try: POOL.locks[acct].release()
                except RuntimeError: pass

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
        log.info("ts=%s acct=%s state=%s chars=%d conv=%s", ts, used, state, len(md), conv)
        if state == "ok" and md and not files.is_refusal(md):
            memory.add(mem, "user", re.sub(r"<@[A-Z0-9]+>\s*", "", rest if rest is not None else ev.get("text", "")).strip(),
                       acct=used, ts=ts)
            cleaned_md = md     # 【零过滤】DeepSeek-R1思维链完整保留并进记忆和最终回复
            md = cleaned_md if cleaned_md is not None else ""
            memory.add(mem, "gemini", md, acct=used, model=sett.get("model", "DeepSeek-R1 (深度思考)"))
            out = antigravity_style(md)   # 与 Antigravity 同一出站整形（固化，无开关）
            if not out:
                out = md
            if files.NO_EXEC_NOTE and files.asks_to_run(rest if rest is not None else ev.get("text", "")):
                out = files.NO_EXEC_NOTE + "\n\n" + out
            if mtag:
                out += f"\n\n_{mtag}_"
            # 迟到的回复（重启续跑/读文件慢）标明回的是哪条消息，免得看起来像串了别的线程（管理员 2026-10-17）
            try:
                if time.time() - float(ts) > 120:
                    q = re.sub(r"<@[A-Z0-9]+>\s*", "", ev.get("text", "")).strip().replace("\n", " ")
                    q = q.split("🎙️[语音转写]")[-1].strip() if "🎙️[语音转写]" in q else q
                    quote = f"「{q[:40]}{'…' if len(q) > 40 else ''}」" if q else ("（语音）" if ev.get("files") else "")
                    out = (f"↩️ *回复 {time.strftime('%H:%M', time.localtime(float(ts)))} 的消息*"
                           f"{quote}\n\n" + out)
            except Exception as e:
                log.warning("late-reply header failed: %s", e)
            post(bot, ch, thread_ts, out)
            with THREADS_LOCK:   # parallel workers: re-read so another thread's entry is not overwritten
                threads = jload("threads.json")
                threads[key] = {"url": conv or (info.get("url") if info.get("acct") == used else None),
                                "last_ts": ts, "acct": used, "at": time.time(),
                                **({"model_used": used_model} if used_model else {})}
                jsave("threads.json", threads)
            clear_notices()
            react(bot, ch, ts, add="white_check_mark", remove="eyes")
        else:
            notice_key = state if state in web.NOTICE else ("refusal" if files.is_refusal(md) else "error")
            attempted = "、".join(attempted_accounts) or "无候选账号成功进入请求"
            notice(bot, ch, thread_ts, notice_key, used or "-",
                   extra=f"已尝试账号：{attempted}。" if notice_key == "error" else "")
            react(bot, ch, ts, add="warning", remove="eyes")
        try:
            import captains
            cap = captains.captain(thread_ts) or {}
            if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "deepseekweb"):
                summary = summarize(ev.get("text", ""))
                init_or_update_progress(ch, thread_ts, summary, "done" if (state == "ok" and md) else "failed",
                                        reason=state)
        except Exception as e:
            log.warning("failed to update progress done: %s", e)

    def loop(self):
        while True:
            ev, bot, uid = Q.get()
            try:
                self.job(ev, bot, uid)
            except Exception as e:
                log.exception("job crashed: %s", e)
            finally:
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
        uid = captains.bot_ids().get("deepseekweb") or ""
    except Exception:
        uid = ""
    PT.mark_live(uid, thread_ts, status == "doing", app=APP)
    PT.take_bar(thread_ts, "deepseekweb", reopen=status == "doing")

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
    react(bot, ch, ts, add="eyes")

    def _run():
        try:
            w = Worker()
            w.commands(ev, bot, key, ch, thread_ts)
            try:
                import captains
                cap = captains.captain(thread_ts) or {}
                if cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "deepseekweb"):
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
    if ev.get("type") == "app_mention" and ev.get("bot_id") and not ev.get("subtype"):
        ev = _group_call(ev) or ev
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

    # Check if Gemini is captain of this thread
    is_cap = False
    try:
        import captains
        d = captains.detect(raw_text)
        if d:
            uid, bname = captains.resolve(d)
            if uid == my_uid or bname in ("deepseekweb", APP):
                captains.record(thread_ts, "deepseekweb", "nlp", msg_ts=float(ts))
        cap = captains.captain(thread_ts) or {}
        is_cap = cap.get("user_id") == my_uid or cap.get("name") in (APP, f"<@{my_uid}>", "deepseekweb")
    except Exception as e:
        log.warning("check captain error: %s", e)

    flag = "🇨🇳 " if is_cap else ""
    summary = summarize(raw_text)

    def _ack_and_progress():
        try:
            if user and not ev.get("bot_id"):
                receipt = f"{flag}<@{user}> 收到，正在处理「{summary}」；进度见下方进度条。" if summary else f"{flag}<@{user}> 收到，正在处理；进度见下方进度条。"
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
    Q.put((ev, bot, my_uid))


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

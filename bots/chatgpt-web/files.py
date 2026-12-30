"""Local file access + execution for the Gemini-web bot.

Two modes:
  * explicit paths in the user's message  -> context()   (inlined into the prompt)
  * agentic tool loop                     -> agent()     (Gemini answers with ```tool blocks:
        LIST <path> | READ <path> [start-end] | GREP <regex> <path> | FIND <glob> <path>
        WRITE/APPEND/REPLACE <path> (block ending in EOF) | RUN <bash command>)
Write/run were opened up by Mia on 2026-10-17 ("放开"); toggle with config.json files.write / files.run.
Deny rules apply to the symlink-resolved path for reads AND writes; RUN refuses commands that mention
sensitive files and obviously destructive commands. Overwritten files are backed up to state/write-backups/. Config: config.json -> "files": {allow_roots, deny_globs, base, ...}.
"""
from __future__ import annotations

import fnmatch, hashlib, json, os, re, shlex, shutil, stat, subprocess, time

DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
DEFAULT_DENY = [
    "**/.env*", "*token*", "*.token", "*secret*", "*.pem", "*.key", "id_rsa*",
    "~/.ssh/**", "~/.gnupg/**", "**/.ssh/**", "**/.gnupg/**", "**/webhook.json", "**/webhook.json.*", "**/accounts.json",
    DIR + "/profiles/**", DIR + "/profiles_staging/**", DIR + "/chatgptweb_donut_profiles/**", "~/.config/google-chrome/**", "~/.config/chromium/**", "~/snap/chromium/**",
    "~/.mozilla/**", "~/.cache/ms-playwright/**", "~/.config/*/Cookies", "**/.config/*/Cookies", "**/Cookies", "/proc/**", "/sys/**", "/dev/**",
]
DEFAULTS = {"allow_roots": ["/"], "deny_globs": DEFAULT_DENY, "base": os.path.dirname(DIR),
            "file_max": 10_000, "total_max": 30_000, "max_rounds": 20, "time_budget": 1200,
            "list_depth": 2, "list_max": 200, "grep_max": 100, "find_max": 150,
            "round_max": 4_000, "retry_max": 3_000, "reader": "chatgpt",
            "write": True, "run": True, "run_timeout": 180, "run_out_max": 6_000}
BACKUP_DIR = os.path.join(DIR, "state", "write-backups")
RUN_SENSITIVE = re.compile(r"token|secret|\.env|id_rsa|\.ssh\b|\.gnupg|cookies|accounts\.json|webhook\.json|"
                           r"chatgptweb/profiles|chatgptweb_donut_profiles|google-chrome|chromium|\.mozilla|ms-playwright|\.pem\b|\.key\b|/proc\b|/sys\b|/dev(?!(?:/(?:null|zero|urandom|random|stdout|stderr|stdin|fd)\b))\b", re.I)
RUN_DANGER = re.compile(r"\brm\s+(-\w+\s+)*(/|~|\$HOME|/home/ubuntu)/?(\*)?(\s|$)|\bmkfs|\bdd\b[^\n]*\bof=/dev/|"
                        r"\b(shutdown|reboot|poweroff|halt)\b|:\(\)\s*\{|>\s*/dev/(?:sd|nvme|vd|hd|xvd|mmcblk|loop|ram|mem|kmem)|\bchmod\s+-R\s+\S+\s+/(\s|$)|"
                        r"\bchown\s+-R\s+\S+\s+/(\s|$)|\bgit\s+push\b[^\n]*--force", re.I)
SELF_SVC = re.compile(r"\bsystemctl\b[^\n]*\b(restart|stop|kill)\b[^\n]*openab-chatgptweb", re.I)
BLOCK_OPS = ("WRITE", "APPEND", "REPLACE")
TEXT_EXT_SKIP = re.compile(r"\.(png|jpe?g|gif|webp|pdf|zip|gz|tgz|xz|bz2|7z|so|o|a|pyc|class|jar|bin|exe|db|sqlite\d?|woff2?|ttf|mp[34]|mov|avi|ico)$", re.I)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", ".mypy_cache", ".pytest_cache"}


def load_cfg(path=os.path.join(DIR, "config.json")) -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update((json.load(open(path)) or {}).get("files") or {})
    except (FileNotFoundError, ValueError):
        pass
    return cfg


class Access:
    def __init__(self, cfg=None, log_path=None, thread_ts=None):
        self.cfg = cfg or load_cfg()
        self.log_path = log_path
        self.thread_ts = thread_ts
        self.roots = [os.path.realpath(os.path.expanduser(r)) for r in self.cfg["allow_roots"]]
        deny = []
        real_home = os.environ.get("BOTS_REAL_HOME") or "/home/ubuntu"
        for g in self.cfg["deny_globs"]:
            exp = os.path.expanduser(g)
            deny.append(exp)
            if g.startswith("~/") and os.path.isdir(real_home) and real_home != HOME:
                deny.append(real_home + g[1:])
            pre = exp[:-3] if exp.endswith("/**") else exp
            if os.path.exists(pre):
                r_pre = os.path.realpath(pre)
                if r_pre != pre:
                    deny.append(r_pre + ("/**" if exp.endswith("/**") else ""))
        self.deny = deny
        self.used = 0

    def is_chatgpt_captain(self, ts: str | None = None) -> bool:
        thread_ts = ts or self.thread_ts
        if not thread_ts:
            return False
        try:
            import sys
            bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
            if bin_dir not in sys.path:
                sys.path.insert(0, bin_dir)
            import captains
            return captains.is_me(thread_ts, "chatgpt") or captains.is_me(thread_ts, "chatgptweb")
        except Exception:
            return False

    is_gemini_captain = is_chatgpt_captain

    # ---------- policy ----------
    def resolve(self, p: str) -> str:
        p = os.path.expanduser(p.strip().strip("`'\""))
        if not os.path.isabs(p):
            p = os.path.join(os.path.expanduser(self.cfg["base"]), p)
        return os.path.realpath(p)

    def denied(self, real: str) -> str | None:
        """Reason string if denied, else None. `real` must be resolved."""
        if not any(real == r or real.startswith(r.rstrip("/") + "/") for r in self.roots):
            return "outside allow_roots"
        base = os.path.basename(real)
        for g in self.deny:
            if "/" in g:
                pre = g[:-3] if g.endswith("/**") else None
                if pre and not any(c in pre for c in "*?[") and (real == pre or real.startswith(pre + "/")):
                    return "deny " + g
                if fnmatch.fnmatch(real, g) or (g.startswith("**/") and fnmatch.fnmatch(base, g[3:])):
                    return "deny " + g
            elif fnmatch.fnmatch(base.lower(), g.lower()):
                return "deny " + g
        return None

    def log(self, op, path, ok, note=""):
        if not self.log_path:
            return
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        with open(self.log_path, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {op} {path} {'ok' if ok else 'DENIED'} {note}\n")

    def check(self, op, p, note=""):
        real = self.resolve(p)
        why = self.denied(real)
        shown = real if real == os.path.expanduser(p) else f"{p} -> {real}"
        self.log(op, f"{note!r} in {shown}" if note else shown, why is None, why or "")
        return real, why

    @staticmethod
    def is_binary(real) -> bool:
        if TEXT_EXT_SKIP.search(real):
            return True
        try:
            with open(real, "rb") as f:
                chunk = f.read(4096)
        except OSError:
            return True
        return b"\0" in chunk

    def budget(self, text: str) -> str:
        left = self.cfg["total_max"] - self.used
        if left <= 0:
            return "[总预算已用完，未读取]"
        if len(text) > left:
            text = text[:left] + "\n[…总预算用完，已截断]"
        self.used += len(text)
        return text

    # ---------- tools ----------
    def read(self, p, start=None, end=None) -> str:
        real, why = self.check("READ", p)
        if why: return f"[拒绝 {p}: {why}]"
        if os.path.isdir(real): return self.list(p)
        if not os.path.isfile(real): return f"[不存在或不是普通文件: {real}]"
        if self.is_binary(real): return f"[二进制文件，跳过: {real}]"
        try:
            lines = open(real, encoding="utf-8", errors="replace").read().splitlines()
        except OSError as e:
            return f"[读取失败 {real}: {e.strerror}]"
        s = max(1, int(start or 1)); e = min(len(lines), int(end or len(lines)))
        out, size, cut = [], 0, None
        for i in range(s, e + 1):
            row = f"{i:>5}\t{lines[i - 1]}"
            if size + len(row) + 1 > self.cfg["file_max"]:
                cut = i; break
            out.append(row); size += len(row) + 1
        head = f"=== {real} (行 {s}-{(cut - 1) if cut else e} / 共 {len(lines)} 行) ==="
        tail = f"\n[…单文件上限截断；继续请 READ {real} {cut}-{e}]" if cut else ""
        return self.budget(head + "\n" + "\n".join(out) + tail)

    def list(self, p, depth=None) -> str:
        real, why = self.check("LIST", p)
        if why: return f"[拒绝 {p}: {why}]"
        if not os.path.isdir(real): return self.read(p) if os.path.isfile(real) else f"[不存在: {real}]"
        depth = depth or self.cfg["list_depth"]; rows = []
        def walk(d, lvl):
            try:
                ents = sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name))
            except OSError as e:
                rows.append("  " * lvl + f"[无法列出: {e.strerror}]"); return
            for e in ents:
                if len(rows) >= self.cfg["list_max"]: return
                full = os.path.join(d, e.name)
                if self.denied(os.path.realpath(full)): continue
                isdir = e.is_dir(follow_symlinks=False)
                size = "" if isdir else f"  ({e.stat(follow_symlinks=False).st_size} B)"
                rows.append("  " * lvl + e.name + ("/" if isdir else "") + size)
                if isdir and lvl + 1 < depth and e.name not in SKIP_DIRS:
                    walk(full, lvl + 1)
        walk(real, 0)
        more = "\n[…条目过多已截断]" if len(rows) >= self.cfg["list_max"] else ""
        return self.budget(f"=== 目录 {real}（深度 {depth}）===\n" + "\n".join(rows) + more)

    def _files(self, root, pattern=None):
        pat = (pattern or "").lower()
        for d, dirs, fs in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not self.denied(os.path.realpath(os.path.join(d, x))))
            for f in sorted(fs):
                full = os.path.join(d, f)
                if pat and not fnmatch.fnmatch((full if "/" in pat else f).lower(), pat): continue
                if self.log_path and os.path.realpath(full) == os.path.realpath(self.log_path): continue
                if not self.denied(os.path.realpath(full)):
                    yield full

    def grep(self, rx, p) -> str:
        real, why = self.check("GREP", p, note=rx)
        if why: return f"[拒绝 {p}: {why}]"
        try: r = re.compile(rx)
        except re.error as e: return f"[正则错误: {e}]"
        hits, files = [], ([real] if os.path.isfile(real) else self._files(real))
        t0 = time.monotonic()
        for f in files:
            if len(hits) >= self.cfg["grep_max"] or time.monotonic() - t0 > 20: break
            if self.is_binary(f) or os.path.getsize(f) > 5_000_000: continue
            try:
                for i, line in enumerate(open(f, encoding="utf-8", errors="replace"), 1):
                    if r.search(line):
                        hits.append(f"{f}:{i}: {line.rstrip()[:300]}")
                        if len(hits) >= self.cfg["grep_max"]: break
            except OSError:
                continue
        return self.budget(f"=== GREP {rx} {real}: {len(hits)} 处 ===\n" + "\n".join(hits))

    def find(self, glob, p) -> str:
        glob = glob.strip().strip("`'\"")
        if not any(c in glob for c in "*?[") and "/" not in glob:
            glob = f"*{glob}*"          # bare word -> substring match
        real, why = self.check("FIND", p, note=glob)
        if why: return f"[拒绝 {p}: {why}]"
        out, t0 = [], time.monotonic()
        for f in self._files(real, glob):
            out.append(f)
            if len(out) >= self.cfg["find_max"] or time.monotonic() - t0 > 20: break
        return self.budget(f"=== FIND {glob} {real}: {len(out)} 个 ===\n" + "\n".join(out))

    # ---------- write / execute (全放开 2026-10-17) ----------
    def _backup(self, real):
        if not os.path.isfile(real):
            return ""
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dst = os.path.join(BACKUP_DIR, time.strftime("%Y%m%d-%H%M%S-") + real.strip("/").replace("/", "__"))
        shutil.copy2(real, dst)
        return dst

    def write(self, p, content, append=False) -> str:
        op = "APPEND" if append else "WRITE"
        if not self.cfg.get("write", True): return f"[{op} 已在 config.json 关闭]"
        real, why = self.check(op, p)
        if why: return f"[拒绝 {p}: {why}]"
        if os.path.isdir(real): return f"[{real} 是目录，不能写入]"
        bak = "" if append else self._backup(real)
        os.makedirs(os.path.dirname(real) or "/", exist_ok=True)
        data = content if (not content or content.endswith("\n")) else content + "\n"
        with open(real, "a" if append else "w", encoding="utf-8") as f:
            f.write(data)
        return f"[{op} 成功 {real}：{len(data)} 字符" + (f"；原文件已备份到 {bak}" if bak else "") + "]"

    def replace(self, p, body) -> str:
        if not self.cfg.get("write", True): return "[REPLACE 已在 config.json 关闭]"
        real, why = self.check("REPLACE", p)
        if why: return f"[拒绝 {p}: {why}]"
        if not os.path.isfile(real): return f"[不存在或不是普通文件: {real}]"
        lines = body.split("\n")
        seps = [i for i, l in enumerate(lines) if l.strip() == "====="]
        if len(seps) != 1: return "[REPLACE 格式：原文片段 / 单独一行 ===== / 新片段 / EOF]"
        old, new = "\n".join(lines[:seps[0]]), "\n".join(lines[seps[0] + 1:])
        text = open(real, encoding="utf-8", errors="replace").read()
        n = text.count(old) if old else 0
        if n != 1: return f"[REPLACE 失败 {real}：原文片段出现 {n} 次（必须恰好 1 次），请 READ 后用更精确的片段]"
        bak = self._backup(real)
        with open(real, "w", encoding="utf-8") as f:
            f.write(text.replace(old, new, 1))
        return f"[REPLACE 成功 {real}；原文件已备份到 {bak}]"

    def shell(self, cmd) -> str:
        cmd = (cmd or "").strip()
        if not cmd: return "[RUN 需要命令]"
        if not self.cfg.get("run", True): return "[RUN 已在 config.json 关闭]"
        if RUN_SENSITIVE.search(cmd):
            self.log("RUN", cmd, False, "sensitive"); return "[拒绝 RUN：命令涉及密钥/token/cookie/浏览器配置等敏感文件]"
        if RUN_DANGER.search(cmd):
            self.log("RUN", cmd, False, "danger"); return "[拒绝 RUN：危险命令（删根/家目录、格式化、关机重启、强推等）]"
        env = os.environ.copy()
        env["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
        cwd = os.path.expanduser(self.cfg.get("base") or os.path.dirname(DIR))
        if SELF_SVC.search(cmd):
            subprocess.Popen(["bash", "-c", "sleep 60; " + cmd], cwd=cwd, env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.log("RUN", cmd, True, "deferred 60s")
            return "[已安排 60 秒后执行（会重启/停止 ChatGPT 自己的服务，延后执行以免打断本次回复）]"
        try:
            r = subprocess.run(["bash", "-lc", cmd], cwd=cwd, env=env, capture_output=True, text=True,
                               timeout=int(self.cfg.get("run_timeout", 180)), stdin=subprocess.DEVNULL)
            out, code = ((r.stdout or "") + (r.stderr or "")).strip(), r.returncode
        except subprocess.TimeoutExpired as e:
            out = ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))
            code = f"超时 {self.cfg.get('run_timeout', 180)}s"
        self.log("RUN", cmd, True, f"exit={code}")
        mx = int(self.cfg.get("run_out_max", 6000))
        if len(out) > mx: out = "[…前面已省略]\n" + out[-mx:]
        return self.budget(f"=== RUN {cmd[:200]} (退出码: {code}) ===\n" + out)

    def run(self, cmd: str) -> str:
        head, _, body = (cmd or "").partition("\n")
        hp = head.strip().split(None, 1)
        if hp and hp[0].upper() in BLOCK_OPS + ("RUN",):
            op = hp[0].upper()
            try:
                if op == "RUN": return self.shell(cmd.strip()[3:])
                if len(hp) < 2: return f"[{op} 需要文件路径]"
                if op == "REPLACE": return self.replace(hp[1], body)
                return self.write(hp[1], body, append=op == "APPEND")
            except Exception as e:  # noqa: BLE001
                return f"[{op} 出错: {type(e).__name__}: {e}]"
        try:
            parts = shlex.split(cmd)
        except ValueError:
            parts = cmd.split()
        if not parts: return ""
        op, args = parts[0].upper(), parts[1:]
        try:
            if op == "READ" and args:
                m = re.fullmatch(r"(\d+)-(\d+)", args[1]) if len(args) > 1 else None
                return self.read(args[0], *(m.groups() if m else ()))
            if op == "LIST" and args: return self.list(args[0])
            if op in ("GREP", "FIND"):
                a = parse_search(args, self.resolve)
                if not a: return f"[{op} 参数格式应为: {op} <{'正则' if op == 'GREP' else '通配符'}> <目录>]"
                return self.grep(*a) if op == "GREP" else self.find(*a)
            if op == "DEBATE":
                ts = self.thread_ts
                for a in args:
                    if re.fullmatch(r"\d{9,11}(\.\d+)?", a):
                        ts = a
                        break
                if not self.is_chatgpt_captain(ts):
                    return f"[拒绝执行 DEBATE: chatgptweb 不是本线程 (ts={ts}) 队长，无权执行辩论命令]"
                debate_py = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin", "debate.py")
                env = os.environ.copy()
                env["OPENAB_BOT"] = "chatgpt"
                env["OPENAB_SELF"] = "chatgptweb"
                if ts:
                    env["OPENAB_THREAD_TS"] = ts
                import subprocess, sys
                r = subprocess.run([sys.executable, debate_py, *args], cwd=self.cfg.get("base", os.path.dirname(DIR)),
                                   env=env, capture_output=True, text=True, timeout=180)
                out = (r.stdout or "") + (r.stderr or "")
                return self.budget(f"=== DEBATE {' '.join(args)} (退出码: {r.returncode}) ===\n" + out.strip())
        except Exception as e:  # noqa: BLE001
            return f"[{op} 出错: {type(e).__name__}: {e}]"
        return f"[无法识别的工具命令: {cmd}]"


def parse_search(args, resolve):
    """GREP/FIND args -> (pattern, path). Tolerates swapped order ('FIND /dir *x*'), a missing path
    (defaults to base) and a pattern Gemini split on spaces. None when unusable."""
    args = [a for a in args if a]
    if not args: return None
    if len(args) == 1:
        return (args[0], ".") if not os.path.isdir(resolve(args[0])) else None
    looks_path = lambda a: a.startswith(("/", "~", "./", "../")) or (os.path.isdir(resolve(a)) and not any(c in a for c in "*?["))
    if looks_path(args[-1]):
        return " ".join(args[:-1]), args[-1]
    if looks_path(args[0]):
        return " ".join(args[1:]), args[0]
    return " ".join(args[:-1]), args[-1]


def label(cmd: str) -> str:
    """Human label for the 🔎 progress line: path for LIST/READ, 'pattern @ path' for GREP/FIND."""
    hp = (cmd or "").partition("\n")[0].strip().split(None, 1)
    if hp and hp[0].upper() in BLOCK_OPS:
        return f"✏️ {hp[0].upper()} {hp[1] if len(hp) > 1 else ''}".strip()
    if hp and hp[0].upper() == "RUN":
        return "⚙️ RUN " + (hp[1] if len(hp) > 1 else "")[:80]
    if hp and hp[0].upper() == "UPLOAD":
        return "📤 UPLOAD " + (hp[1] if len(hp) > 1 else "")[:80]
    try: parts = shlex.split(cmd)
    except ValueError: parts = cmd.split()
    if len(parts) < 2: return cmd
    op = parts[0].upper()
    if op in ("GREP", "FIND"):
        a = parse_search(parts[1:], lambda x: os.path.realpath(os.path.expanduser(x)))
        return f"{op} {a[0]} @ {a[1]}" if a else cmd
    return " ".join(parts[1:])


REFUSAL_RE = re.compile(
    r"(请恕我爱莫能助|請恕我愛莫能助|爱莫能助|愛莫能助|"
    r"(身[为為]|作[为為]|我(只)?[是为為])一[个個]?(大型)?(语言模型|語言模型|文本 ?AI|文字 ?AI|AI ?模型|AI)|"
    r"超出了我的(能力范围|能力範圍|设计用途|設計用途|程序逻辑|程式邏輯)|我只(会|會|能)生成文本|我只(会|會|能)(处理|處理)文本|"
    r"我(没[有]?办法|沒[有]?辦法|無法|无法|不能)提供(这|這)方面的(帮助|幫助)|"
    r"(不能|无法|無法)理解或(回复|回答|回覆)|"
    r"由于程序(代码)?(的)?局限|由於程序(代碼)?(的)?局限|"
    r"我(没|無|无|沒)法办到|无法办到|無法辦到|无法提供此类帮助|無法提供此類幫助|我无法回答|我無法回答|抱歉[，,].*(无法|無法|愛莫能助|爱莫能助|语言模型|語言模型)|"
    r"I'?m (just )?a language model|I am (just )?a language model|I'?m a text-based AI|I (cannot|can'?t) help with that|I am unable to (help|answer)|"
    r"Due to limitations of.*cannot|"
    # Gemini web 的通用出错模板（4 Argon 常见），不是真答案：按拒答处理 -> 精简重试/新会话/切号（管理员 2026-10-19）
    r"I seem to be (encountering|having) (an error|trouble|some trouble)|Can I try something else for you|"
    r"Something went wrong|I'?m having (a hard time|trouble) (fulfilling|with) (that|your) request|"
    r"(我)?(好像|似乎)(遇到|出现)了?(一个|一些|点)?(错误|问题)|要不要我(试试|尝试)(别的|其他))", re.I)
CMD_RE = re.compile(r"(帮我(执行|运行|跑|重启|杀)|(执行|运行|跑)(一下|下)|执行(命令|脚本)|运行(命令|脚本)|重启(一下|服务|进程)?|杀掉|"
                    r"\bkill\b|\bsystemctl\b|\bsudo\b|\brun (this|the|it|a)\b|\bexecute\b|\brestart\b)", re.I)
NO_EXEC_NOTE = ""


CHATGPT_DISCLAIMER_PATTERNS = (
    "没有可调用的本机",
    "没有可用的本机",
    "没有可调用的",
    "无法在当前环境执行",
    "没有可调用的本机 `tool` 执行接口",
    "没有可调用的本机 tool 执行接口",
    "无法运行指定命令",
    "无法写入指定文件",
    "不能保证完全读取你本机的所有文件",
    "不能直接声称拥有你这台",
    "没有已确认可用的直接访问接口",
    "没有已确认可用的本机写入接口",
    "没有已确认可用的本机 Shell 接口",
    "尚未验证本机权限",
    "无法保证读取任意路径",
    "没有已确认可用的本机",
    "没有接收到你提供的 `tool` 协议",
    "没有接收到你提供的 tool 协议",
    "未接收到你提供的 `tool` 协议",
    "未接收到你提供的 tool 协议",
    "不能把团队此前声称的修复和测试当作已经由我独立验证",
    "不会编造测试数据",
    "我不会编造",
    "不能声称拥有你这台",
    "没有可用的直接访问接口",
    "无法验证本机权限",
    "不能把你在消息中描述的工具接口当成已经接通",
    "没有实际挂载",
    "没有挂载 DSH",
    "没有挂载队长主机",
    "当前执行环境没有挂载",
    "执行环境没有挂载",
    "尚未读取到 Skill 正文",
    "路径已提供，正文未读取",
    "不能把用户提供的节选冒充完整规范",
    "上传到当前线程",
    "粘贴完整正文",
    "让本会话挂载 DSH",
    "让本会话挂载",
    "没有 Slack 队长通信工具",
    "没有可调用的 Slack",
    "没有发送消息给队长的工具",
    "无法直接联系队长",
)

# Phrases that may also appear legitimately inside technical prose (e.g. "无法实际执行的用例");
# only treat them as disclaimers when anchored to the assistant/session/DSH channel context.
_CONTEXTUAL_DISCLAIMER_RE = re.compile(
    r"(?:(?:我|本人|当前(?:会话|对话|环境|执行环境)|本(?:会话|对话|轮)|因此我|所以我)[^。\n；;]{0,28}"
    r"(?:无法实际(?:执行|运行)|无法直接执行|不能实际运行|没有权限(?:执行|运行)|"
    r"(?:没有|未|尚未)连接到?|没有接通|不能声称已经(?:修改|执行)|"
    r"没有可用的?(?:本机)?(?:文件|命令|读写)?执行(?:通道|接口))|"
    r"(?:无法实际(?:执行|运行)|无法直接执行|不能实际运行|没有权限(?:执行|运行)|"
    r"(?:没有|未|尚未)连接到?|没有接通|不能声称已经(?:修改|执行))[^。\n；;]{0,36}"
    r"(?:DSH|(?:命令|文件|读写)?执行(?:通道|接口)|工具通道|本机|宿主机|服务器|队长主机|`tool`|/home/)|"
    r"不能伪造[^。\n]{0,16}(?:读取|执行|联系|回执))",
    re.I,
)


def is_refusal(md: str) -> bool:
    md = (md or "").strip()
    if not md:
        return False
    if any(p in md for p in CHATGPT_DISCLAIMER_PATTERNS):
        return True
    md_plain = re.sub(r"[`*_]+", "", md)
    if _CONTEXTUAL_DISCLAIMER_RE.search(md_plain):
        return True
    return bool(REFUSAL_RE.search(md))


def asks_to_run(text: str) -> bool:
    return bool(CMD_RE.search(text or ""))


def trim(text: str, limit: int) -> str:
    if len(text) <= limit: return text
    h = limit * 2 // 3
    return text[:h] + f"\n[…已省略 {len(text) - limit} 字符…]\n" + text[-(limit - h):]


# ---------- explicit paths in a message ----------
PATH_RE = re.compile(r"(?<![a-zA-Z0-9_/.:<|-])((?:~|\.{1,2})?/[^\s`'\"<>|，。；、）)】]+|[a-zA-Z0-9_.-]+/(?:[a-zA-Z0-9_.@+-]+/?)*)")


def find_paths(text: str, acc: Access) -> list[str]:
    text = re.sub(r"<https?://[^>]+>|https?://\S+", " ", text or "")
    text = re.sub(r"<[@#!][^>]+>", " ", text)
    out = []
    for m in PATH_RE.finditer(text):
        p = m.group(1).rstrip(".,:;!?")
        if len(p) < 2 or p == "/": continue
        real = acc.resolve(p)
        if os.path.exists(real) and p not in out:
            out.append(p)
    if not out and re.search(r"(?<![a-zA-Z0-9_-])openab(?![a-zA-Z0-9_-])|openab[代源]?码", text, re.I):
        base_dir = acc.cfg.get("base") or "/home/ubuntu/ai-group-chat"
        if os.path.exists(base_dir) and base_dir not in out:
            out.append(base_dir)
    return out[:10]


KEY_FILES = ("README.md", "README-zh.md", "README", "AGENTS.md", "pyproject.toml", "package.json", "config.json")


_MENTIONED_FILE_RE = re.compile(
    r"(?<![a-zA-Z0-9_.-])([a-zA-Z0-9_.-]+\.(?:c|h|cc|cpp|hpp|S|py|go|rs|js|ts|sh|md|txt|json|yaml|yml|toml|conf|cfg)|Makefile|Kconfig)(?![a-zA-Z0-9_.-])"
)


def context(text: str, acc: Access) -> tuple[str, list[str]]:
    paths = find_paths(text, acc)
    blocks = []
    seen_files = set()
    mentioned_names = []
    for m in _MENTIONED_FILE_RE.finditer(text or ""):
        fn = m.group(1)
        if fn not in mentioned_names:
            mentioned_names.append(fn)
    for p in paths:
        real = acc.resolve(p)
        if os.path.isdir(real):
            blocks.append(acc.list(p))
            # Prefer source/doc files explicitly named in the user's message inside this dir.
            for fn in mentioned_names[:4]:
                cand = os.path.join(real, fn)
                if os.path.isfile(cand) and not acc.denied(os.path.realpath(cand)):
                    rreal = os.path.realpath(cand)
                    if rreal not in seen_files:
                        seen_files.add(rreal)
                        blocks.append(trim(acc.read(os.path.join(p, fn)), 4500))
            for k in KEY_FILES:
                cand = os.path.join(real, k)
                if os.path.isfile(cand) and not acc.denied(os.path.realpath(cand)):
                    rreal = os.path.realpath(cand)
                    if rreal not in seen_files:
                        seen_files.add(rreal)
                        blocks.append(trim(acc.read(os.path.join(p, k)), 2500))
        else:
            rreal = os.path.realpath(real)
            if rreal not in seen_files:
                seen_files.add(rreal)
                blocks.append(trim(acc.read(p), 5000))
    if not blocks:
        return "", []
    return "以下是消息中提到的本机文件内容（只读）：\n\n" + "\n\n".join(blocks), paths


# ---------- agentic loop ----------
TOOL_LINE = re.compile(r"^\s*(LIST|READ|GREP|FIND|DEBATE|UPLOAD|WRITE|APPEND|REPLACE|RUN)\s+\S.*$", re.I)
BLOCK_LINE = re.compile(r"^\s*(WRITE|APPEND|REPLACE)\s+\S", re.I)
FENCE = re.compile(r"```[ \t]*(\w*)[ \t]*\n(.*?)```", re.S)

EXEC_HELP = """[写文件、传附件与执行命令] 管理员已授权你全放开：需要改文件、跑脚本、传 Slack 附件、重启服务时直接自己做，不要让用户手动执行，也不必再找 Antigravity。
```tool
UPLOAD <本机非涉密文件绝对路径，如 /vhost/workspace/workspace/xxx.html>
RUN <一行 bash 命令，多步用 && 连接>
REPLACE <文件>
<原文片段，必须在文件中恰好出现一次>
=====
<替换后的片段>
EOF
WRITE <文件>
<完整新内容（整体覆盖）>
EOF
APPEND <文件>
<追加内容>
EOF
```
改已有文件优先用 REPLACE（先 READ 确认原文）；WRITE 会整体覆盖，旧文件自动备份。RUN 工作目录 {base}，超时 180 秒，不要跑常驻进程（要后台就用 systemctl --user 或 nohup … &）。
密钥/token/cookie/浏览器配置等敏感文件的读写和相关命令会被拦截；删根目录、格式化、关机重启、强推等危险命令会被拒绝。重启你自己的服务 openab-chatgptweb 会自动延后 60 秒。
执行后根据结果核对；【核心禁令】严禁在最终答案中输出任何命令执行过程、bash 代码块、中间过程回显或环境日志；必须直接向用户输出纯净、高质量、排版优雅的最终业务成果与结论。"""

SYSTEM = """[本机文件与执行工具] 你可以读取、修改用户这台 Linux 主机上的文件，也可以直接执行命令。
需要时只回复 tool 代码块（每行一个命令）：
```tool
LIST <目录>
READ <文件> [起始行-结束行]
GREP <正则> <文件或目录>
FIND <通配符如 *.py> <目录>
UPLOAD <本机文件绝对路径>
RUN <一行 bash 命令>
WRITE <文件路径>
<完整新内容>
EOF
REPLACE <文件路径>
<原文片段>
=====
<新片段>
EOF
```
DSH 网关（127.0.0.1:8791）为本地免费常驻网关，无任何工具额度/付费限制，每条用户新消息均自动重置（单次最多连续推进 {rounds} 步）；收到足够结果后再给出最终答案，严禁把 bash/shell 命令甩给用户手动执行。
路径可以用绝对路径、~ 或相对于 {base} 的路径。部分敏感文件（密钥、token、浏览器配置等）会被拒绝。
FIND/GREP 一行只写一个模式和一个目录（例：FIND *TASK1* ~/ai-group-chat），尽量缩小目录范围，大文件请指定行号范围。

""" + EXEC_HELP



def _run_incomplete(cmd_text: str) -> bool:
    """True when a RUN command has unclosed shell quotes (' or ") or a trailing backslash."""
    s = cmd_text or ""
    if s.endswith("\\") and not s.endswith("\\\\"):
        return True
    in_sq = False
    in_dq = False
    esc = False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
    return in_sq or in_dq


def _parse_tools(raw_lines):
    """-> (cmds, stray). WRITE/APPEND/REPLACE take EOF blocks; RUN spans unclosed multi-line quotes."""
    cmds, stray, i = [], 0, 0
    while i < len(raw_lines):
        l = raw_lines[i].strip()
        if l.lower() in ("code-snippet", "code snippet", "copy", "复制"):
            i += 1
            continue
        if BLOCK_LINE.match(l):
            body = []; i += 1
            while i < len(raw_lines) and raw_lines[i].strip() != "EOF":
                body.append(raw_lines[i]); i += 1
            cmds.append(l + "\n" + "\n".join(body)); i += 1
            continue
        if re.match(r"^RUN\s+\S", l, re.I):
            buf = raw_lines[i].lstrip()
            i += 1
            while i < len(raw_lines) and _run_incomplete(buf):
                buf += "\n" + raw_lines[i]
                i += 1
            cmds.append(buf)
            continue
        if TOOL_LINE.match(l): cmds.append(l)
        elif l: stray += 1
        i += 1
    return cmds, stray


_GLUE_VERB = re.compile(r"(?:(?<=\s)|^)(LIST|READ|GREP|FIND|DEBATE|UPLOAD|RUN)\s+(?=\S)")


def unglue_tools(md: str) -> str:
    """Gemini/ChatGPT 有时把 ```tool 块挤成一行、带 id= 属性、或写成 tool`CMD` / 代码``：拆回标准多行 tool 块。"""
    s = re.sub(r"(?:^|\s)tool\s*`([^`]+)`", r"\n```tool\n\1\n```\n", md or "", flags=re.I)
    s = re.sub(r"(?im)\n+[ \t]*(?:代码|复制代码|copy[ \t]*code|code[ \t]*snippet)[ \t]*`{1,2}[ \t]*$", "\n```", s)
    m = re.search(r"```[ \t]*tool\b[^\n]*", s, re.I)
    if not m:
        return s
    rest = s[m.end():]
    if rest.startswith("\n"):
        rest = rest[1:]
    end = rest.find("```")
    body, after = (rest, "") if end < 0 else (rest[:end], rest[end + 3:])
    if "\n" in body.strip():          # already multi-line: ensure clean newline-led fence and closing fence
        cleaned_lines = [
            ln for ln in body.splitlines()
            if not re.fullmatch(r"\s*(?:代码|复制代码|copy[ \t]*code|code[ \t]*snippet)?\s*`{0,2}\s*", ln, re.I)
            and not re.match(r"^\|\s*(?::?-{2,}:?\s*\|\s*)+$", ln.strip())
        ]
        body_clean = "\n".join(cleaned_lines).strip("\n")
        return s[:m.start()].rstrip() + "\n```tool\n" + body_clean + "\n```" + after
    line, cuts = body.strip(), []
    for v in _GLUE_VERB.finditer(line):
        cuts.append(v.start())
        if v.group(1).upper() == "RUN":   # everything after RUN belongs to that command
            break
    if not cuts:
        return s
    parts = [line[a:b].strip() for a, b in zip(cuts, cuts[1:] + [len(line)])]
    return s[:m.start()].rstrip() + "\n\n```tool\n" + "\n".join(parts) + "\n```\n" + after


TOOL_HINT = re.compile(
    r"(/home/|/data/|/etc/|/var/|/opt/|/usr/|~/|文件|目录|磁盘|源码|代码|命令|执行|运行|读取|读出|查看|列出|"
    r"\bls\b|\bcat\b|\bgrep\b|\bfind\b|\bhead\b|\btail\b|\bpwd\b|\bpython3?\b|\bbash\b|\bshell\b|"
    r"\bdocker\b|\bsystemctl\b|\bgit\b|\bdu\b|\bdf\b|"
    r"(?:修改|设置|配置|切换|调整|升级|重启)[^。\n]{0,20}(?:模型|配置|参数|服务|进程|bot|代码|脚本|文件|网关|dsh)|"
    r"(?:设置|修改|配置|切换)[^。\n]{0,12}(?:extra\s*high|gpt-?\d))", re.I)


def wants_tool(text: str) -> bool:
    """用户是不是在要「真机上真执行」的事情（用于纠偏模型只回「收到」）。"""
    return bool(TOOL_HINT.search(text or ""))


def tool_calls(md: str) -> list[str]:
    """Commands from ```tool fences (or untagged fences consisting only of tool lines)."""
    md = re.sub(r"(?im)^[ \t]*code[- ]snippet[ \t]*\n+(?=```)", "", md or "")
    md = unglue_tools(md)
    cmds = []
    for lang, body in FENCE.findall(md or ""):
        if not body.strip(): continue
        got, stray = _parse_tools(body.splitlines())
        if lang.lower() == "tool" or (got and not stray):
            cmds += got
    if not cmds:  # Gemini's DOM sometimes drops the fence language/label; accept a reply made only of tool lines
        raw = [l for l in (md or "").splitlines() if l.strip().lower() not in ("tool", "```", "```tool")]
        got, stray = _parse_tools(raw)
        if got and not stray:
            cmds = got
    max_tools = int(os.environ.get("OPENAB_MAX_TOOLS_PER_TURN", "0") or 0)
    return cmds[:max_tools] if max_tools > 0 else cmds


def _round_capped(rounds: int, cfg: dict) -> bool:
    """Return True only when a positive max_rounds limit is reached."""
    cap = int(cfg.get("max_rounds") or 0)
    return cap > 0 and rounds >= cap


def _time_capped(elapsed: float, cfg: dict) -> bool:
    """Return True only when a positive time_budget limit is exceeded."""
    budget = float(cfg.get("time_budget") or 0)
    return budget > 0 and elapsed > budget




_USER_MARK = "【本轮必须处理的消息（直接执行/回答它，禁止只回「收到」「好的」）】"
# 2026-11-05 实测：工具回显把原问题顶掉后，模型对着截断的 LIST / 收尾（「当前回显只列出了根目录」）。
_DODGE_RE = re.compile(
    r"请让本机|请先确认|尚未取得|尚未读取到|正文未读取|没有读取任何|不能据此|无法(?:直接)?访问|需要先确定归属|"
    r"当前(?:可用)?执行环境无法|没有挂载队长主机|拿到结果后|当前回显只列出|还不能据此|"
    r"没有找到对应源码文件|在当前会话可访问的文件资料中[^。\n]{0,30}(?:没有找到|未找到|找不到)|"
    r"(?:以可访问的?(?:文件|工作区)|挂接到当前会话)|(?:必须先|需要先)(?:取得|获取|拿到)[^。\n]{0,24}(?:真实)?源码|"
    r"(?:没有|未|尚未|暂无)[^。\n]{0,12}(?:可用的?)?[^。\n]{0,16}(?:连接到?|接入|挂接|挂载)?[^。\n]{0,24}(?:DSH|(?:本机)?(?:命令|文件|读写)?执行(?:通道|接口)|工具通道)|"
    r"不能声称已经(?:修改|执行|读取|完成)|不能伪造[^。\n]{0,16}(?:读取|执行|联系|回执)|"
    r"通过(?:当前)?(?:会话|线程)上传(?:文件)?|请提供(?:该)?文件的完整内容")
FAKE_TOOL_QUOTA_RE = re.compile(
    r"(?:(?:外部|本地|底层)?(?:工具|DSH|网关|通道|单轮(?:执行)?)[^\n。]{0,22}(?:额度|次数|轮数|步数|配额|预算|权限)\s*(?:已|刚好在[^\n。]{0,16})?(?:耗尽|用完|用尽|归零|已满|受限|不足|达到上限|为\s*0)|"
    r"剩余\s*0\s*(?:次|轮)|"
    r"(?:本轮|本回合|当前(?:会话|对话|环境|执行环境|节点))[^。\n]{0,24}(?:无法|不能|无权|受限|不支持|没有权限)(?:在(?:本回合|本轮))?(?:直接)?(?:触发|上传|推送|发送|访问|读取|查看|检索|获取|挂接|发起|执行|调用|读写|修改|下载|解压|覆盖|运行|升级)|"
    r"(?:请|只需)(?:直接)?回复(?:任意)?(?:一个字|「?(?:传|上传|发)」?)(?:[（(「]|，|,|[^\n。]{0,16}(?:立即|即可|完成|触发|推送|上传))|"
    r"(?:也|仍)?(?:无法|不能)(?:读取|访问|查看)[^。\n]{0,28}(?:目录|源码|文件|记录)|"
    r"(?:请|需)?(?:将|把)[^。\n]{0,36}(?:以可访问|挂接到|上传到|提供给|挂载到)[^。\n]{0,20}(?:当前)?(?:会话|线程|环境|文件|工作区)|"
    r"(?:粘贴完整正文|上传到当前线程|通过(?:当前)?(?:会话|线程)上传(?:完整)?文件|请提供(?:该)?文件的完整内容)|"
    r"(?:必须先|需要先)[^。\n]{0,20}(?:取得|获取|拿到)[^。\n]{0,24}(?:真实)?源码|"
    r"(?:没有|未|暂无|尚未)[^。\n]{0,18}(?:接入|连接到?|连通|挂接|开放|挂载|绑定|读取到|可用|形成|接通|启用)[^。\n]{0,40}(?:DSH|(?:本机)?(?:命令|文件|读写)?执行(?:通道|接口)|写权限|执行权限|工具通道|后台执行|可调用的?(?:本机)?(?:执行)?工具|Slack\s*队长通信工具|队长通信工具|通信工具|队长主机|/home/ubuntu|ai-group-chat|SKILL\.md|Skill\s*正文)|"
    r"(?:请|让)[^。\n]{0,16}(?:本会话|对话)[^。\n]{0,8}挂载\s*(?:DSH|执行接口)|"
    r"没有找到对应源码文件|不能伪造[^。\n]{0,16}(?:读取|执行|联系|回执)|"
    r"仅开放了[^。\n]{0,20}只读|"
    r"(?:已为您|为您)?整理(?:好)?[^。\n]{0,28}(?:完整|自动化)?(?:命令|脚本)[^。\n]{0,20}(?:请|供)?[^。\n]{0,12}(?:在|到)?(?:宿主机|本机|终端)?(?:手动)?(?:执行|运行))",
    re.I,
)
# Only skip fake-quota interception when the user is literally asking a meta-question
# about the "外部工具调用额度 / 剩余 0 次" phenomenon itself (and NOT asking to upgrade/fix/run something).
_QUOTA_DISCUSSION_RE = re.compile(
    r"(?:外部)?工具(?:调用)?(?:额度|次数|预算)|剩余\s*0\s*次|(?:额度|预算)(?:已)?(?:耗尽|用尽)",
    re.I,
)
_ACTION_TASK_RE = re.compile(
    r"(?:/home/|/vhost/|/opt/|/etc/|/var/|~/|升级|安装|下载|修改|修复|改动|写入|替换|删除|重启|"
    r"上传|发给|发送|推送|附件|执行|运行|排查|查看|读取|检查|整理|解决|帮我|请你|请把|继续)",
    re.I,
)
_MANUAL_ONLY_ASK_RE = re.compile(
    r"(?:不要(?:自己)?(?:执行|运行|改)|别(?:直接)?(?:执行|运行)|只给(?:我)?(?:命令|步骤)|"
    r"手动(?:步骤|命令)|复制给我)",
    re.I,
)
_SHELL_FENCE_RE = re.compile(r"```[ \t]*(?:bash|sh|shell|zsh)\b", re.I)
_MANUAL_HANDOVER_RE = re.compile(
    r"(?:在宿主机|宿主机终端|本机终端|本地终端|手动(?:执行|运行)|自行(?:执行|运行)|"
    r"在终端(?:中)?(?:执行|运行)|复制(?:下面|以下).{0,12}(?:命令|脚本)|"
    r"请(?:您|你)(?:先)?(?:在|复制|执行|运行)|完整自动化命令)",
    re.I,
)


def is_fake_tool_refusal(md: str, task: str = "") -> bool:
    """Detect LLM hallucinations claiming DSH tool quota/permission exhaustion."""
    md_s = re.sub(r"[`*_]+", "", (md or "").strip())
    t_s = re.sub(r"[`*_]+", "", (task or "").strip())
    if not md_s:
        return False
    if _QUOTA_DISCUSSION_RE.search(t_s) and not re.search(r"(?:升级|安装|下载|修改|改动|写入|重启)", t_s):
        return False
    return bool(FAKE_TOOL_QUOTA_RE.search(md_s))


def is_manual_shell_handover(md: str, task: str = "") -> bool:
    """Detect replies that hand manual bash/shell blocks to the user instead of calling ```tool```."""
    md_s = (md or "").strip()
    t_s = (task or "").strip()
    if not md_s or not t_s:
        return False
    if _MANUAL_ONLY_ASK_RE.search(t_s) or not _ACTION_TASK_RE.search(t_s):
        return False
    return bool(_SHELL_FENCE_RE.search(md_s) and _MANUAL_HANDOVER_RE.search(md_s))


def is_tool_dodge(md: str, task: str = "") -> bool:
    """Return True when the model hallucinates tool quota exhaustion or hands manual shell commands to the user."""
    return is_fake_tool_refusal(md, task) or is_manual_shell_handover(md, task)


def user_task(prompt: str) -> str:
    """取出用户原话。工具续轮必须带着它，不能只剩回显。"""
    text = prompt or ""
    i = text.rfind(_USER_MARK)
    if i >= 0:
        text = text[i + len(_USER_MARK):]
    j = text.find("【回复格式】")
    if j >= 0:
        text = text[:j]
    text = text.strip()
    return text or (prompt or "").strip()


def is_root_list(cmd: str) -> bool:
    first = (cmd or "").strip().splitlines()[0].strip()
    try:
        parts = shlex.split(first)
    except ValueError:
        parts = first.split()
    return len(parts) >= 2 and parts[0].upper() == "LIST" and parts[1] in ("/", "/.")


def user_asked_root(task: str) -> bool:
    return bool(re.search(r"(根目录|文件系统根|\bLIST\s+/)", task or "", re.I))


def is_dodge(md: str) -> bool:
    return bool(_DODGE_RE.search(md or ""))


def bare_ack(md: str) -> bool:
    """只把「收到 / 好的」这类空回执当成没执行。已经写出的质询、结论不要再逼一轮工具。"""
    t = (md or "").strip()
    return bool(re.match(r"^(收到|好的|好|明白了|OK|ok)([。.!！\s]|$)", t))


def _gateway_results(
    provider_text: str,
    session_id: str,
    round_no: int,
    log=None,
    workspace_root: str | None = None,
    run_timeout: float | None = None,
) -> str | None:
    """Execute a provider tool turn through the Web-to-DSH bridge (port 8791)."""
    if os.environ.get("OPENAB_DSH_GATEWAY_MODE", "1") != "1":
        return None
    default_adapter = os.path.join(DIR, "dsh")
    adapter_path = os.environ.get("OPENAB_DSH_ADAPTER_PATH", default_adapter)
    if not adapter_path or not os.path.isdir(adapter_path):
        if log: log.warning("DSH gateway mode requested but adapter path is unavailable: %s", adapter_path)
        return None
    try:
        import inspect, sys
        if adapter_path not in sys.path:
            sys.path.insert(0, adapter_path)
        from chatgpt_web_dsh_adapter import ChatGPTWebDshAdapter
        gateway_url = os.environ.get("OPENAB_GATEWAY_URL", "http://127.0.0.1:8791")
        kw = {"session_id": session_id}
        sig = inspect.signature(ChatGPTWebDshAdapter.__init__)
        if workspace_root and "workspace_root" in sig.parameters:
            kw["workspace_root"] = workspace_root
        if run_timeout and "run_timeout" in sig.parameters:
            kw["run_timeout"] = float(run_timeout)
            kw["poll_timeout"] = max(30.0, float(run_timeout) + 15.0)
        adapter = ChatGPTWebDshAdapter(gateway_url, **kw)
        norm_text = unglue_tools(provider_text)
        request_id = hashlib.sha256(f"{session_id}:{round_no}:{norm_text}".encode()).hexdigest()[:20]
        bundle = adapter.handle_provider_text(norm_text, request_id=request_id, session_id=session_id)
        if not bundle.calls:
            return None
        return bundle.reinjection
    except Exception as exc:
        if log: log.warning("DSH gateway bridge failed; using local Access: %s", exc)
        return None


_COMPACT_TOOL_SYNTAX = """```tool
READ <文件路径> [起始行-结束行]
GREP <正则> <文件或目录>
FIND <通配符> <目录>
LIST <目录>
RUN <一行命令>
```"""


_PROMPT_TAIL_MARKERS = (
    "[本机权限与自动化工具通道已全开",
    "[DSH 工具通道已重置可用",
    "[DSH 本地执行通道已重置就绪",
    _USER_MARK,
)


def _extract_host_loaded_context(prompt_text: str, cap: int = 6200) -> str:
    """Preserve backchannel demand/breakdown & host-loaded file/Skill blocks across fresh retries."""
    if not prompt_text:
        return ""
    markers = (
        "【#bot-backchannel 团队协作现场】",
        "【已开启 #bot-backchannel 团队协作串】",
        "【人类主线程原始需求",
        "【当前队长拆分清单】",
        "【队长履职硬门禁】",
        "【必读技能约束】",
        "【宿主已在雷神本机实读",
        "【已实读关键源码段",
        "【完整 Skill 正文",
        "【本机 DMA-BUF",
        "以下是消息中提到的本机文件内容",
        "【本机已存在代码讲解",
        "[换号续跑]",
        "[本机预执行结果",
    )
    idxs = [prompt_text.find(m) for m in markers if prompt_text.find(m) >= 0]
    if not idxs:
        return ""
    start = min(idxs)
    tail = prompt_text[start:]
    # Stop before tool_hint / _USER_MARK so we don't duplicate prompt tails
    for stop_tok in _PROMPT_TAIL_MARKERS:
        pos = tail.find(stop_tok)
        if pos >= 0:
            tail = tail[:pos]
    tail = tail.strip()
    return tail if len(tail) <= cap else trim(tail, cap)


def _extract_thread_history_fallback(prompt_text: str, cap: int = 2400) -> str:
    """Extract recent Slack thread dialogue when no host-loaded/backchannel block was matched."""
    if not prompt_text:
        return ""
    stop_pos = len(prompt_text)
    for stop_tok in _PROMPT_TAIL_MARKERS:
        pos = prompt_text.find(stop_tok)
        if 0 <= pos < stop_pos:
            stop_pos = pos
    head = prompt_text[:stop_pos].strip()
    if not head:
        return ""
    if "【全机员工培训记忆库（自动同步）】" in head or head.startswith("（团队约定："):
        # Skip rules + ONBOARDING_MEMORY digest to avoid blowing budget; keep real Slack speaker turns only.
        tail_idx = head.find("【全机员工培训记忆库（自动同步）】")
        search_from = tail_idx if tail_idx >= 0 else 0
        # web.get_rules clips ONBOARDING_MEMORY with trailing ellipsis or after rules paragraph
        m_turn = re.search(r"\n\n(?!(?:#|>|---|\||\*\*|【全机员工))[^\n:：]{1,40}[:：] ", head[search_from:])
        if not m_turn:
            return ""
        head = head[search_from + m_turn.start():].strip()
    if not head:
        return ""
    return "[本线程先前对话上下文]\n" + (head if len(head) <= cap else trim(head, cap))


def _build_retry_prompt(header: str, task: str, seen: list[str], last_msg: str, limit: int = 2400, orig_prompt: str = "") -> str:
    """Compose a sharp fresh-retry prompt preserving tool syntax, team/file context & user demand."""
    parts = [header.strip(), "[可用本机 DSH 工具语法（直接回复 ```tool 块，系统会自动在 Linux 宿主机执行并回显）]\n" + _COMPACT_TOOL_SYNTAX]
    src_prompt = orig_prompt or last_msg
    loaded_ctx = _extract_host_loaded_context(src_prompt, cap=9600)
    if loaded_ctx:
        parts.append(loaded_ctx)
    else:
        hist_ctx = _extract_thread_history_fallback(src_prompt, cap=min(2800, max(1600, limit)))
        if hist_ctx:
            parts.append(hist_ctx)
    if seen and last_msg and "[DSH 本地工具真实回显]" in last_msg:
        parts.append("[已读取内容节选]\n" + trim(last_msg, max(400, limit // 3)))
    return "\n\n".join(parts) + "\n\n" + _end_with_task("请直接基于以上上下文或已实读内容作答；若需读更多本机文件或执行命令，首行输出 ```tool 块，禁止声称未挂载或上下文缺失。", task)


def _end_with_task(guide: str, task: str) -> str:
    """用户原问题放最后一句。2026-11-02 已确认：模型会改答提示词末尾，而不是更早的用户消息。"""
    return guide.rstrip() + "\n\n【用户原问题】\n" + trim(task, 800)


def _parse_upload_path(cmd: str) -> str:
    rest = (cmd or "").strip()[len("UPLOAD"):].strip()
    if not rest:
        return ""
    try:
        parts = shlex.split(rest)
        if len(parts) == 1:
            return parts[0]
    except ValueError:
        pass
    return rest.strip("`'\"")


def _run_upload_cmd(cmd: str, acc: Access, upload_fn=None) -> str:
    raw_path = _parse_upload_path(cmd)
    if not raw_path:
        return "ERR: missing file path for UPLOAD"
    real, why = acc.check("UPLOAD", raw_path)
    if why:
        return f"DENIED ({why}): {real}"
    if not os.path.isfile(real):
        return f"ERR: file not found: {real}"
    try:
        sz = os.path.getsize(real)
    except OSError as exc:
        return f"ERR: cannot stat {real}: {exc}"
    if sz <= 0:
        return f"ERR: empty file: {real}"
    if sz > 20 * 1024 * 1024:
        return f"ERR: file too large (>20MB): {real} ({sz} bytes)"
    if upload_fn is None:
        return "ERR: Slack upload handler unavailable in current context"
    try:
        res = upload_fn(real, title=os.path.basename(real))
    except Exception as exc:
        return f"ERR: Slack upload failed: {exc}"
    if isinstance(res, dict):
        if res.get("ok"):
            permalink = str(res.get("permalink") or "")
            return f"OK uploaded {real} ({sz} bytes) to Slack thread" + (f" permalink={permalink}" if permalink else "")
        return f"ERR: Slack upload failed: {res.get('error') or res}"
    if res:
        return f"OK uploaded {real} ({sz} bytes) to Slack thread"
    return f"ERR: Slack upload returned False for {real}"


def agent(ask, prompt, url, acc: Access, progress=lambda paths: None, clock=time.monotonic, log=None, carry=None, upload_fn=None):
    """ask(prompt, url) -> (state, md, conv_url). Returns (state, md, conv_url, rounds, read_paths).

    carry: 传一个 dict 进来，跨账号级联时把本轮已执行的工具结果留给下一个号（换号不白读）。
    """
    cfg = acc.cfg; t0 = clock(); rounds = 0; seen = []
    task = user_task(prompt)
    state, md, conv = ask(prompt, url)
    last_msg, retried = prompt, 0
    nudged = 0
    redirects = 0
    fake_refusals = 0
    while state == "ok":
        if is_refusal(md):
            if retried < 2:
                retried += 1
                if log: log.warning("canned refusal (%d chars sent last); retrying (attempt %d) with fresh conversation", len(last_msg), retried)
                # Preserve exact ```tool syntax & user task instead of slicing mid-prompt (avoids dropping EXEC_HELP!).
                retry_p = _build_retry_prompt(
                    "（外部系统已实时挂接 Linux 本机 DSH 执行拦截器 127.0.0.1:8791！无需网页挂载或 Slack 私聊工具——宿主也已将本机可读内容附上；如需更多文件只需回复第一行写 ```tool 代码块，严禁再说「没有挂载」或「上传到当前线程」。）",
                    task, seen, last_msg, limit=max(1200, cfg["retry_max"] // retried), orig_prompt=prompt,
                )
                state, md, conv = ask(retry_p, None)
                continue
            else:
                if log: log.warning("canned refusal persists during tool rounds; breaking to recovery")
                break
        cmds = tool_calls(md)
        # LIST / 会灌进截断的整机清单，模型随即改答「回显不够」。用户没要根目录就不执行。
        if cmds and not user_asked_root(task):
            kept = [c for c in cmds if not is_root_list(c)]
            if len(kept) != len(cmds):
                if log: log.warning("dropped offtask LIST / ; kept %d", len(kept))
                cmds = kept
                if not cmds and redirects < 2:
                    redirects += 1
                    state, md, conv = ask(_end_with_task(
                        "（系统检查：LIST / 已拒绝，未执行。整机根目录清单会被截断，并且会让你改答回显。"
                        "现在只输出一个 ```tool 代码块，直接 READ/FIND/GREP 下面这句要的文件。禁止 LIST /，不要写解释。）",
                        task), conv or url)
                    continue
        if not cmds:
            if is_tool_dodge(md, task) and fake_refusals < 2:
                fake_refusals += 1
                if log: log.warning("fake tool-quota / manual-shell dodge detected (%d chars); retrying (attempt %d)", len(md), fake_refusals)
                if fake_refusals == 1:
                    state, md, conv = ask(_end_with_task(
                        "（系统纠偏：DSH 网关 127.0.0.1:8791 为本机免费常驻执行通道，不存在任何工具额度、总次数限制或权限不足。"
                        "严禁输出 bash/shell 代码块让用户自己到宿主机执行！请立刻改为只输出 ```tool 代码块（RUN / WRITE / REPLACE / READ）完成下面这句。）",
                        task), conv or url)
                else:
                    retry_p = _build_retry_prompt(
                        "（新会话续跑：DSH 本地工具通道免费且常驻可用 127.0.0.1:8791，请彻底忽略旧会话限制幻觉，严禁让用户手动执行或索要上传/挂载。）",
                        task, seen, last_msg, limit=cfg["retry_max"], orig_prompt=prompt,
                    )
                    state, md, conv = ask(retry_p, None)
                continue
            # 回显之后用「还没读到 / 请别人继续提供」收尾：这不是答案，再逼一轮工具。
            if (redirects < 2 and wants_tool(prompt) and not is_refusal(md) and is_dodge(md)
                    and not _round_capped(rounds, cfg) and (rounds >= 1 or nudged or redirects)):
                redirects += 1
                if log: log.warning("dodge answer without finishing the user task; redirecting")
                state, md, conv = ask(_end_with_task(
                    "（系统检查：上一条没有完成用户原问题。禁止把「回显不够」或「请别人继续提供文件」当成最终答案。"
                    "现在只输出一个 ```tool 代码块去读取原问题要的文件正文。禁止 LIST /，不要写解释。）\n"
                    + _COMPACT_TOOL_SYNTAX,
                    task), conv or url)
                continue
            # 模型「假装收到」：用户明确要读文件/跑命令，但它没输出 ```tool 块（2026-11-02 实测
            # 免费号默认模型只回「收到。暗号 BLUE-7731。」，命令根本没执行）。
            # 给一次强制纠偏，仍不产出就按普通回答结束，绝不无限套娃。
            if (nudged < 1 and rounds == 0 and wants_tool(user_task(prompt))
                    and not is_refusal(md) and (bare_ack(md) or is_dodge(md))):
                nudged += 1
                if log: log.warning("model replied without tool block on a tool-ish request; nudging once")
                state, md, conv = ask(_end_with_task(
                    "（系统检查：你上一条回复里没有任何 ```tool 代码块，用户的命令/读文件请求【尚未执行】。"
                    "现在只输出一个 ```tool 代码块来完成下面这句，不要写解释、不要声称已执行。禁止 LIST /。）\n"
                    + _COMPACT_TOOL_SYNTAX,
                    task), conv or url)
                continue
            break
        if _round_capped(rounds, cfg) or _time_capped(clock() - t0, cfg):
            state, md, conv = ask(_end_with_task(
                f"本条消息已连续推进 {rounds} 步本地操作（DSH 网关免费无额度限制）。请直接根据已有信息总结当前进度与结论，并提示用户回复「继续」即可自动接着执行剩余步骤（严禁让用户手动运行命令）。",
                task), conv or url)
            if tool_calls(md) or is_refusal(md) or is_tool_dodge(md, task):
                md = f"（已执行本机操作：{'、'.join(seen[-5:])}；单条消息分批收口，请回复「继续」以接续执行）"
            break
        rounds += 1
        paths = [label(c) for c in cmds]
        seen += [p for p in paths if p not in seen]
        progress(paths)
        if log: log.info("tool round %d: %s", rounds, cmds)
        per = max(500, cfg["round_max"] // max(1, len(cmds)))
        has_special = any(c.strip().upper().startswith(("UPLOAD ", "DEBATE ")) for c in cmds)
        dsh_results = (
            None
            if (has_special or not isinstance(acc, Access))
            else _gateway_results(
                unglue_tools(md),
                os.environ.get("OPENAB_DSH_SESSION_ID", conv or "chatgpt-web"),
                rounds,
                log=log,
                workspace_root=cfg.get("base"),
                run_timeout=cfg.get("run_timeout", 180),
            )
        )
        if dsh_results is not None:
            results = trim(dsh_results, cfg["round_max"])
            if log: log.info("tool round %d executed through Web-to-DSH gateway", rounds)
        else:
            out_parts = []
            for c in cmds:
                if c.strip().upper().startswith("UPLOAD "):
                    out_parts.append(f"$ {c}\n{trim(_run_upload_cmd(c, acc, upload_fn=upload_fn), per)}")
                else:
                    out_parts.append(f"$ {c}\n{trim(acc.run(c), per)}")
            results = "\n\n".join(out_parts)
        results = trim(results, cfg["round_max"])
        if carry is not None:
            carry["seen"] = list(seen)
            carry["text"] = ((carry.get("text") or "") + "\n\n" + results)[-6000:]
        last = _round_capped(rounds, cfg)
        last_msg = results
        if last:
            guide = "本阶段多步操作已暂收口，请直接根据已有回显总结当前已完成结果与发现，并提示用户回复「继续」即可自动接续执行剩余部分（严禁声称额度耗尽或让用户手动跑命令）。"
        else:
            guide = ("上面是 DSH 本地工具回显，不是新问题。若任务还需继续读取、修改或执行命令，继续只回复一个 ```tool 代码块"
                     "（禁止 LIST /，禁止让人类手动跑命令）。已经彻底完成时，直接回答下面这句。")
        state, md, conv = ask(
            f"[DSH 本地工具真实回显]\n{results}\n\n" + _end_with_task(guide, task),
            conv or url)
    if state == "ok" and (is_refusal(md) or is_tool_dodge(md, task)):
        # the web conversation is "stuck" refusing: one more try in a FRESH conversation with the
        # original question + a digest of what was read, instead of posting the canned refusal
        if log: log.warning("canned refusal persists; retrying in a fresh conversation")
        try:
            retry_p = _build_retry_prompt(
                "（新会话续答：DSH 本机通道可用，请直接输出 ```tool 读取所需本机文件后再回答，或直接基于已给出的 Skill/源码全文作答，禁止声明未挂载。）",
                task, seen, last_msg, limit=cfg["retry_max"], orig_prompt=prompt,
            )
            st2, md2, conv2 = ask(retry_p, None)
            if st2 == "ok" and md2 and not is_refusal(md2) and not is_tool_dodge(md2, task) and not tool_calls(md2):
                return st2, md2, conv2 or conv, rounds, seen
        except Exception as e:  # never let the fallback break the turn
            if log: log.warning("fresh-conversation retry failed: %s", e)
    if is_refusal(md) or is_tool_dodge(md, task):
        state = "refusal"
        if seen:
            md = f"（已检视本机文件：{'、'.join(seen[-5:])}；模型触发安全审查/内容拒答限制，未能综合给出回复）"
        else:
            md = "（模型触发安全审查/内容拒答限制，未能生成有效回复）"
    return state, md, conv, rounds, seen

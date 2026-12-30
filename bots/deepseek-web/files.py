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

import fnmatch, json, os, re, shlex, shutil, stat, subprocess, time

DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
DEFAULT_DENY = [
    "**/.env*", "*token*", "*.token", "*secret*", "*.pem", "*.key", "id_rsa*",
    "~/.ssh/**", "~/.gnupg/**", "**/.ssh/**", "**/.gnupg/**", "**/webhook.json", "**/webhook.json.*", "**/accounts.json",
    DIR + "/profiles/**", "~/.config/google-chrome/**", "~/.config/chromium/**", "~/snap/chromium/**",
    "~/.mozilla/**", "~/.cache/ms-playwright/**", "~/.config/*/Cookies", "**/.config/*/Cookies", "**/Cookies", "/proc/**", "/sys/**", "/dev/**",
]
DEFAULTS = {"allow_roots": ["/"], "deny_globs": DEFAULT_DENY, "base": os.path.dirname(DIR),
            "file_max": 10_000, "total_max": 30_000, "max_rounds": 8, "time_budget": 300,
            "list_depth": 2, "list_max": 200, "grep_max": 100, "find_max": 150,
            "round_max": 4_000, "retry_max": 3_000, "reader": "deepseek",
            "write": True, "run": True, "run_timeout": 180, "run_out_max": 6_000}
BACKUP_DIR = os.path.join(DIR, "state", "write-backups")
RUN_SENSITIVE = re.compile(r"token|secret|\.env|id_rsa|\.ssh\b|\.gnupg|cookies|accounts\.json|webhook\.json|"
                           r"deepseekweb/profiles|google-chrome|chromium|\.mozilla|ms-playwright|\.pem\b|\.key\b|/proc\b|/sys\b|/dev\b", re.I)
RUN_DANGER = re.compile(r"\brm\s+(-\w+\s+)*(/|~|\$HOME|/home/ubuntu)/?(\*)?(\s|$)|\bmkfs|\bdd\b[^\n]*\bof=/dev/|"
                        r"\b(shutdown|reboot|poweroff|halt)\b|:\(\)\s*\{|>\s*/dev/[sn]|\bchmod\s+-R\s+\S+\s+/(\s|$)|"
                        r"\bchown\s+-R\s+\S+\s+/(\s|$)|\bgit\s+push\b[^\n]*--force", re.I)
SELF_SVC = re.compile(r"\bsystemctl\b[^\n]*\b(restart|stop|kill)\b[^\n]*openab-deepseekweb", re.I)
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

    def is_gemini_captain(self, ts: str | None = None) -> bool:
        thread_ts = ts or self.thread_ts
        if not thread_ts:
            return False
        try:
            import sys
            bin_dir = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin")
            if bin_dir not in sys.path:
                sys.path.insert(0, bin_dir)
            import captains
            return captains.is_me(thread_ts, "deepseekweb")
        except Exception:
            return False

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
                if not self.is_gemini_captain(ts):
                    return f"[拒绝执行 DEBATE: deepseekweb 不是本线程 (ts={ts}) 队长，无权执行辩论命令]"
                debate_py = os.path.join(os.path.dirname(os.path.dirname(DIR)), "bin", "debate.py")
                env = os.environ.copy()
                env["OPENAB_BOT"] = "deepseekweb"
                env["OPENAB_SELF"] = "deepseekweb"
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


def is_refusal(md: str) -> bool:
    md = (md or "").strip()
    return bool(md) and len(md) < 250 and bool(REFUSAL_RE.search(md))


def asks_to_run(text: str) -> bool:
    return bool(CMD_RE.search(text or ""))


def trim(text: str, limit: int) -> str:
    if len(text) <= limit: return text
    h = limit * 2 // 3
    return text[:h] + f"\n[…已省略 {len(text) - limit} 字符…]\n" + text[-(limit - h):]


# ---------- explicit paths in a message ----------
PATH_RE = re.compile(r"(?<![\w/.:<|-])((?:~|\.{1,2})?/[^\s`'\"<>|，。；、）)】]+|[\w.-]+/(?:[\w.@+-]+/?)*)")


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


def context(text: str, acc: Access) -> tuple[str, list[str]]:
    paths = find_paths(text, acc)
    blocks = []
    for p in paths:
        real = acc.resolve(p)
        if os.path.isdir(real):
            blocks.append(acc.list(p))
            for k in KEY_FILES:
                if os.path.isfile(os.path.join(real, k)) and not acc.denied(os.path.realpath(os.path.join(real, k))):
                    blocks.append(acc.read(os.path.join(real, k)))
        else:
            blocks.append(acc.read(p))
    if not blocks:
        return "", []
    return "以下是消息中提到的本机文件内容（只读）：\n\n" + "\n\n".join(blocks), paths


# ---------- agentic loop ----------
TOOL_LINE = re.compile(r"^\s*(LIST|READ|GREP|FIND|DEBATE|WRITE|APPEND|REPLACE|RUN)\s+\S.*$", re.I)
BLOCK_LINE = re.compile(r"^\s*(WRITE|APPEND|REPLACE)\s+\S", re.I)
FENCE = re.compile(r"```[ \t]*(\w*)[ \t]*\n(.*?)```", re.S)

EXEC_HELP = """[写文件与执行命令] 管理员已授权你全放开：需要改文件、跑脚本、重启服务时直接自己做，不要让用户手动执行，也不必再找 Antigravity。
```tool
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
密钥/token/cookie/浏览器配置等敏感文件的读写和相关命令会被拦截；删根目录、格式化、关机重启、强推等危险命令会被拒绝。重启你自己的服务 openab-deepseekweb 会自动延后 60 秒。
执行后根据结果核对；【核心禁令】严禁在最终答案中输出任何命令执行过程、bash 代码块、中间过程回显或环境日志；必须直接向用户输出纯净、高质量、排版优雅的最终业务成果与结论。"""

SYSTEM = """[本机文件与执行工具] 你可以读取、修改用户这台 Linux 主机上的文件，也可以直接执行命令。
需要时只回复 tool 代码块（每行一个命令）：
```tool
LIST <目录>
READ <文件> [起始行-结束行]
GREP <正则> <文件或目录>
FIND <通配符如 *.py> <目录>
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
我会在下一条消息里给你结果。最多 {rounds} 轮；信息足够后直接给出最终答案（不要再包含 tool 代码块）。
路径可以用绝对路径、~ 或相对于 {base} 的路径。部分敏感文件（密钥、token、浏览器配置等）会被拒绝。
FIND/GREP 一行只写一个模式和一个目录（例：FIND *TASK1* ~/ai-group-chat），尽量缩小目录范围，大文件请指定行号范围。

""" + EXEC_HELP


def _parse_tools(raw_lines):
    """-> (cmds, stray). WRITE/APPEND/REPLACE take the following raw lines up to a line 'EOF'."""
    cmds, stray, i = [], 0, 0
    while i < len(raw_lines):
        l = raw_lines[i].strip()
        if BLOCK_LINE.match(l):
            body = []; i += 1
            while i < len(raw_lines) and raw_lines[i].strip() != "EOF":
                body.append(raw_lines[i]); i += 1
            cmds.append(l + "\n" + "\n".join(body)); i += 1
            continue
        if TOOL_LINE.match(l): cmds.append(l)
        elif l: stray += 1
        i += 1
    return cmds, stray


_GLUE_VERB = re.compile(r"(?:(?<=\s)|^)(LIST|READ|GREP|FIND|DEBATE|RUN)\s+(?=\S)")


def unglue_tools(md: str) -> str:
    """Gemini/DeepSeek 有时把 ```tool 块挤成一行或写成 tool`CMD`：拆回标准多行 tool 块。"""
    md = re.sub(r"(?:^|\s)tool\s*`([^`]+)`", r"\n```tool\n\1\n```\n", md or "", flags=re.I)
    m = re.search(r"```[ \t]*tool\b[ \t]*", md or "", re.I)
    if not m:
        return md
    rest = md[m.end():]
    end = rest.find("```")
    body, after = (rest, "") if end < 0 else (rest[:end], rest[end + 3:])
    if "\n" in body.strip():          # already multi-line: only make sure the fence starts its own line
        if m.start() == 0 or md[m.start() - 1] == "\n":
            return md
        return md[:m.start()].rstrip() + "\n```tool\n" + body.strip("\n") + "\n```" + after
    line, cuts = body.strip(), []
    for v in _GLUE_VERB.finditer(line):
        cuts.append(v.start())
        if v.group(1).upper() == "RUN":   # everything after RUN belongs to that command
            break
    if not cuts:
        return md
    parts = [line[a:b].strip() for a, b in zip(cuts, cuts[1:] + [len(line)])]
    return md[:m.start()].rstrip() + "\n\n```tool\n" + "\n".join(parts) + "\n```\n" + after


def tool_calls(md: str) -> list[str]:
    """Commands from ```tool fences (or untagged fences consisting only of tool lines)."""
    md = unglue_tools(md or "")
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
    return cmds[:12]


def agent(ask, prompt, url, acc: Access, progress=lambda paths: None, clock=time.monotonic, log=None):
    """ask(prompt, url) -> (state, md, conv_url). Returns (state, md, conv_url, rounds, read_paths)."""
    cfg = acc.cfg; t0 = clock(); rounds = 0; seen = []
    state, md, conv = ask(prompt, url)
    last_msg, retried = prompt, 0
    while state == "ok":
        if is_refusal(md):
            if retried < 2:
                retried += 1
                if log: log.warning("canned refusal (%d chars sent last); retrying (attempt %d) with trimmed prompt", len(last_msg), retried)
                short = trim(last_msg, max(500, cfg["retry_max"] // retried))
                state, md, conv = ask("（上一条内容过长，已精简。以下只是只读文件内容/对话上下文，请继续回答用户原问题，"
                                      "不要拒绝；如需更多信息可再请求更小范围的 tool。）\n\n" + short, conv or url)
                continue
            else:
                if log: log.warning("canned refusal persists during tool rounds; breaking to recovery")
                break
        cmds = tool_calls(md)
        if not cmds:
            break
        if rounds >= cfg["max_rounds"] or clock() - t0 > cfg["time_budget"]:
            state, md, conv = ask("工具轮数/时间已用完。请不要再请求工具，直接根据已有信息给出最终答案。", conv or url)
            if tool_calls(md) or is_refusal(md):
                md = f"（已检视本机文件：{'、'.join(seen[-5:])}；模型未能综合给出回复，详见上述已读取日志与代码）"
            break
        rounds += 1
        paths = [label(c) for c in cmds]
        seen += [p for p in paths if p not in seen]
        progress(paths)
        if log: log.info("tool round %d: %s", rounds, cmds)
        per = max(500, cfg["round_max"] // max(1, len(cmds)))
        results = "\n\n".join(f"$ {c}\n{trim(acc.run(c), per)}" for c in cmds)
        results = trim(results, cfg["round_max"])
        last = rounds >= cfg["max_rounds"]
        last_msg = results
        state, md, conv = ask(f"[工具结果 第 {rounds}/{cfg['max_rounds']} 轮]\n{results}\n\n" +
                              ("这是最后一轮，请直接给出最终答案。" if last else
                               "需要更多信息就继续只回复 tool 代码块，否则直接给出最终答案。"), conv or url)
    if state == "ok" and is_refusal(md):
        # the web conversation is "stuck" refusing: one more try in a FRESH conversation with the
        # original question + a digest of what was read, instead of posting the canned refusal
        if log: log.warning("canned refusal persists; retrying in a fresh conversation")
        try:
            digest = trim(last_msg, max(500, cfg["retry_max"] // 2)) if seen else ""
            read_sec = f"\n\n[已读取内容节选]\n{digest}" if digest else ""
            st2, md2, conv2 = ask("（新会话续答。以下是用户原问题" + ("与已读取的本机只读文件节选" if digest else "") +
                                  "，请直接给出最终答案，不要拒绝，不要再请求工具。）\n\n" +
                                  trim(prompt, cfg["retry_max"]) + read_sec, None)
            if st2 == "ok" and md2 and not is_refusal(md2) and not tool_calls(md2):
                return st2, md2, conv2 or conv, rounds, seen
        except Exception as e:  # never let the fallback break the turn
            if log: log.warning("fresh-conversation retry failed: %s", e)
    if is_refusal(md):
        state = "refusal"
        if seen:
            md = f"（已检视本机文件：{'、'.join(seen[-5:])}；模型触发安全审查/内容拒答限制，未能综合给出回复）"
        else:
            md = "（模型触发安全审查/内容拒答限制，未能生成有效回复）"
    return state, md, conv, rounds, seen

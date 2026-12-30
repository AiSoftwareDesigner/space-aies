"""Antigravity (agy CLI) as the file reader for the ChatGPT-web bot.
ChatGPT web tends to answer raw file/log dumps with a canned refusal, so local reading is done by agy
(account pool from ../agy) and ChatGPT only gets a cleaned-up briefing.  Read-only by prompt + plan mode."""
import importlib.util, json, os, re, subprocess, time

DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(DIR)
AGY = "/home/ubuntu/.local/bin/agy"
WS = os.path.join(ROOT, "workspace")
MAX_CHARS = 6000

NEED_RE = re.compile(r"文件|日志|\blog\b|代码|源码|脚本|配置|config|读取|查看|检查|看看|看一下|查一下|排查|进度|任务|"
                     r"relay|bot|机器人|卡住|卡主|卡了|报错|错误|异常|为什么|怎么回事|目录|\.py\b|\.json\b|\.md\b|"
                     r"openab|grokbot|antigravity|gemini|cursor|chatgpt|chatgptweb|账号|配额|调度|轮询|故障|隔离|"
                     r"死循环|回执|免责|拒答|拦截|机制|原理|架构|分析|验证|测试|看护|守护|systemd|服务|进程|辩论", re.I)


def _pool():
    spec = importlib.util.spec_from_file_location("agy_pool_reader", os.path.join(ROOT, "agy", "pool.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def wanted(text: str, explicit) -> bool:
    return bool(explicit) or bool(NEED_RE.search(text or ""))


PROMPT = """你是「资料员」，只负责读取本机（Linux，用户 Mia）的文件和日志，为另一个 AI（ChatGPT 网页版）整理一份简报。
严格只读：不要修改/创建/删除任何文件，不要重启服务，不要执行有副作用的命令（可以 cat/grep/ls/tail/ps 之类只读查看）。
严禁执行 pytest、测试用例或任何 benchmark 压测命令，禁止在后台自发启动测试套件。
不要读取密钥、token、cookie、浏览器配置等敏感文件，简报里也不要出现任何密钥或令牌。
相关目录：/home/ubuntu/ai-group-chat（Slack 多机器人 openab 方案），工作区 {ws}。

【极其重要·时效与轮数上限】时效极其紧迫！严禁无休止遍历代码！你最多只能执行 2~3 次工具调用（如 cat/grep/head 查看最核心的关键文件），在获取到基础事实后必须立即给出简报输出！严禁深入发散！

请输出中文简报（不超过 {limit} 字），格式：
1. 结论要点（3-8 条，直接回答"现状是什么"）
2. 关键证据：文件路径:行号 + 很短的代码/日志节选（每段不超过 8 行，去掉无关噪音）
3. 尚不确定、需要进一步确认的地方
不要写寒暄，不要给最终建议的长文，ChatGPT 会基于简报回答用户。
只围绕「当前线程」和「用户这条消息」整理：日志/状态里出现的其他 Slack 线程（别的 thread_ts）的任务和进展一律不要写进简报，除非用户这条消息明确问到。

[Slack 线程最近上下文]
{ctx}

[用户这条消息]
{question}
"""


def brief(question: str, thread_ctx: str = "", thread_key: str = "", log=None, timeout: int = 420) -> tuple[str, str]:
    """-> (briefing_text, account) ; ('', reason) on failure."""
    try:
        P = _pool(); c = P.load_config()
    except Exception as e:
        return "", f"pool error {e}"
    prompt = PROMPT.format(ws=WS, limit=MAX_CHARS, ctx=(thread_ctx or "（无）")[-3000:], question=question[-3000:])
    base = os.environ.copy()
    base["HOME"] = os.environ.get("BOTS_REAL_HOME", "/home/ubuntu")
    proxy = base.get("https_proxy") or base.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        base.setdefault(k, proxy)
    tkey = "gemreader:" + thread_key if thread_key else None
    tried, last_err = [], ""
    for acct in [a for a in P.pick(tkey, c)][:3]:
        tried.append(acct)
        cmd = [AGY, "-p", prompt, "--output-format", "json", "--model", "gemini-3.8-flash-high",
               "--mode", "plan", "--disable-slash-commands", "--dangerously-skip-permissions", "--add-dir", ROOT,
               "--print-timeout", f"{max(45, timeout - 15)}s"]
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=WS, env=P.env_for(acct, base, c), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            last_err = "timeout"
            P.record(acct, "hang", "gemini reader timeout", c=c, set_current=False)
            if log: log.warning("agy reader %s timed out", acct)
            continue
        raw = (r.stdout or "").strip()
        try:
            data = json.loads(raw[raw.find("{"):]) if "{" in raw else {}
        except json.JSONDecodeError:
            data = {}
        resp = str(data.get("response") or "").strip()
        if resp:
            # 过滤纯英文独白前缀 (如 "I have launched...", "I have run...", "I have started...")
            if re.match(r"^\s*I have (?:launched|run|started)\b", resp, re.I):
                resp = re.sub(r"^\s*I have (?:launched|run|started)[^\n]*\n*", "", resp, flags=re.I).strip()
        if resp and data.get("status") in (None, "SUCCESS"):
            P.record(acct, "ok", c=c, set_current=False, thread=tkey)
            if log: log.info("agy reader ok acct=%s %.0fs chars=%d", acct, time.time() - t0, len(resp))
            return resp[:MAX_CHARS * 2], acct
        err = str(data.get("error") or r.stderr or raw)[-400:]
        v = P.verdict(err)
        if v in ("quota", "invalid"):
            P.record(acct, v, err[:150], c=c, set_current=False)
        last_err = err
        if log: log.warning("agy reader %s failed verdict=%s err=%s", acct, v, err[:200])
    return "", last_err or "no agy account"

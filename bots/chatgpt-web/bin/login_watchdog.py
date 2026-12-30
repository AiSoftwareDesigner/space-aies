#!/usr/bin/env python3
"""带宽守护 + 自动批量登录。

背景（2026-11-01）：隧道出口掉到 3~5 KB/s，而 chatgpt.com/auth/login_with 是多 MB 的 SPA，
加载不完整就永远 readyState=loading + 白屏。所以登录必须等带宽恢复再跑，硬跑只会刷一堆假失败。

行为：
  1. 每 PROBE_INTERVAL 秒测一次出口带宽（多个候选代理，取最快）
  2. 带宽 >= THRESHOLD_KBPS 才动手，否则继续等
  3. 逐个处理待登录账号：先 check（已是 ok 就跳过），否则跑 auto_login_slow.py --headful
  4. 成功的号自动 enable + bind 到 chatgpt-web1
  5. 跑的过程中带宽掉了就停下来退回等待

用法:
  nohup python3 -u bin/login_watchdog.py > /tmp/login_watchdog.log 2>&1 &
  tail -f /tmp/login_watchdog.log
"""
from __future__ import annotations
import json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path("/home/ubuntu/ai-group-chat/chatgptweb")
APP = "chatgpt-web1"
LOG = Path("/tmp/login_watchdog.log")

# 待登录账号（acct14 是 Outlook，走另一套流程，不在此列）
PENDING = ["acct7", "acct8", "acct9", "acct10", "acct11", "acct12", "acct13", "acct1", "acct3"]

# 候选代理，测速取最快
PROXIES = ["http://127.0.0.1:7890", "http://100.64.0.11:7890"]

# 探针：需要一个稳定的小文件；用 ChatGPT CDN 上真实会加载的 chunk 最贴近实况
PROBE_URL = "https://chatgpt.com/cdn/assets/200429.893343fc29.js"

PROBE_INTERVAL = 90       # 测速间隔（秒）
# 实测：20 KB/s 时 login_with 页约 84s 就能渲染出来；页面对 chunk 是懒加载的，不需要全部 5MB。
# 所以阈值定在 15 KB/s，太高会永远等不到（隧道在 2.7~9.4 KB/s 之间波动）。
THRESHOLD_KBPS = 8
PROBE_SECONDS = 10        # 单次测速时长
PROBE_TRIES = 3           # 单次测速重试次数（隧道抖动大，取最大值）
LOGIN_TIMEOUT = 1800      # 单账号登录上限（慢链路要留足）

PROXY_FILE = Path("/tmp/login_watchdog.proxy")


def log(msg: str) -> None:
    line = f"{time.strftime('%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)


def probe(proxy: str, url: str, secs: int = PROBE_SECONDS) -> float:
    """返回 KB/s；失败返回 0。

    注意：慢链路下 curl 必然以 28（超时）退出，但 -w 已经把 speed_download 写进 stdout 了，
    所以必须用 run() 读 stdout，不能用 check_output（非 0 退出码会抛异常，把真实速度丢掉）。
    """
    try:
        r = subprocess.run(
            ["curl", "-s", "-o", "/dev/null",
             "-w", "%{speed_download}", "--max-time", str(secs),
             "-x", proxy, url],
            capture_output=True, text=True, timeout=secs + 10, errors="replace",
        )
        txt = (r.stdout or "").strip()
        return float(txt) / 1024.0 if txt else 0.0
    except Exception:
        return 0.0


def best_proxy() -> tuple[str, float]:
    best, speed = PROXIES[0], 0.0
    for p in PROXIES:
        s = 0.0
        for _ in range(PROBE_TRIES):
            s = max(s, probe(p, PROBE_URL))
            if s >= THRESHOLD_KBPS:
                break
        log(f"  探速 {p} = {s:.1f} KB/s")
        if s > speed:
            best, speed = p, s
    return best, speed


def run(cmd: list[str], timeout: int | None = None, env: dict | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           timeout=timeout, env=env, errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    except Exception as e:
        return 1, str(e)


def is_ok(acct: str, proxy: str) -> bool:
    env = dict(os.environ, CHATGPTWEB_PROXY=proxy)
    rc, out = run([sys.executable, "chatgptweb.py", "check", acct], timeout=180, env=env)
    ok = "status=ok" in out
    log(f"  check {acct}: {'ok' if ok else '需登录'} ({out.strip().splitlines()[-1][:90] if out.strip() else 'no out'})")
    return ok


def can_chat(acct: str, proxy: str) -> bool:
    """真实对话闸门：只有聊得通才允许入池。

    血泪教训（2026-11-01 acct6）：page 级 check=ok 不代表能用，
    ask 可能返回 conv_error。宁可少一个号，也不能塞个坏号进池子。
    """
    env = dict(os.environ, CHATGPTWEB_PROXY=proxy)
    rc, out = run([sys.executable, "chatgptweb.py", "ask", acct, "只回复两个字：在线"],
                  timeout=420, env=env)
    ok = (rc == 0) and ("status: ok" in out)
    log(f"  ask {acct}: {'通' if ok else '不通'} (rc={rc})")
    if not ok:
        log("    " + " ".join(out.strip().splitlines()[:3])[:200])
    return ok


def enable_and_bind(acct: str) -> None:
    run([sys.executable, "accounts.py", "enable", acct], timeout=90)
    run([sys.executable, "accounts.py", "bind", APP, acct], timeout=90)
    log(f"  已启用并绑定 {acct} -> {APP}")


def main() -> int:
    log("=" * 60)
    log(f"watchdog 启动，待处理 {len(PENDING)} 个号: {' '.join(PENDING)}")
    log(f"阈值 {THRESHOLD_KBPS} KB/s，探针间隔 {PROBE_INTERVAL}s")
    done: list[str] = []

    while True:
        todo = [a for a in PENDING if a not in done]
        if not todo:
            log(f"全部处理完毕: done={done}")
            return 0

        proxy, speed = best_proxy()
        if speed < THRESHOLD_KBPS:
            log(f"带宽 {speed:.1f} KB/s < {THRESHOLD_KBPS}，等待 {PROBE_INTERVAL}s 后重试"
                f"（剩余 {len(todo)}: {' '.join(todo)}）")
            time.sleep(PROBE_INTERVAL)
            continue

        log(f"带宽 {speed:.1f} KB/s 达标，出口用 {proxy}")
        PROXY_FILE.write_text(proxy)
        env = dict(os.environ, CHATGPTWEB_PROXY=proxy, DISPLAY=os.environ.get("DISPLAY", ":0"))

        for acct in list(todo):
            # 动手前再确认一次带宽，避免中途塌了白刷失败
            s2 = probe(proxy, PROBE_URL)
            if s2 < THRESHOLD_KBPS / 3:
                log(f"带宽掉到 {s2:.1f} KB/s，暂停本轮")
                break

            if is_ok(acct, proxy):
                log(f"  {acct} 页面级已健康，再用真实对话确认")
                if can_chat(acct, proxy):
                    log(f"  {acct} 对话通过，跳过登录直接启用")
                    enable_and_bind(acct)
                    done.append(acct)
                else:
                    log(f"  {acct} 登录态在但对话不通，暂不入池（下轮重试）")
                continue

            log(f"  开始登录 {acct}（出口 {proxy}）…")
            rc, out = run(
                [sys.executable, "-u", "bin/auto_login_slow.py", acct,
                 "--headful", "--timeout", "600"],
                timeout=LOGIN_TIMEOUT, env=env,
            )
            tail = "\n".join([ln for ln in out.strip().splitlines() if ln.strip()][-6:])
            log(f"  {acct} rc={rc}\n{tail}")

            if is_ok(acct, proxy) and can_chat(acct, proxy):
                enable_and_bind(acct)
                done.append(acct)
            else:
                log(f"  {acct} 未通过（页面或对话），下轮会重试")

        time.sleep(PROBE_INTERVAL)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("watchdog 被手动停止")

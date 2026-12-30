"""线路体检：把「ChatGPT 打不开」拆成可判定的三层，别再把服务器宕机说成「地区/代理被拒」。

    L1 本机代理端口   —— 127.0.0.1:7890 能不能连（Clash 内核活着吗）
    L2 代理隧道出口   —— 通过代理访问 https://chatgpt.com/ 能不能拿到 HTTP 响应
    L3 专线服务器     —— 出口服务器 IP:443 直连 TCP（服务器本身是否在线）

2026-11-02 凌晨实测：L1 通、L2 不通、L3 全端口超时 → 是阿里云 SG 那台专线机停了/挂了，
不是 ChatGPT 地区限制，也不是账号问题。只有 L1 挂才是「代理没起」；L3 挂要去云控制台开机。

用法：
    python3 netcheck.py            # 人读
    python3 netcheck.py --json     # 机器读
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
# 专线服务器清单：环境变量可覆盖，逗号分隔 host:port
EGRESS = [x.strip() for x in os.environ.get(
    "CHATGPTWEB_EGRESS_HOSTS",
    "203.0.113.20:443,edge.example.invalid:443").split(",") if x.strip()]
TARGETS = ["https://chatgpt.com/", "https://www.google.com/generate_204"]


def tcp(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def via_proxy(url: str, proxy: str | None = None, timeout: float = 8.0):
    """通过代理取一次 HTTP 状态；返回 (code, seconds, err)。code=0 表示没拿到 HTTP 响应。"""
    proxy = proxy or PROXY
    t0 = time.time()
    try:
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 netcheck"})
        with op.open(req, timeout=timeout) as r:
            return int(getattr(r, "status", 0) or 0), round(time.time() - t0, 2), ""
    except urllib.error.HTTPError as e:
        return int(e.code or 0), round(time.time() - t0, 2), ""
    except Exception as e:  # noqa: BLE001
        return 0, round(time.time() - t0, 2), type(e).__name__ + ": " + str(e)[:120]


def diagnose(json_out: bool = False):
    """三层体检，返回 dict（human 是一句可以直接发到 Slack 的中文结论）。"""
    p = urllib.parse.urlparse(PROXY)
    phost, pport = p.hostname or "127.0.0.1", p.port or 7890
    out = {"at": round(time.time(), 1), "proxy": PROXY, "layers": {}, "servers": {},
           "ok": False, "human": ""}
    out["layers"]["proxy_port"] = tcp(phost, pport)
    web_ok = False
    for u in TARGETS:
        code, sec, err = via_proxy(u)
        out["layers"]["http:" + u] = {"code": code, "seconds": sec, "error": err}
        if code:
            web_ok = True
    for item in EGRESS:
        host, _, port = item.partition(":")
        out["servers"][item] = tcp(host, int(port or 443), timeout=3.0)
    out["ok"] = web_ok
    if not out["layers"]["proxy_port"]:
        out["human"] = (f"本机代理 {phost}:{pport} 连不上（Clash/mihomo 内核没在跑）。"
                        "这是本机服务问题，不是 ChatGPT 地区限制：重启 Clash 后重发本条即可。")
    elif web_ok:
        out["human"] = "线路正常（代理和出口都通）。"
    elif not any(out["servers"].values()):
        dead = "、".join(k for k, v in out["servers"].items() if not v) or "专线服务器"
        out["human"] = (f"本机代理活着，但专线服务器 {dead} 直连全部超时 → 服务器本身宕机/被停，"
                        "不是 ChatGPT 地区限制，也不是账号问题。请到云控制台把专线机开机；"
                        "恢复后无需改代码，下一条消息会自动走通。")
    else:
        out["human"] = ("代理端口和专线服务器都通，但通过代理拿不到 ChatGPT 响应 → 隧道进程/订阅节点异常"
                        "（可能节点被封或到期）。建议在 Clash 里换节点或重启隧道。")
    return out


if __name__ == "__main__":
    r = diagnose("--json" in sys.argv)
    if "--json" in sys.argv:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print(r["human"])
        for k, v in r["layers"].items():
            print(f"  {k}: {v}")
        for k, v in r["servers"].items():
            print(f"  server {k}: {'OK' if v else 'FAIL'}")

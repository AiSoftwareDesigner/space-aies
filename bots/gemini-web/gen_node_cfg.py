#!/usr/bin/env python3
"""把公开订阅里的节点 URI 转成 mihomo(JSON/YAML) 配置，供临时测试出口用。"""
import base64
import json
import re
import sys
import urllib.parse as up

SRC = sys.argv[1] if len(sys.argv) > 1 else "/tmp/nodes/links.txt"
OUT = sys.argv[2] if len(sys.argv) > 2 else "/home/ubuntu/ai-group-chat/geminiweb/state/mihomo-test.json"
LIMIT = int(sys.argv[3]) if len(sys.argv) > 3 else 60
BAD_HOST = re.compile(r"^(127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|localhost)")


def q(u):
    return {k: v[0] for k, v in up.parse_qs(u.query).items()}


def host_ok(h):
    return bool(h) and not BAD_HOST.match(h) and " " not in h


def conv(link):
    try:
        scheme = link.split("://")[0]
        if scheme == "vmess":
            b = link[8:]
            b += "=" * (-len(b) % 4)
            d = json.loads(base64.b64decode(b).decode("utf-8", "ignore"))
            add, port, pid = d.get("add"), int(d.get("port") or 0), d.get("id")
            if not (host_ok(add) and port and pid):
                return None
            p = {"name": (d.get("ps") or add)[:40], "type": "vmess", "server": add, "port": port,
                 "uuid": pid, "alterId": int(d.get("aid") or 0), "cipher": d.get("scy") or "auto", "udp": True}
            net = (d.get("net") or "tcp").lower()
            tls = str(d.get("tls") or "").lower() in ("tls", "reality")
            if net == "ws":
                p["network"] = "ws"
                p["ws-opts"] = {"path": d.get("path") or "/", "headers": {"Host": d.get("host") or add}}
            elif net == "grpc":
                p["network"] = "grpc"
                p["grpc-opts"] = {"grpc-service-name": d.get("path") or ""}
            if tls:
                p["tls"] = True
                p["servername"] = d.get("sni") or d.get("host") or add
                p["skip-cert-verify"] = True
            return p
        if scheme == "vless":
            u = up.urlsplit(link)
            qs = q(u)
            if not (host_ok(u.hostname) and u.port and u.username):
                return None
            sec = (qs.get("security") or "none").lower()
            if sec in ("xtls", "none") and (qs.get("type") or "tcp") != "ws":
                if sec == "none":
                    pass
            p = {"name": (up.unquote(u.fragment) or u.hostname)[:40], "type": "vless", "server": u.hostname,
                 "port": u.port, "uuid": u.username, "udp": True}
            if qs.get("flow"):
                p["flow"] = qs["flow"]
            net = (qs.get("type") or "tcp").lower()
            if net in ("ws", "grpc"):
                p["network"] = net
                if net == "ws":
                    p["ws-opts"] = {"path": qs.get("path") or "/",
                                    "headers": {"Host": qs.get("host") or u.hostname}}
                else:
                    p["grpc-opts"] = {"grpc-service-name": qs.get("serviceName") or ""}
            if sec in ("tls", "reality"):
                p["tls"] = True
                p["servername"] = qs.get("sni") or qs.get("host") or u.hostname
                p["skip-cert-verify"] = True
                p["client-fingerprint"] = qs.get("fp") or "chrome"
                if sec == "reality":
                    p["reality-opts"] = {"public-key": qs.get("pbk") or "", "short-id": qs.get("sid") or ""}
            return p
        if scheme == "trojan":
            u = up.urlsplit(link)
            qs = q(u)
            if not (host_ok(u.hostname) and u.port and u.username):
                return None
            p = {"name": (up.unquote(u.fragment) or u.hostname)[:40], "type": "trojan", "server": u.hostname,
                 "port": u.port, "password": u.username, "udp": True, "skip-cert-verify": True,
                 "sni": qs.get("sni") or qs.get("peer") or u.hostname}
            net = (qs.get("type") or "tcp").lower()
            if net == "ws":
                p["network"] = "ws"
                p["ws-opts"] = {"path": qs.get("path") or "/", "headers": {"Host": qs.get("host") or u.hostname}}
            return p
        if scheme == "ss":
            body = link[5:].split("#")[0]
            if "plugin=" in body:
                return None
            if "@" in body:
                userinfo, hostpart = body.split("@", 1)
                if ":" not in userinfo:
                    userinfo = base64.b64decode(userinfo + "=" * (-len(userinfo) % 4)).decode()
                method, _, password = userinfo.partition(":")
                host, _, port = hostpart.rpartition(":")
            else:
                dec = base64.b64decode(body + "=" * (-len(body) % 4)).decode()
                userinfo, hostpart = dec.split("@", 1)
                method, _, password = userinfo.partition(":")
                host, _, port = hostpart.rpartition(":")
            host = host.strip("[]")
            if not (host_ok(host) and port.isdigit() and method and password):
                return None
            return {"name": (up.unquote(link.split("#")[1]) if "#" in link else host)[:40], "type": "ss",
                    "server": host, "port": int(port), "cipher": method, "password": password, "udp": True}
    except Exception:
        return None
    return None


def main():
    seen, out = set(), []
    for line in open(SRC, encoding="utf-8", errors="ignore"):
        line = line.strip()
        if not line or "://" not in line:
            continue
        if line.startswith("https://"):
            continue
        p = conv(line)
        if not p:
            continue
        key = (p["type"], p["server"], p["port"])
        if key in seen:
            continue
        seen.add(key)
        p["name"] = re.sub(r"[^\w\u4e00-\u9fa5.-]+", "_", p["name"])[:32] + f"#{len(out)}"
        out.append(p)
        if len(out) >= LIMIT:
            break
    cfg = {"mixed-port": 7890, "allow-lan": False, "mode": "global", "log-level": "warning",
           "external-controller": "127.0.0.1:9090", "dns": {"enable": False},
           "proxies": out, "proxy-groups": [], "rules": ["MATCH,DIRECT"]}
    json.dump(cfg, open(OUT, "w"), ensure_ascii=False, indent=1)
    print(f"{len(out)} nodes -> {OUT}")
    for p in out[:10]:
        print(" ", p["type"], p["server"], p["port"], p["name"])


if __name__ == "__main__":
    main()

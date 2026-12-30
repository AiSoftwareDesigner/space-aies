#!/usr/bin/env python3
"""DNS 修正 HTTP 代理（127.0.0.1:7891 -> Clash 7890）。

背景：本机 Clash 以 global 模式运行且配置里没有 dns 段，收到 CONNECT 的域名时用被污染的
系统 DNS 解析：accounts.google.com / gemini.gstatic.com / github.com 之类会落到污染 IP，
表现为 Chrome 里「资源 0 字节、3ms 失败」，Gemini 页面只剩空壳。

做法：本地 HTTP 代理，收到 CONNECT host:port 时先查本地缓存（持久化到 state/dnsfix_cache.json，
启动时预热常用域名），缓存没有再走 DoH（1.1.1.1 / 8.8.8.8 / 9.9.9.9，经 7890 隧道）解析，
然后把 CONNECT 换成 ip:port 发给 7890。这样上游内核不会再用污染 DNS。
解析失败时原样透传域名，保持旧行为，不会把原本能走的流量弄坏。
"""
import concurrent.futures as cf
import json
import os
import socket
import socketserver
import subprocess
import threading
import time

DIR = os.path.dirname(os.path.abspath(__file__))
LISTEN = ("127.0.0.1", int(os.environ.get("DNSFIX_PORT", "7891")))
UPSTREAM = ("127.0.0.1", int(os.environ.get("DNSFIX_UPSTREAM_PORT", "7890")))
CACHE_FILE = os.path.join(DIR, "state", "dnsfix_cache.json")
DOH = ["https://1.1.1.1/dns-query?name={name}&type=A",
       "https://8.8.8.8/resolve?name={name}&type=A",
       "https://9.9.9.9/dns-query?name={name}&type=A"]
TTL = 3600
SEED = [
    "gemini.google.com", "gemini.gstatic.com", "www.gstatic.com", "accounts.google.com",
    "accounts.google.com.sg", "www.google.com", "www.google.com.sg", "play.google.com",
    "clients6.google.com", "ogads-pa.clients6.google.com", "www.googletagmanager.com",
    "googletagmanager.com", "googleads.g.doubleclick.net", "www.google-analytics.com",
    "lh3.googleusercontent.com", "ssl.gstatic.com", "fonts.gstatic.com", "ogads-pa.googleapis.com",
    "oauth2.googleapis.com", "content-autofill.googleapis.com", "apis.google.com",
    # Gemini SPA 的资源域名：缺一个页面就白屏（2026-11-02）
    "gemini.google.com.sg", "www.google.co.uk", "accounts.youtube.com", "youtube.com",
    "i.ytimg.com", "ssl.gstatic.cn", "www.gstatic.cn", "fonts.googleapis.com",
    "csp.withgoogle.com", "consent.google.com", "consent.youtube.com",
    "static.doubleclick.net", "pagead2.googlesyndication.com", "www.googleadservices.com",
    "recaptcha.net", "www.recaptcha.net", "gstatic.com", "googleusercontent.com",
    "lh3.google.com", "ogs.google.com", "support.google.com", "policies.google.com",
    "myaccount.google.com", "contacts.google.com", "drive.google.com",
]
_lock = threading.Lock()
_cache = {}
_inflight = {}
_pool = cf.ThreadPoolExecutor(max_workers=8)


def _log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def _load():
    try:
        d = json.load(open(CACHE_FILE))
        now = time.time()
        for k, v in d.items():
            if isinstance(v, list) and v:
                _cache[k] = (v, now + TTL)
    except Exception:
        pass


def _save():
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        with _lock:
            d = {k: v[0] for k, v in _cache.items() if v[0]}
        json.dump(d, open(CACHE_FILE, "w"))
    except Exception:
        pass


def _doh(url, name):
    env = dict(os.environ)
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(k, None)
    try:
        r = subprocess.run(
            ["curl", "-s", "--max-time", "6", "-x", "http://%s:%d" % UPSTREAM,
             url.format(name=name), "-H", "accept: application/dns-json"],
            capture_output=True, text=True, timeout=10, env=env)
        d = json.loads(r.stdout)
        return [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
    except Exception:
        return []


def _resolve_blocking(name):
    # 三个 DoH 并发查，取最快返回的非空结果（串行时最坏 3×6s，页面资源会大量超时）
    with cf.ThreadPoolExecutor(3) as ex:
        futs = [ex.submit(_doh, url, name) for url in DOH]
        for fut in cf.as_completed(futs, timeout=12):
            try:
                ips = fut.result()
            except Exception:
                ips = []
            if ips:
                with _lock:
                    _cache[name] = (ips, time.time() + TTL)
                return ips
    with _lock:
        _cache[name] = ([], time.time() + 60)
    return []


def resolve(name):
    """同步解析（带缓存 + 单飞），返回 IP 列表。"""
    now = time.time()
    with _lock:
        hit = _cache.get(name)
        if hit and hit[1] > now:
            return hit[0]
        fut = _inflight.get(name)
        if fut is None:
            fut = _pool.submit(_resolve_blocking, name)
            _inflight[name] = fut
    try:
        return fut.result(timeout=25)
    except Exception:
        return []


def warm():
    """串行度很低地预热：隧道带宽只有几十 KB/s，一次开 8 个 DoH 会把整条链路打死。"""
    _log("预热 DNS:", len(SEED), "个域名（并发 5）")
    q = [n for n in SEED if not (_cache.get(n) and _cache[n][1] > time.time())]
    with cf.ThreadPoolExecutor(5) as ex:
        list(ex.map(resolve, q))
    _save()


def _mark_good(host, ip):
    """把实测可连的 IP 挪到列表首位，后续同域名连接优先用它。"""
    with _lock:
        cur = _cache.get(host)
        ips = list((cur[0] if cur else []) or [])
        if ip in ips:
            ips.remove(ip)
        ips.insert(0, ip)
        _cache[host] = (ips, time.time() + TTL)


def _pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except Exception:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass


class Handler(socketserver.StreamRequestHandler):
    timeout = 300

    def _connect(self, target):
        s = socket.create_connection(UPSTREAM, timeout=8)
        s.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target, target)).encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        if b" 200 " not in resp.split(b"\r\n")[0]:
            s.close()
            return None
        return s

    def handle(self):
        try:
            line = self.rfile.readline(65536).decode("latin-1").strip()
            if not line:
                return
            parts = line.split(" ")
            method, target = parts[0], (parts[1] if len(parts) > 1 else "")
            headers = []
            while True:
                h = self.rfile.readline(65536).decode("latin-1")
                if not h or h in ("\r\n", "\n"):
                    break
                headers.append(h.rstrip("\r\n"))
            if method.upper() != "CONNECT":
                self._plain(method, target, headers)
                return
            host, _, port = target.rpartition(":")
            port = port or "443"
            up = None
            tried = []
            if host and not host.replace(".", "").isdigit():
                ips = resolve(host)
                for ip in ips[:3]:            # 同一域名只有部分 Google IP 可达，逐个试（最多 3 个，太快失败就兜底透传）
                    tried.append(ip)
                    up = self._connect(f"{ip}:{port}")
                    if up:
                        _mark_good(host, ip)
                        break
                if up is None:
                    _log("CONNECT fail", host, "tried", tried)
            if up is None:
                up = self._connect(target)    # 兜底：原样把域名交给上游
            if up is None:
                self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.wfile.flush()
            a = self.connection
            t = threading.Thread(target=_pipe, args=(up, a), daemon=True)
            t.start()
            _pipe(a, up)
            t.join(timeout=5)
            up.close()
        except Exception:
            pass

    def _plain(self, method, target, headers):
        try:
            up = socket.create_connection(UPSTREAM, timeout=20)
            up.sendall((f"{method} {target} HTTP/1.1\r\n" + "".join(h + "\r\n" for h in headers) + "\r\n").encode("latin-1"))
            a = self.connection
            t = threading.Thread(target=_pipe, args=(up, a), daemon=True)
            t.start()
            _pipe(a, up)
            t.join(timeout=5)
            up.close()
        except Exception:
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 256


if __name__ == "__main__":
    _load()
    _log(f"dnsfix proxy on {LISTEN} -> upstream {UPSTREAM}, cache={len(_cache)}")
    # 预热放后台线程：慢链路上 21 个域名要 1 分钟以上，不能阻塞监听（否则启动期全部 502）
    threading.Thread(target=warm, daemon=True, name="dnsfix-warm").start()
    Server(LISTEN, Handler).serve_forever()

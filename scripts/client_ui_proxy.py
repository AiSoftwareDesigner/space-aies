#!/usr/bin/env python3
"""Multi-Path Make-Before-Break Local Forwarder, RTT Racer & Asset Cache for AI Group Chat WebUI.

Designed for client laptops / workstations connecting to a remote AI Group Chat control plane across
NAT / UDP-blocked corporate networks:
1. Continuously races HTTP `/health` RTT across:
   - `lan-direct` (`<remote-host>:<remote-port>`, ~1-3ms when on the same LAN)
   - `easytier-socks5` (local userspace EasyTier SOCKS5 `127.0.0.1:<socks-port>` -> `<remote-host>:<remote-port>`)
   - `custom-mesh-*` (optional extra virtual IP endpoints from `~/.config/aigroupchat-mesh-targets`)
   - `tailscale-direct` (optional `--tailscale-host <100.x.y.z>`)
   - `ssh-jump` (optional `--ssh-jump <user@bastion>` last-resort tunnel)
2. Caches immutable Vite fingerprinted bundles (`/assets/*-<hash>.(js|mjs|css)`) in memory + local disk
   so subsequent UI refreshes load in ~1ms even over WAN links.
3. Auto-heals local `easytier-mesh.service` if the userspace SOCKS5 proxy stalls after host sleep/roaming.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import pathlib
import re
import signal
import socket
import struct
import sys
import time
from typing import Any

IMMUTABLE_ASSET_RE = re.compile(
    r"^GET (/assets/[A-Za-z0-9._-]+-[A-Za-z0-9_-]{6,}\.(?:js|mjs|css)) HTTP/1\.1\r\n",
    re.ASCII,
)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="AI Group Chat Multi-Path Local WebUI Accelerator")
    ap.add_argument("--listen-host", default=os.environ.get("AIGC_UI_LISTEN_HOST", "127.0.0.1"))
    ap.add_argument("--listen-port", type=int, default=int(os.environ.get("AIGC_UI_LISTEN_PORT", "8090")))
    ap.add_argument(
        "--remote-host",
        default=os.environ.get("AIGC_REMOTE_HOST", ""),
        help="Remote control plane LAN IP or EasyTier virtual IP (e.g. 192.168.1.10 or 10.144.144.1)",
    )
    ap.add_argument("--remote-port", type=int, default=int(os.environ.get("AIGC_REMOTE_PORT", "8090")))
    ap.add_argument("--tailscale-host", default=os.environ.get("AIGC_TAILSCALE_HOST", ""))
    ap.add_argument("--socks-port", type=int, default=int(os.environ.get("AIGC_EASYTIER_SOCKS_PORT", "15890")))
    ap.add_argument("--ssh-jump", default=os.environ.get("AIGC_SSH_JUMP", ""), help="Optional SSH jump host fallback")
    ap.add_argument("--ssh-local-port", type=int, default=28091)
    return ap.parse_args()


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    sys.stderr.write(f"[{ts}] [aigc-ui-proxy] {msg}\n")
    sys.stderr.flush()


def configure_sock(sock: socket.socket | None) -> None:
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
        if hasattr(socket, "TCP_KEEPINTVL"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
        if hasattr(socket, "TCP_KEEPCNT"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)


class ClientUiProxy:
    def __init__(self, cfg: argparse.Namespace) -> None:
        if not cfg.remote_host and not cfg.tailscale_host:
            raise SystemExit("Error: provide --remote-host <IP> (or AIGC_REMOTE_HOST).")
        self.cfg = cfg
        self.active_tasks: set[asyncio.Task[Any]] = set()
        self.route_table: list[dict[str, Any]] = []
        self.active_route_id: str = ""
        self.candidate_streak: tuple[str, int] = ("", 0)
        self.et_fail_streak: int = 0
        self.last_heal_ts: float = 0.0
        self.ssh_proc: asyncio.subprocess.Process | None = None
        self.mem_asset_cache: dict[str, tuple[bytes, str]] = {}
        uid_dir = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/aigc-ui-{os.getuid()}")
        self.state_file = uid_dir / "aigroupchat-ui-proxy.json"
        self.targets_file = pathlib.Path.home() / ".config" / "aigroupchat-mesh-targets"
        self.asset_cache_dir = pathlib.Path.home() / ".cache" / "aigroupchat-ui-assets"

    def track(self, coro: Any) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self.active_tasks.add(t)
        t.add_done_callback(self.active_tasks.discard)
        return t

    def read_custom_mesh_targets(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.targets_file.is_file():
            return out
        try:
            for idx, raw in enumerate(self.targets_file.read_text(encoding="utf-8").splitlines()):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                label, addr = (f"mesh-plugin-{idx + 1}", line)
                if "=" in line:
                    label, addr = [x.strip() for x in line.split("=", 1)]
                if ":" in addr:
                    h, p_str = addr.rsplit(":", 1)
                    port = int(p_str)
                else:
                    h, port = addr, self.cfg.remote_port
                if h:
                    out.append({"id": label or "mesh-plugin", "host": h, "port": port, "via_socks5": None, "timeout": 1.8})
        except Exception:
            pass
        return out

    async def open_route_stream(self, route: dict[str, Any], timeout: float) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        socks_port = route.get("via_socks5")
        host = str(route["host"])
        port = int(route["port"])
        if not socks_port:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
            configure_sock(writer.get_extra_info("socket"))
            return reader, writer

        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", int(socks_port)), timeout=min(1.0, timeout))
        configure_sock(writer.get_extra_info("socket"))
        try:
            writer.write(b"\x05\x01\x00")
            await asyncio.wait_for(writer.drain(), timeout=1.0)
            if await asyncio.wait_for(reader.readexactly(2), timeout=1.5) != b"\x05\x00":
                raise ConnectionError("SOCKS5 greeting rejected")
            try:
                addr_bytes = b"\x01" + socket.inet_aton(host)
            except OSError:
                hb = host.encode("ascii")
                addr_bytes = b"\x03" + bytes([len(hb)]) + hb
            writer.write(b"\x05\x01\x00" + addr_bytes + struct.pack("!H", port))
            await asyncio.wait_for(writer.drain(), timeout=1.0)
            hdr = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
            if hdr[1] != 0:
                raise ConnectionError(f"SOCKS5 connect code={hdr[1]}")
            atyp = hdr[3]
            if atyp == 1:
                await asyncio.wait_for(reader.readexactly(6), timeout=1.5)
            elif atyp == 3:
                dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=1.5))[0]
                await asyncio.wait_for(reader.readexactly(dlen + 2), timeout=1.5)
            elif atyp == 4:
                await asyncio.wait_for(reader.readexactly(18), timeout=1.5)
            return reader, writer
        except Exception:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            raise

    async def tcp_port_open(self, host: str, port: int, timeout: float = 0.6) -> bool:
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
            w.close()
            with contextlib.suppress(Exception):
                await w.wait_closed()
            return True
        except Exception:
            return False

    async def probe_http_health(self, route: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        timeout = float(route.get("timeout") or 3.0)
        try:
            reader, writer = await self.open_route_stream(route, timeout=timeout)
        except Exception as exc:
            return {**route, "ok": False, "rtt_ms": None, "error": str(exc)}
        try:
            req = f"GET /health HTTP/1.1\r\nHost: {route['host']}:{route['port']}\r\nConnection: close\r\n\r\n".encode("ascii")
            writer.write(req)
            await asyncio.wait_for(writer.drain(), timeout=1.5)
            head = await asyncio.wait_for(reader.read(256), timeout=timeout)
            ok = b" 200 " in head and b"aigroupchat-ui" in head
            rtt_ms = round((time.monotonic() - t0) * 1000.0, 1)
            return {**route, "ok": ok, "rtt_ms": rtt_ms if ok else None}
        except Exception as exc:
            return {**route, "ok": False, "rtt_ms": None, "error": str(exc)}
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def maybe_heal_easytier(self) -> None:
        now = time.monotonic()
        if (now - self.last_heal_ts) < 90.0:
            return
        self.last_heal_ts = now
        self.et_fail_streak = 0
        log("easytier SOCKS5 route stalled; attempting `systemctl --user restart easytier-mesh.service`")
        with contextlib.suppress(Exception):
            proc = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "restart", "easytier-mesh.service",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=6.0)

    async def ensure_ssh_jump(self) -> None:
        if not self.cfg.ssh_jump:
            return
        if self.ssh_proc is not None and self.ssh_proc.returncode is None:
            return
        dst_host = self.cfg.tailscale_host or self.cfg.remote_host
        cmd = [
            "ssh", "-NT",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "BatchMode=yes",
            "-L", f"127.0.0.1:{self.cfg.ssh_local_port}:{dst_host}:{self.cfg.remote_port}",
            self.cfg.ssh_jump,
        ]
        with contextlib.suppress(Exception):
            self.ssh_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )

    async def stop_ssh_jump(self) -> None:
        if self.ssh_proc is not None and self.ssh_proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.ssh_proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.ssh_proc.wait(), timeout=1.5)
        self.ssh_proc = None

    def write_state(self) -> None:
        with contextlib.suppress(Exception):
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "listen_port": self.cfg.listen_port,
                        "active_route": self.active_route_id,
                        "routes": self.route_table,
                        "cached_assets": len(self.mem_asset_cache),
                        "updated_at": time.time(),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, self.state_file)

    async def refresh_routes_once(self) -> None:
        candidates: list[dict[str, Any]] = []
        if self.cfg.remote_host:
            candidates.append({
                "id": "lan-direct",
                "host": self.cfg.remote_host,
                "port": self.cfg.remote_port,
                "via_socks5": None,
                "timeout": 0.9,
            })
            if await self.tcp_port_open("127.0.0.1", self.cfg.socks_port, timeout=0.35):
                candidates.append({
                    "id": "easytier-socks5",
                    "host": self.cfg.remote_host,
                    "port": self.cfg.remote_port,
                    "via_socks5": self.cfg.socks_port,
                    "timeout": 2.5,
                })
        candidates.extend(self.read_custom_mesh_targets())
        if self.cfg.tailscale_host:
            candidates.append({
                "id": "tailscale-direct",
                "host": self.cfg.tailscale_host,
                "port": self.cfg.remote_port,
                "via_socks5": None,
                "timeout": 3.5,
            })

        results = list(await asyncio.gather(*(self.probe_http_health(c) for c in candidates)))
        et_ok = any(r.get("id") == "easytier-socks5" and r.get("ok") for r in results)
        lan_ok = any(r.get("id") == "lan-direct" and r.get("ok") for r in results)
        if et_ok or lan_ok:
            self.et_fail_streak = 0
        elif any(c["id"] == "easytier-socks5" for c in candidates):
            self.et_fail_streak += 1
            if self.et_fail_streak >= 3:
                await self.maybe_heal_easytier()

        healthy = [r for r in results if r.get("ok") and r.get("rtt_ms") is not None]
        if not healthy and self.cfg.ssh_jump:
            await self.ensure_ssh_jump()
            await asyncio.sleep(1.0)
            fb = await self.probe_http_health({
                "id": "ssh-jump",
                "host": "127.0.0.1",
                "port": self.cfg.ssh_local_port,
                "via_socks5": None,
                "timeout": 5.0,
            })
            results.append(fb)
            if fb.get("ok") and fb.get("rtt_ms") is not None:
                healthy.append(fb)

        def tier(rid: str) -> int:
            if rid == "lan-direct":
                return 0
            if rid == "easytier-socks5" or rid.startswith("mesh-"):
                return 1
            if rid == "tailscale-direct":
                return 2
            return 3

        def score(item: dict[str, Any]) -> float:
            return float(item["rtt_ms"]) + (tier(str(item["id"])) * 80.0)

        healthy.sort(key=score)
        prev = self.active_route_id
        prev_entry = next((r for r in healthy if r["id"] == prev), None)
        best_entry = healthy[0] if healthy else None
        chosen = prev

        if best_entry is None:
            chosen = ""
            self.candidate_streak = ("", 0)
        elif prev_entry is None or best_entry["id"] == prev:
            chosen = best_entry["id"]
            self.candidate_streak = ("", 0)
        else:
            better_tier = tier(best_entry["id"]) < tier(prev)
            gain_ms = float(prev_entry["rtt_ms"]) - float(best_entry["rtt_ms"])
            if better_tier and float(best_entry["rtt_ms"]) < 250.0:
                chosen = best_entry["id"]
                self.candidate_streak = ("", 0)
            elif gain_ms >= 200.0:
                cid, cnt = self.candidate_streak
                cnt = (cnt + 1) if cid == best_entry["id"] else 1
                if cnt >= 2:
                    chosen = best_entry["id"]
                    self.candidate_streak = ("", 0)
                else:
                    self.candidate_streak = (best_entry["id"], cnt)
            else:
                self.candidate_streak = ("", 0)

        if chosen and any(r["id"] == chosen for r in healthy):
            healthy.sort(key=lambda r: (0 if r["id"] == chosen else 1, score(r)))

        self.route_table = healthy + [r for r in results if not r.get("ok")]
        if chosen and chosen != prev:
            act_obj = next(r for r in healthy if r["id"] == chosen)
            log(f"active route -> {chosen} ({act_obj['host']}:{act_obj['port']}, rtt={act_obj['rtt_ms']}ms)")
        self.active_route_id = chosen
        self.write_state()

    async def supervisor_loop(self) -> None:
        while True:
            try:
                await self.refresh_routes_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log(f"probe error: {exc}")
            await asyncio.sleep(10.0)

    async def open_best_backend(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        targets = [r for r in self.route_table if r.get("ok")]
        if not targets:
            if self.cfg.remote_host:
                targets.append({"id": "easytier-socks5", "host": self.cfg.remote_host, "port": self.cfg.remote_port, "via_socks5": self.cfg.socks_port, "timeout": 2.5})
                targets.append({"id": "lan-direct", "host": self.cfg.remote_host, "port": self.cfg.remote_port, "via_socks5": None, "timeout": 1.0})
            if self.cfg.tailscale_host:
                targets.append({"id": "tailscale-direct", "host": self.cfg.tailscale_host, "port": self.cfg.remote_port, "via_socks5": None, "timeout": 4.0})
        for item in targets:
            try:
                return await self.open_route_stream(item, timeout=float(item.get("timeout") or 3.5))
            except Exception:
                continue
        return None

    @staticmethod
    def ctype_for_asset(asset_path: str) -> str:
        return "text/css; charset=utf-8" if asset_path.endswith(".css") else "application/javascript; charset=utf-8"

    def load_cached_asset(self, asset_path: str, accept_gzip: bool) -> tuple[bytes, str, bool] | None:
        key = f"{asset_path}:{'gz' if accept_gzip else 'raw'}"
        if key in self.mem_asset_cache:
            body, ctype = self.mem_asset_cache[key]
            return body, ctype, accept_gzip
        self.asset_cache_dir.mkdir(parents=True, exist_ok=True)
        fp = self.asset_cache_dir / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}.bin"
        if fp.is_file():
            with contextlib.suppress(Exception):
                body = fp.read_bytes()
                ctype = self.ctype_for_asset(asset_path)
                self.mem_asset_cache[key] = (body, ctype)
                return body, ctype, accept_gzip
        return None

    def save_cached_asset(self, asset_path: str, is_gzip: bool, body: bytes) -> None:
        if not body or len(body) > 4 * 1024 * 1024:
            return
        key = f"{asset_path}:{'gz' if is_gzip else 'raw'}"
        if len(self.mem_asset_cache) > 96:
            self.mem_asset_cache.clear()
        self.mem_asset_cache[key] = (body, self.ctype_for_asset(asset_path))
        with contextlib.suppress(Exception):
            self.asset_cache_dir.mkdir(parents=True, exist_ok=True)
            fp = self.asset_cache_dir / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}.bin"
            tmp = fp.with_suffix(".tmp")
            tmp.write_bytes(body)
            os.replace(tmp, fp)

    async def try_serve_immutable_asset(self, initial_bytes: bytes, client_writer: asyncio.StreamWriter) -> bool:
        if b"\r\n\r\n" not in initial_bytes:
            return False
        hdr_block, rest = initial_bytes.split(b"\r\n\r\n", 1)
        if rest:
            return False
        head_text = hdr_block.decode("latin-1", errors="ignore")
        m = IMMUTABLE_ASSET_RE.match(head_text + "\r\n")
        if not m:
            return False
        asset_path = m.group(1)
        accept_gzip = "gzip" in head_text.lower()
        cached = self.load_cached_asset(asset_path, accept_gzip)
        if cached is not None:
            body, ctype, is_gz = cached
            hdrs = [
                "HTTP/1.1 200 OK",
                f"Content-Type: {ctype}",
                f"Content-Length: {len(body)}",
                "Cache-Control: public, max-age=31536000, immutable",
                "X-AIGC-Local-Cache: HIT",
                "Connection: close",
            ]
            if is_gz:
                hdrs.extend(["Content-Encoding: gzip", "Vary: Accept-Encoding"])
            client_writer.write(("\r\n".join(hdrs) + "\r\n\r\n").encode("ascii") + body)
            await client_writer.drain()
            return True

        backend = await self.open_best_backend()
        if backend is None:
            return False
        be_reader, be_writer = backend
        try:
            enc_line = "Accept-Encoding: gzip\r\n" if accept_gzip else ""
            req = f"GET {asset_path} HTTP/1.1\r\nHost: 127.0.0.1:{self.cfg.listen_port}\r\n{enc_line}Connection: close\r\n\r\n".encode("ascii")
            be_writer.write(req)
            await be_writer.drain()
            chunks: list[bytes] = []
            while True:
                ch = await asyncio.wait_for(be_reader.read(65536), timeout=15.0)
                if not ch:
                    break
                chunks.append(ch)
            full = b"".join(chunks)
            if b"\r\n\r\n" in full:
                rhdr, rbody = full.split(b"\r\n\r\n", 1)
                rhdr_text = rhdr.decode("latin-1", errors="ignore")
                if rhdr_text.startswith("HTTP/1.1 200 ") and "transfer-encoding: chunked" not in rhdr_text.lower():
                    self.save_cached_asset(asset_path, "content-encoding: gzip" in rhdr_text.lower(), rbody)
            if full:
                client_writer.write(full)
                await client_writer.drain()
                return True
            return False
        except Exception:
            return False
        finally:
            be_writer.close()
            with contextlib.suppress(Exception):
                await be_writer.wait_closed()

    @staticmethod
    async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()

    async def handle_client(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        configure_sock(client_writer.get_extra_info("socket"))
        first_chunk = b""
        try:
            first_chunk = await asyncio.wait_for(client_reader.read(16384), timeout=3.0)
        except asyncio.TimeoutError:
            first_chunk = b""
        except Exception:
            client_writer.close()
            with contextlib.suppress(Exception):
                await client_writer.wait_closed()
            return

        if first_chunk.startswith(b"GET /assets/"):
            if await self.try_serve_immutable_asset(first_chunk, client_writer):
                client_writer.close()
                with contextlib.suppress(Exception):
                    await client_writer.wait_closed()
                return

        backend = await self.open_best_backend()
        if backend is None:
            client_writer.close()
            with contextlib.suppress(Exception):
                await client_writer.wait_closed()
            return

        be_reader, be_writer = backend
        try:
            if first_chunk:
                be_writer.write(first_chunk)
                await be_writer.drain()
            t1 = self.track(self.pipe(client_reader, be_writer))
            t2 = self.track(self.pipe(be_reader, client_writer))
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            if t2 in done:
                for p in pending:
                    p.cancel()
            else:
                for p in pending:
                    await p
            await asyncio.gather(t1, t2, return_exceptions=True)
        finally:
            for w in (be_writer, client_writer):
                w.close()
                with contextlib.suppress(Exception):
                    await w.wait_closed()

    async def run(self) -> None:
        srv = await asyncio.start_server(
            self.handle_client,
            host=self.cfg.listen_host,
            port=self.cfg.listen_port,
            backlog=256,
            reuse_address=True,
        )
        log(f"listening on http://{self.cfg.listen_host}:{self.cfg.listen_port} -> remote {self.cfg.remote_host}:{self.cfg.remote_port}")
        sup = asyncio.create_task(self.supervisor_loop())
        stop_ev = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop_ev.set)
        await stop_ev.wait()
        sup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sup
        srv.close()
        for t in list(self.active_tasks):
            t.cancel()
        if self.active_tasks:
            await asyncio.gather(*self.active_tasks, return_exceptions=True)
        await self.stop_ssh_jump()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(srv.wait_closed(), timeout=1.0)


if __name__ == "__main__":
    asyncio.run(ClientUiProxy(parse_args()).run())

#!/usr/bin/env python3
"""Local CONNECT proxy that sends Google API hosts to a reachable address.

Clash fake-ip makes oauth2.googleapis.com resolve to 198.18.0.0/15, and that
path resets TLS. Direct connections to a real Google address succeed.
"""

from __future__ import annotations

import select
import socket
import threading

LISTEN = ("127.0.0.1", 8899)
# 2026-10-25: 172.217.160.14 served upload.video.google.com and the token POST died.
# 172.217.194.95 is a current oauth2.googleapis.com address (DoH), cert SAN *.googleapis.com.
GOOGLE_IP = "172.217.194.95"
GOOGLE_HOSTS = {
    "oauth2.googleapis.com",
    "www.googleapis.com",
    "cloudcode-pa.googleapis.com",
    "daily-cloudcode-pa.googleapis.com",
    "generativelanguage.googleapis.com",
    "antigravity.google",
}


def tunnel(left: socket.socket, right: socket.socket) -> None:
    sockets = [left, right]
    try:
        while True:
            readable, _, _ = select.select(sockets, [], [], 60)
            if not readable:
                break
            for sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                other = right if sock is left else left
                other.sendall(data)
    except OSError:
        return
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


def handle(client: socket.socket) -> None:
    try:
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 8192:
            chunk = client.recv(4096)
            if not chunk:
                return
            data += chunk
        line = data.split(b"\r\n", 1)[0].decode("latin1", "replace")
        parts = line.split()
        if len(parts) < 2 or parts[0].upper() != "CONNECT":
            client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            return
        host, _, port_text = parts[1].partition(":")
        port = int(port_text or "443")
        target = GOOGLE_IP if host in GOOGLE_HOSTS else host
        remote = socket.create_connection((target, port), timeout=15)
        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        tunnel(client, remote)
    except Exception:
        try:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        except OSError:
            pass
        try:
            client.close()
        except OSError:
            pass


def main() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(LISTEN)
    server.listen(32)
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()

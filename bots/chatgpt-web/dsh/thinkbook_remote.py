#!/usr/bin/env python3
"""Multiplexed Tailscale/SSH remote executor targeting ThinkBook from Leishen Gateway."""
from __future__ import annotations

import base64
import fnmatch
import json
import os
import pathlib
import subprocess
import threading
import time
from typing import Any

DEFAULT_TARGET = os.environ.get("OPENAB_THINKBOOK_SSH", "ubuntu@100.64.0.11")
DEFAULT_SOCK_DIR = os.environ.get("OPENAB_SSH_CONTROL_DIR", "/tmp/openab-ssh")
MAX_READ = 256 * 1024
MAX_OUTPUT = 64 * 1024

_REMOTE_PY = r"""
import base64, fnmatch, hashlib, json, os, pathlib, re, shutil, subprocess, sys, time

req = json.loads(base64.b64decode(sys.argv[1]).decode('utf-8'))
op = req['op']
MAX_READ = 256 * 1024
MAX_OUTPUT = 64 * 1024
SKIP_DIRS = {'.git', 'node_modules', '__pycache__', '.venv', 'venv', '.cache', '.pytest_cache'}
TEXT_EXT_SKIP = re.compile(r'\.(png|jpe?g|gif|webp|pdf|zip|gz|tgz|xz|bz2|7z|so|o|a|ko|pyc|class|jar|bin|exe|db|sqlite\d?|woff2?|ttf|mp[34]|mov|avi|ico)$', re.I)

def norm_path(raw):
    s = os.path.expanduser(raw or '.')
    return pathlib.Path(s).resolve()

if op == 'list_files':
    g = (req.get('glob') or '**/*').strip()
    lim = min(max(int(req.get('limit') or 200), 1), 1000)
    if not any(c in g for c in '*?['):
        p = norm_path(g)
        if p.is_file():
            print(json.dumps({'files': [str(p)], 'truncated': False}, ensure_ascii=False))
            sys.exit(0)
        base, name_pat, rel_pat, recursive = p, None, None, True
    else:
        parts = pathlib.PurePosixPath(g).parts
        st = []
        ws = len(parts)
        for idx, pt in enumerate(parts):
            if any(c in pt for c in '*?['):
                ws = idx
                break
            st.append(pt)
        base = norm_path(os.path.join(*st) if st else '.')
        wild = parts[ws:]
        tail = '/'.join(wild)
        if tail in ('', '**', '**/*'):
            name_pat, rel_pat, recursive = None, None, True
        elif len(wild) == 1:
            name_pat, rel_pat, recursive = wild[0], None, False
        elif wild[0] == '**' and len(wild) == 2 and '/' not in wild[1]:
            name_pat, rel_pat, recursive = wild[1], None, True
        else:
            name_pat, rel_pat, recursive = None, tail, ('**' in wild)
    files = []
    truncated = False
    if base.is_dir():
        for root_dir, dirs, fnames in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            rpath = pathlib.Path(root_dir)
            for fn in sorted(fnames):
                full = str(rpath / fn)
                rel = os.path.relpath(full, str(base))
                if name_pat and not fnmatch.fnmatch(fn, name_pat):
                    continue
                if rel_pat and not fnmatch.fnmatch(rel, rel_pat):
                    continue
                files.append(full)
                if len(files) > lim:
                    truncated = True
                    break
            if truncated or not recursive:
                break
    print(json.dumps({'files': files[:lim], 'truncated': truncated}, ensure_ascii=False))

elif op == 'read_file':
    p = norm_path(req.get('path'))
    if not p.is_file():
        print(json.dumps({'_http': 403, 'error': 'file not found'}, ensure_ascii=False))
        sys.exit(0)
    size = p.stat().st_size
    start = max(int(req.get('start') or 1), 1)
    end = None if req.get('end') is None else int(req['end'])
    if size > MAX_READ:
        h = hashlib.sha256()
        with p.open('rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
        picked, last, got, truncated = [], 0, 0, False
        with p.open('r', encoding='utf-8', errors='replace') as f:
            for n, line in enumerate(f, 1):
                if n < start:
                    continue
                if end is not None and n > end:
                    break
                if got + len(line) > MAX_READ:
                    truncated = True
                    break
                picked.append(line.rstrip('\n'))
                got += len(line)
                last = n
        if not picked:
            print(json.dumps({'_http': 403, 'error': 'requested line range is empty'}, ensure_ascii=False))
            sys.exit(0)
        print(json.dumps({'path': str(p), 'start': start, 'end': last, 'text': '\n'.join(picked), 'sha256': h.hexdigest(), 'size': size, 'truncated': truncated}, ensure_ascii=False))
    else:
        data = p.read_bytes()
        lines = data.decode('utf-8', errors='replace').splitlines()
        e_idx = len(lines) if end is None else min(end, len(lines))
        print(json.dumps({'path': str(p), 'start': start, 'end': e_idx, 'text': '\n'.join(lines[start-1:e_idx]), 'sha256': hashlib.sha256(data).hexdigest(), 'size': size}, ensure_ascii=False))

elif op == 'search':
    q = req.get('query') or ''
    g = (req.get('glob') or '**/*').strip()
    lim = min(max(int(req.get('limit') or 50), 1), 500)
    g_clean = g.rstrip('/')
    if g_clean.endswith('/**/*'):
        base_str, wild_glob = g_clean[:-5] or '.', None
    elif g_clean.endswith('/**'):
        base_str, wild_glob = g_clean[:-3] or '.', None
    elif not any(c in g_clean for c in '*?['):
        base_str, wild_glob = g_clean, None
    else:
        base_str = g_clean.split('*')[0].rstrip('/') or '.'
        wild_glob = os.path.basename(g_clean)
    base = norm_path(base_str)
    targets = [str(base)] if (base.is_file() or base.is_dir()) else []
    hits = []
    truncated = False
    if targets and shutil.which('rg') and '\n' not in q:
        cmd = ['rg', '-n', '-i', '--no-heading', '-m', str(lim)]
        if wild_glob and any(c in wild_glob for c in '*?['):
            cmd.extend(['-g', wild_glob])
        cmd.extend(['--', q, *targets])
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=12, errors='replace')
        for ln in (proc.stdout or '').splitlines():
            parts = ln.split(':', 2)
            if len(parts) == 3 and parts[1].isdigit():
                hits.append({'path': parts[0], 'line': int(parts[1]), 'text': parts[2][:500]})
            elif len(parts) == 2 and parts[0].isdigit() and base.is_file():
                hits.append({'path': str(base), 'line': int(parts[0]), 'text': parts[1][:500]})
            if len(hits) >= lim:
                truncated = True
                break
        print(json.dumps({'hits': hits, 'truncated': truncated}, ensure_ascii=False))
        sys.exit(0)
    rx = re.compile(q, re.I)
    if base.is_file():
        cand_files = [base]
    elif base.is_dir():
        cand_files = []
        for rd, dirs, fns in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for fn in sorted(fns):
                fp = pathlib.Path(rd) / fn
                if not TEXT_EXT_SKIP.search(fn):
                    cand_files.append(fp)
    else:
        cand_files = []
    for fp in cand_files:
        try:
            if fp.stat().st_size > 2_000_000:
                continue
            txt = fp.read_text(encoding='utf-8', errors='replace')
        except Exception:
            continue
        for n, line in enumerate(txt.splitlines(), 1):
            if rx.search(line):
                hits.append({'path': str(fp), 'line': n, 'text': line[:500]})
                if len(hits) >= lim:
                    print(json.dumps({'hits': hits, 'truncated': True}, ensure_ascii=False))
                    sys.exit(0)
    print(json.dumps({'hits': hits, 'truncated': False}, ensure_ascii=False))

elif op == 'apply_patch':
    p = norm_path(req.get('path'))
    content = req.get('content')
    exp = req.get('expected_sha256')
    old = p.read_bytes() if p.exists() else b''
    actual = hashlib.sha256(old).hexdigest()
    if exp and exp != actual:
        print(json.dumps({'_http': 403, 'error': 'sha256 precondition failed'}, ensure_ascii=False))
        sys.exit(0)
    if not isinstance(content, str) or len(content.encode('utf-8')) > MAX_READ:
        print(json.dumps({'_http': 403, 'error': 'content exceeds write limit'}, ensure_ascii=False))
        sys.exit(0)
    backup = None
    if p.exists():
        bpath = str(p) + f'.gateway-backup-{int(time.time())}'
        shutil.copy2(p, bpath)
        backup = bpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding='utf-8')
    new_sha = hashlib.sha256(p.read_bytes()).hexdigest()
    print(json.dumps({'path': str(p), 'sha256_before': actual, 'sha256_after': new_sha, 'backup': backup, 'host': 'thinkbook'}, ensure_ascii=False))

elif op == 'run':
    cmd = req.get('cmd') or []
    cwd = str(norm_path(req.get('cwd') or '/home/ubuntu/softwares/antigravity-skills'))
    if not os.path.isdir(cwd):
        cwd = '/home/ubuntu'
    to = min(max(int(req.get('timeout') or 30), 1), 300)
    try:
        proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=to, errors='replace')
        print(json.dumps({'exit_code': proc.returncode, 'stdout': (proc.stdout or '')[-MAX_OUTPUT:], 'stderr': (proc.stderr or '')[-MAX_OUTPUT:], 'timeout': False, 'host': 'thinkbook'}, ensure_ascii=False))
    except subprocess.TimeoutExpired as e:
        print(json.dumps({'exit_code': 124, 'stdout': ((e.stdout or b'').decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else (e.stdout or ''))[-MAX_OUTPUT:], 'stderr': 'timeout', 'timeout': True, 'host': 'thinkbook'}, ensure_ascii=False))

elif op == 'fast_cli':
    cli_args = req.get('args') or []
    cwd = str(norm_path(req.get('cwd') or '/home/ubuntu/softwares/antigravity-skills'))
    mjs = '/home/ubuntu/.gemini/config/plugins/agy-fast/dist/mcp-server.mjs'
    node_bin = shutil.which('node') or '/home/ubuntu/.nvm/versions/node/v20.20.0/bin/node'
    if not os.path.isfile(mjs):
        print(json.dumps({'_http': 404, 'error': f'agy-fast not found: {mjs}'}, ensure_ascii=False))
        sys.exit(0)
    proc = subprocess.run([node_bin, mjs, '--cli', *cli_args], cwd=cwd, text=True, capture_output=True, timeout=30, errors='replace')
    print(json.dumps({'exit_code': proc.returncode, 'stdout': (proc.stdout or '')[-MAX_OUTPUT:], 'stderr': (proc.stderr or '')[-MAX_OUTPUT:], 'host': 'thinkbook'}, ensure_ascii=False))
"""


class ThinkBookRemote:
    """Thread-safe persistent SSH ControlMaster client to ThinkBook (0 daemon needed on ThinkBook)."""

    def __init__(self, target: str = DEFAULT_TARGET, sock_dir: str = DEFAULT_SOCK_DIR):
        self.target = target
        self.sock_dir = pathlib.Path(sock_dir)
        self.sock_dir.mkdir(parents=True, exist_ok=True)
        self.control_path = str(self.sock_dir / "cm-%r@%h:%p")
        self._lock = threading.Lock()

    def _ssh_cmd(self, remote_cmd: str) -> list[str]:
        return [
            "ssh",
            "-o", "ControlMaster=auto",
            "-o", "ControlPersist=600",
            "-o", f"ControlPath={self.control_path}",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            self.target,
            remote_cmd,
        ]

    def call_remote(self, payload: dict[str, Any], *, timeout: float = 45.0) -> dict[str, Any]:
        encoded_req = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        encoded_script = base64.b64encode(_REMOTE_PY.encode("utf-8")).decode("ascii")
        cmd_str = f"python3 -c \"import base64; exec(base64.b64decode('{encoded_script}').decode('utf-8'))\" {encoded_req}"
        proc = subprocess.run(
            self._ssh_cmd(cmd_str),
            text=True,
            capture_output=True,
            timeout=timeout,
            errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"thinkbook ssh failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
        out_txt = (proc.stdout or "").strip()
        if not out_txt:
            raise RuntimeError("empty response from thinkbook remote")
        data = json.loads(out_txt.splitlines()[-1])
        if isinstance(data, dict) and data.get("_http"):
            raise PermissionError(data.get("error") or "thinkbook remote error")
        return data

    def list_files(self, glob: str = "**/*", limit: int = 200) -> dict[str, Any]:
        return self.call_remote({"op": "list_files", "glob": glob, "limit": limit}, timeout=35.0)

    def read_file(self, path: str, start: int = 1, end: int | None = None) -> dict[str, Any]:
        return self.call_remote({"op": "read_file", "path": path, "start": start, "end": end}, timeout=35.0)

    def search(self, query: str, glob: str = "**/*", limit: int = 50) -> dict[str, Any]:
        return self.call_remote({"op": "search", "query": query, "glob": glob, "limit": limit}, timeout=35.0)

    def apply_patch(self, path: str, content: str, expected_sha256: str | None = None) -> dict[str, Any]:
        return self.call_remote({"op": "apply_patch", "path": path, "content": content, "expected_sha256": expected_sha256}, timeout=35.0)

    def run_sync(self, cmd: list[str], cwd: str = "/home/ubuntu/softwares/antigravity-skills", timeout: int = 30) -> dict[str, Any]:
        return self.call_remote({"op": "run", "cmd": cmd, "cwd": cwd, "timeout": timeout}, timeout=float(timeout) + 20.0)

    def fast_cli(self, args: list[str], cwd: str = "/home/ubuntu/softwares/antigravity-skills") -> dict[str, Any]:
        return self.call_remote({"op": "fast_cli", "args": args, "cwd": cwd}, timeout=40.0)

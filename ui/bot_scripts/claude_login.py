#!/usr/bin/env python3
"""Claude CLI / API Pool login & verification helper (API Key + isolated OAuth HOME)."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_DIR = SCRIPT_DIR.parent if (SCRIPT_DIR.parent / "pool.py").is_file() else Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat") / "bots/claude"
ROOT_DIR = BOT_DIR.parent.parent
for p in (str(SCRIPT_DIR), str(BOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _claude_bin() -> str:
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def _oauth_cred_path(acct: str) -> Path:
    return BOT_DIR / "homes" / acct / ".claude/.credentials.json"


def _probe_oauth(acct: str) -> tuple[bool, str]:
    cp = _oauth_cred_path(acct)
    if not cp.is_file():
        return False, "missing .credentials.json"
    try:
        doc = json.loads(cp.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"invalid credentials json: {exc}"
    oauth = doc.get("claudeAiOauth") if isinstance(doc, dict) else None
    if not isinstance(oauth, dict) or not str(oauth.get("accessToken") or "").strip():
        return False, "missing claudeAiOauth.accessToken"
    cbin = _claude_bin()
    if Path(cbin).is_file() or shutil.which(cbin):
        home_dir = BOT_DIR / "homes" / acct
        env = dict(os.environ, HOME=str(home_dir), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        try:
            r = subprocess.run([cbin, "auth", "status"], env=env, capture_output=True, text=True, timeout=15)
            out = (r.stdout or r.stderr or "").strip()
            if r.returncode == 0 and ("loggedIn" in out or "authenticated" in out.lower() or "claude.ai" in out.lower() or "true" in out.lower()):
                return True, "oauth_ok"
            if r.returncode == 0:
                return True, out[:120] or "oauth_ok"
            return False, out[:140] or f"claude auth status rc={r.returncode}"
        except Exception as exc:
            return False, f"claude auth status err: {exc}"
    return True, "oauth_token_present"


def probe_entry(acct_obj: dict) -> tuple[bool, str]:
    import pool as P  # type: ignore

    name = str(acct_obj.get("name") or "")
    key = str(acct_obj.get("key") or acct_obj.get("api_key") or "").strip()
    if key:
        return P.probe_account(acct_obj)
    return _probe_oauth(name)


def run_login(acct: str, *, mode: str = "auto", timeout_sec: int = 180) -> int:
    import pool as P  # type: ignore

    cfg = P.load_config()
    acct_obj = P.get_account(acct, cfg)
    if not acct_obj:
        print(f"[{acct}] Error: account not found in bots/claude/config.json", flush=True)
        return 1

    key = str(acct_obj.get("key") or acct_obj.get("api_key") or "").strip()
    if key:
        ok, detail = P.probe_account(acct_obj)
        if ok:
            P.record_ok(acct, cfg)
            print(f"[{acct}] Claude API key verified OK ({detail}).", flush=True)
            return 0
        P.record_error(acct, detail, cfg)
        print(f"[{acct}] Claude API key probe failed: {detail}", flush=True)
        return 1

    ok, detail = _probe_oauth(acct)
    if ok:
        P.record_ok(acct, cfg)
        print(f"[{acct}] Claude OAuth session already valid ({detail}).", flush=True)
        return 0

    if mode == "auto":
        print(
            f"[{acct}] Claude OAuth 尚未登录且无 API Key。请改用「桌面/人工认证」完成 OAuth，"
            "或在添加/导入中填入 API Key 或 .claude/.credentials.json。",
            flush=True,
        )
        return 1

    cbin = _claude_bin()
    if not Path(cbin).is_file() and not shutil.which(cbin):
        print(f"[{acct}] claude CLI not found: {cbin}", flush=True)
        return 1

    home_dir = BOT_DIR / "homes" / acct
    (home_dir / ".claude").mkdir(parents=True, mode=0o700, exist_ok=True)
    env = dict(os.environ, HOME=str(home_dir), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    print(f"[{acct}] Starting isolated `claude auth login` (HOME={home_dir})...", flush=True)
    proc = subprocess.Popen(
        [cbin, "auth", "login"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    deadline = time.time() + max(60, timeout_sec)
    while time.time() < deadline:
        if proc.stdout is not None:
            try:
                line = proc.stdout.readline()
            except Exception:
                line = ""
            if line:
                print(line.rstrip(), flush=True)
        if _oauth_cred_path(acct).is_file():
            ok2, det2 = _probe_oauth(acct)
            if ok2:
                P.record_ok(acct, cfg)
                print(f"[{acct}] Claude OAuth login verified OK ({det2}).", flush=True)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.terminate()
                return 0
        if proc.poll() is not None:
            break
        time.sleep(0.5)

    if proc.poll() is None:
        proc.terminate()
    ok3, det3 = _probe_oauth(acct)
    if ok3:
        P.record_ok(acct, cfg)
        return 0
    print(f"[{acct}] Claude OAuth did not complete: {det3}", flush=True)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Claude pool login & verification")
    ap.add_argument("--acct", required=True)
    ap.add_argument("--mode", default="auto", choices=("auto", "interactive"))
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()
    return run_login(args.acct, mode=args.mode, timeout_sec=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())

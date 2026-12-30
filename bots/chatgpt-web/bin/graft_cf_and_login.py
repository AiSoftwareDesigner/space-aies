#!/usr/bin/env python3
"""Graft cf_clearance from a healthy profile into target, then optional Google/MS login."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PROXY = os.environ.get("CHATGPTWEB_PROXY", "http://127.0.0.1:7890")
ROOT = Path(os.environ.get("CHATGPTWEB_ROOT", "/home/ubuntu/ai-group-chat/chatgptweb"))
CF_NAMES = {
    "cf_clearance",
    "__cf_bm",
    "__cflb",
    "_cfuvid",
}

# Cookies that must never be grafted: they belong to the donor's OpenAI session and
# make chatgpt.com/auth/login_with fail with "We couldn't sign you in".
BLOCK_PREFIXES = ("oai-", "oai_", "__Host-usc_", "usc_", "__Secure-next-auth", "unified_session", "__Host-unified")
BLOCK_EXACT = {"_account", "_account_is_fedramp", "g_state", "oaicom-stable-id", "cf_clearance_x"}


def _is_safe(c: dict) -> bool:
    n = c.get("name") or ""
    if n in BLOCK_EXACT:
        return False
    if any(n.startswith(p) for p in BLOCK_PREFIXES):
        return False
    if "session-token" in n or "access-token" in n or "id-token" in n:
        return False
    return True


def extract_cookies(donor: str) -> list[dict]:
    prof = ROOT / "profiles" / donor
    if not prof.exists():
        raise SystemExit(f"donor profile missing: {prof}")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(prof),
            headless=True,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            ignore_default_args=["--enable-automation"],
        )
        try:
            cookies = ctx.cookies()
        finally:
            ctx.close()
    keep = []
    for c in cookies:
        if c.get("name") in CF_NAMES or "chatgpt.com" in (c.get("domain") or "") or "openai.com" in (
            c.get("domain") or ""
        ):
            if not _is_safe(c):
                continue
            keep.append(c)
    return keep


def probe_with_cookies(cookies: list[dict], headful: bool = True) -> dict:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=not headful,
            channel="chrome" if headful else None,
            proxy={"server": PROXY, "bypass": "127.0.0.1,localhost"},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            ignore_default_args=["--enable-automation"],
        )
        ctx = browser.new_context()
        if cookies:
            ctx.add_cookies(cookies)
        page = ctx.new_page()
        out = {"ok": False}
        try:
            page.goto("https://chatgpt.com/", timeout=90000, wait_until="domcontentloaded")
            out["url"] = page.url
            out["title"] = (page.title() or "")[:120]
            body = page.content()[:500].lower()
            out["challenge"] = ("just a moment" in body) or ("cf-mitigated" in body) or ("attention required" in body)
            out["ok"] = (not out["challenge"]) and ("chatgpt" in (out["title"] or "").lower() or "chatgpt.com" in out["url"])
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
        finally:
            ctx.close()
            browser.close()
        return out


def seed_profile(acct: str, cookies: list[dict], fresh: bool = True) -> Path:
    # write storage_state seed for import-like boot
    state = {"cookies": cookies, "origins": []}
    seed = ROOT / "sessions" / acct
    seed.mkdir(parents=True, exist_ok=True)
    path = seed / "cf_seed_storage_state.json"
    path.write_text(json.dumps(state))
    print(f"seeded {path} cookies={len(cookies)}", flush=True)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--donor", default="acct5")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument("--seed-acct")
    ap.add_argument("--headful", action="store_true", default=True)
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    headful = not args.headless
    os.environ.setdefault("DISPLAY", ":0")

    print(f"extract CF cookies from {args.donor}", flush=True)
    cookies = extract_cookies(args.donor)
    print(f"extracted {len(cookies)} cookies: {[c.get('name') for c in cookies]}", flush=True)
    out = Path("/tmp/cf_graft_cookies.json")
    out.write_text(json.dumps(cookies, indent=2))
    print(f"wrote {out}", flush=True)

    print("probe chatgpt.com with grafted cookies...", flush=True)
    probe = probe_with_cookies(cookies, headful=headful)
    print("PROBE", json.dumps(probe, ensure_ascii=False), flush=True)

    if args.seed_acct:
        seed_profile(args.seed_acct, cookies, fresh=True)

    if args.probe_only:
        return 0 if probe.get("ok") else 2
    return 0 if probe.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())

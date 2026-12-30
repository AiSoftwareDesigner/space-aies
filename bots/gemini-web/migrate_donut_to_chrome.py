#!/usr/bin/env python3
"""Safely migrate Gemini-web accounts from Donut/Wayfern profiles to Patchright + Google Chrome 145.

Design guarantees:
- Never runs two browsers against the same account concurrently.
- Uses DonutLease(acct) to inspect or start Wayfern CDP and extracts cookies (including __Host-/__Secure-)
  + localStorage cleanly, without printing raw secret tokens.
- Closes DonutLease cleanly (piped SIGTERM) BEFORE launching Patchright Chrome 145.
- Archives stale pre-migration profiles/<acct> and obsolete .chrome markers instead of deleting data.
- Verifies https://gemini.google.com/app readiness + signed-in email + cold-restart persistence.
- Preserves geminiweb_donut_profiles/ completely intact as a cold rollback backup.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import time

DIR = "/home/ubuntu/ai-group-chat/bots/gemini-web"
sys.path.insert(0, DIR)

import websocket  # noqa: E402
import donut_runtime  # noqa: E402
import gpool  # noqa: E402
import web  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("gemini_migrate")


def _cdp_extract(port: int, acct: str, wait_ls_sec: float = 8.0) -> tuple[list[dict], dict[str, dict[str, str]]]:
    tabs = donut_runtime.list_tabs(port)
    ver = donut_runtime.cdp_ready(port, timeout=3.0) or {}
    ws_url = None
    for t in tabs:
        if t.get("type") == "page" and "gemini.google" in (t.get("url") or ""):
            ws_url = t.get("webSocketDebuggerUrl")
            break
    if not ws_url:
        for t in tabs:
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                ws_url = t["webSocketDebuggerUrl"]
                break
    if not ws_url:
        ws_url = ver.get("webSocketDebuggerUrl")
    if not ws_url:
        raise RuntimeError(f"no CDP websocket url on port {port} for {acct}")

    ws = websocket.create_connection(ws_url, timeout=15)
    seq = [0]

    def call(method: str, params: dict | None = None):
        seq[0] += 1
        mid = seq[0]
        ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            raw = json.loads(ws.recv())
            if raw.get("id") == mid:
                if "error" in raw:
                    raise RuntimeError(f"{method} error: {raw['error']}")
                return raw.get("result") or {}
        raise TimeoutError(f"{method} timeout")

    try:
        try:
            res = call("Network.getAllCookies")
            cookies = res.get("cookies") or []
        except Exception:
            res = call("Storage.getCookies")
            cookies = res.get("cookies") or []

        ls_data: dict[str, dict[str, str]] = {}
        try:
            call("DOMStorage.enable")
            t_ls = time.monotonic()
            while True:
                for origin in ("https://gemini.google.com", "https://accounts.google.com"):
                    try:
                        items = call(
                            "DOMStorage.getDOMStorageItems",
                            {"storageId": {"securityOrigin": origin, "isLocalStorage": True}},
                        ).get("entries") or []
                        if items:
                            ls_data[origin] = {str(k): str(v) for k, v in items if k is not None}
                    except Exception:
                        pass
                if ls_data.get("https://gemini.google.com") or (time.monotonic() - t_ls) >= wait_ls_sec:
                    break
                time.sleep(1.0)
        except Exception as e:
            log.warning("DOMStorage extract skipped acct=%s: %s", acct, e)
        return cookies, ls_data
    finally:
        ws.close()


def _normalize_cookies_for_pw(raw_cookies: list[dict]) -> list[dict]:
    now = time.time()
    out: list[dict] = []
    for c in raw_cookies:
        name = c.get("name") or ""
        val = c.get("value")
        domain = c.get("domain") or ""
        path = c.get("path") or "/"
        if not name or val is None or not domain:
            continue
        exp = c.get("expires")
        is_session = bool(c.get("session")) or exp is None or float(exp) <= 0
        if not is_session and float(exp) < now:
            continue
        ss = str(c.get("sameSite") or "Lax").capitalize()
        if ss not in ("Strict", "Lax", "None"):
            ss = "Lax"
        secure = bool(c.get("secure"))
        if ss == "None" and not secure:
            ss = "Lax"

        item: dict = {
            "name": name,
            "value": val,
            "httpOnly": bool(c.get("httpOnly")),
            "secure": secure,
            "sameSite": ss,
        }
        if name.startswith("__Host-") or not domain.startswith("."):
            host = domain.lstrip(".")
            scheme = "https" if (secure or name.startswith("__Host-") or name.startswith("__Secure-")) else "http"
            item["url"] = f"{scheme}://{host}{path}"
            if name.startswith("__Host-"):
                item["secure"] = True
        else:
            item["domain"] = domain
            item["path"] = path

        if not is_session:
            item["expires"] = float(exp)
        out.append(item)
    return out


def _wait_ready_state(g: web.Gemini) -> tuple[str, dict]:
    st, box, snap = g.open(None)
    email = g.email() if (g.page and st == "ok") else ""
    return st, {
        "has_box": box is not None,
        "url": getattr(g.page, "url", "") if g.page else "",
        "email": email,
        "signin": bool((snap or {}).get("signin")),
    }


def migrate_one(
    acct: str,
    target_base: str,
    proxy: str = "http://127.0.0.1:7890",
    clear_existing: bool = False,
    run_ask_canary: bool = False,
) -> dict:
    log.info("=== migrating gemini acct=%s target_base=%s ===", acct, target_base)
    donut_prof = os.path.join(donut_runtime.DONUT_PROFILES, acct, "profile")
    if not os.path.isdir(donut_prof):
        raise RuntimeError(f"missing Donut profile dir: {donut_prof}")

    os.environ["GEMINIWEB_BROWSER"] = "donut"
    os.environ["GEMINIWEB_PROXY"] = proxy
    os.environ["GEMINIWEB_BACKUP_PROXY"] = proxy

    lease = donut_runtime.DonutLease(acct, log=log)
    try:
        port = lease.start()
        time.sleep(1.5)
        cookies_raw, ls_data = _cdp_extract(port, acct)
    finally:
        lease.close()
        time.sleep(1.5)

    google_cookies = sum(1 for c in cookies_raw if "google." in (c.get("domain") or ""))
    has_sid = any(c.get("name") in ("__Secure-1PSID", "SID") for c in cookies_raw)
    log.info(
        "extracted acct=%s total_cookies=%d google_cookies=%d has_sid=%s ls_counts=%s",
        acct, len(cookies_raw), google_cookies, has_sid, {k: len(v) for k, v in ls_data.items()},
    )

    os.environ["GEMINIWEB_BROWSER"] = "patchright"
    os.environ["GEMINIWEB_PROFILES_DIR"] = target_base
    os.environ["GEMINIWEB_MODE"] = "xvfb"
    os.environ["GEMINIWEB_PROXY"] = proxy
    os.environ["GEMINIWEB_BACKUP_PROXY"] = proxy

    target_dir = os.path.join(target_base, acct)
    if clear_existing and os.path.exists(target_dir):
        bak_dir = target_dir + ".bak-pre-patchright-20261207"
        if os.path.exists(bak_dir):
            shutil.rmtree(bak_dir, ignore_errors=True)
        shutil.move(target_dir, bak_dir)
        log.info("archived old profile %s -> %s", target_dir, bak_dir)

    chrome_mark = os.path.join(target_base, acct + ".chrome")
    if os.path.exists(chrome_mark):
        shutil.move(chrome_mark, chrome_mark + ".bak-pre-patchright-20261207")

    pw_cookies = _normalize_cookies_for_pw(cookies_raw)

    g = web.Gemini(acct, mode="xvfb", log=log).start()
    try:
        injected = 0
        try:
            g.ctx.add_cookies(pw_cookies)
            injected = len(pw_cookies)
        except Exception as bulk_err:
            log.warning("bulk add_cookies fallback (%s), trying individually", bulk_err)
            for ck in pw_cookies:
                try:
                    g.ctx.add_cookies([ck])
                    injected += 1
                except Exception as e1:
                    log.debug("skip cookie %s (%s): %s", ck.get("name"), ck.get("domain") or ck.get("url"), e1)

        if ls_data.get("https://gemini.google.com"):
            g.page.add_init_script(
                """(entries) => {
                    if (location.origin === 'https://gemini.google.com') {
                        for (const [k, v] of Object.entries(entries)) {
                            try {
                                if (!localStorage.getItem(k)) localStorage.setItem(k, v);
                            } catch (_) {}
                        }
                    }
                }""",
                ls_data["https://gemini.google.com"],
            )

        st1, info1 = _wait_ready_state(g)
        log.info("phase1 (post-inject) acct=%s injected=%d/%d st=%s info=%s",
                 acct, injected, len(pw_cookies), st1, info1)
    finally:
        g.close()

    time.sleep(2.0)

    g2 = web.Gemini(acct, mode="xvfb", log=log).start()
    ask_res = None
    try:
        st2, info2 = _wait_ready_state(g2)
        log.info("phase2 (cold-restart persistent) acct=%s st=%s info=%s", acct, st2, info2)
        if st2 == "ok":
            open(os.path.join(target_base, f"{acct}.mode"), "w", encoding="utf-8").write("xvfb\n")
            if info2.get("email"):
                open(os.path.join(target_base, f"{acct}.email"), "w", encoding="utf-8").write(info2["email"] + "\n")
            if run_ask_canary:
                a_st, a_md, a_conv = g2.ask("请只回复两个字：正常", timeout=60)
                ask_res = {"state": a_st, "reply": (a_md or "")[:120], "conv": a_conv}
                log.info("canary ask acct=%s res=%s", acct, ask_res)
    finally:
        g2.close()

    return {
        "acct": acct,
        "extracted_total": len(cookies_raw),
        "extracted_google": google_cookies,
        "has_sid": has_sid,
        "ls_counts": {k: len(v) for k, v in ls_data.items()},
        "injected": injected,
        "phase1_state": st1,
        "phase1_info": info1,
        "phase2_state": st2,
        "phase2_info": info2,
        "canary_ask": ask_res,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--acct", action="append", help="Account to migrate (repeatable)")
    ap.add_argument("--all-donut", action="store_true", help="Migrate all accounts having geminiweb_donut_profiles/")
    ap.add_argument("--target-base", default=os.path.join(DIR, "profiles"), help="Target profiles base dir")
    ap.add_argument("--proxy", default="http://127.0.0.1:7890", help="Proxy URL for Chrome")
    ap.add_argument("--canary-ask", action="store_true", help="Run a lightweight ask check after cold restart")
    ap.add_argument("--clear-existing", action="store_true", help="Archive existing target acct dir before injecting")
    ap.add_argument("--pace-sec", type=float, default=2.0, help="Seconds to wait between accounts")
    args = ap.parse_args()

    if args.all_donut:
        accts = sorted(
            d for d in os.listdir(donut_runtime.DONUT_PROFILES)
            if os.path.isdir(os.path.join(donut_runtime.DONUT_PROFILES, d, "profile"))
        )
    else:
        accts = args.acct or []
    if not accts:
        raise SystemExit("specify --acct or --all-donut")

    results = []
    for i, acct in enumerate(accts):
        if i > 0 and args.pace_sec > 0:
            time.sleep(args.pace_sec)
        try:
            res = migrate_one(
                acct,
                target_base=args.target_base,
                proxy=args.proxy,
                clear_existing=args.clear_existing,
                run_ask_canary=args.canary_ask,
            )
        except Exception as e:
            log.exception("migrate failed acct=%s", acct)
            res = {"acct": acct, "error": f"{type(e).__name__}: {e}"}
        results.append(res)

    print("=== SUMMARY ===")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

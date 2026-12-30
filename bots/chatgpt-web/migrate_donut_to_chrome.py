#!/usr/bin/env python3
"""Safely migrate ChatGPT-web accounts from Donut/Wayfern profiles to Patchright + Google Chrome 145.

Design guarantees:
- Never runs two browsers against the same account concurrently.
- Extracts plaintext cookies via Wayfern CDP (Network.getAllCookies / Storage.getCookies)
  and localStorage via DOMStorage.getDOMStorageItems — never printing raw secret tokens.
- Stops the account's Donut Wayfern process cleanly BEFORE starting Patchright Chrome.
- Normalizes __Host- cookies properly for Playwright/Patchright add_cookies().
- Optionally copies warmed static HTTP Cache/Code Cache (no auth files) to avoid slow CDN fetches.
- Verifies /api/auth/session + /backend-api/accounts/check + real ChatGPT composer readiness,
  followed by a cold-restart test (close -> reopen with zero re-injection) to prove persistence.
- Preserves chatgptweb_donut_profiles/ completely intact as a cold rollback backup.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import time

DIR = "/home/ubuntu/ai-group-chat/bots/chatgpt-web"
sys.path.insert(0, DIR)

import websocket  # noqa: E402
import donut_runtime  # noqa: E402
import gpool  # noqa: E402
import web  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("migrate")


def _cdp_extract(port: int, acct: str, wait_ls_sec: float = 15.0) -> tuple[list[dict], dict[str, dict[str, str]]]:
    tabs = donut_runtime.list_tabs(port)
    ver = donut_runtime.cdp_ready(port, timeout=3.0) or {}
    ws_url = None
    for t in tabs:
        if t.get("type") == "page" and "chatgpt.com" in (t.get("url") or ""):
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
                for origin in ("https://chatgpt.com", "https://auth.openai.com"):
                    try:
                        items = call(
                            "DOMStorage.getDOMStorageItems",
                            {"storageId": {"securityOrigin": origin, "isLocalStorage": True}},
                        ).get("entries") or []
                        if items:
                            ls_data[origin] = {str(k): str(v) for k, v in items if k is not None}
                    except Exception:
                        pass
                if ls_data.get("https://chatgpt.com") or (time.monotonic() - t_ls) >= wait_ls_sec:
                    break
                time.sleep(1.5)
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


def _detect_auth_backend(page) -> dict:
    try:
        return page.evaluate("""async () => {
            try {
                const s = await fetch('/api/auth/session', {credentials: 'include'}).then(r => r.json());
                const tok = s.accessToken || '';
                let acStatus = null;
                let acErr = null;
                if (tok) {
                    const r2 = await fetch('/backend-api/accounts/check/v4-2023-04-27', {
                        headers: {Authorization: 'Bearer ' + tok}
                    });
                    acStatus = r2.status;
                    if (r2.status >= 400) {
                        acErr = (await r2.text()).slice(0, 180);
                    }
                }
                return {
                    has_tok: !!tok,
                    email: (s.user && s.user.email) || '',
                    plan: (s.account && s.account.planType) || '',
                    ac_status: acStatus,
                    ac_err: acErr,
                };
            } catch (e) {
                return {err: String(e)};
            }
        }""") or {}
    except Exception as e:
        return {"err": str(e)}


def _seed_static_cache(cache_seed_dir: str | None, target_dir: str) -> None:
    if not cache_seed_dir:
        return
    src_def = os.path.join(cache_seed_dir, "Default")
    if not os.path.isdir(src_def):
        src_def = cache_seed_dir
    dst_def = os.path.join(target_dir, "Default")
    os.makedirs(dst_def, mode=0o700, exist_ok=True)
    for sub in ("Cache", "Code Cache"):
        s = os.path.join(src_def, sub)
        d = os.path.join(dst_def, sub)
        if os.path.isdir(s) and not os.path.exists(d):
            shutil.copytree(s, d, dirs_exist_ok=True)
            log.info("seeded static %s -> %s", sub, d)


def _wait_ready_state(g: web.ChatGPT) -> tuple[str, dict]:
    st, box, snap = g.open("https://chatgpt.com/")
    auth = _detect_auth_backend(g.page) if g.page else {}
    return st, {
        "has_box": box is not None,
        "url": getattr(g.page, "url", "") if g.page else "",
        "email": auth.get("email") or "",
        "plan": auth.get("plan") or "",
        "ac_status": auth.get("ac_status"),
        "ac_err": auth.get("ac_err"),
        "signin": bool((snap or {}).get("signin")),
    }


def migrate_one(
    acct: str,
    target_base: str,
    cache_seed_dir: str | None = None,
    run_ask_canary: bool = False,
    clear_existing: bool = False,
) -> dict:
    log.info("=== migrating acct=%s target_base=%s ===", acct, target_base)
    port = donut_runtime.cdp_port(acct)
    was_running = donut_runtime.cdp_ready(port, timeout=1.0) is not None
    if not was_running:
        port = donut_runtime.ensure_donut(acct, log=log)
        time.sleep(2.0)

    cookies_raw, ls_data = _cdp_extract(port, acct)
    oai_count = sum(1 for c in cookies_raw if "chatgpt" in (c.get("domain") or "") or "openai" in (c.get("domain") or ""))
    has_sess = any("__Secure-next-auth.session-token" in (c.get("name") or "") for c in cookies_raw)
    log.info(
        "extracted acct=%s total_cookies=%d oai_cookies=%d has_session_token=%s ls_counts=%s",
        acct, len(cookies_raw), oai_count, has_sess, {k: len(v) for k, v in ls_data.items()},
    )

    # Stop Donut for this account BEFORE starting Chrome (no dual-browser access).
    donut_runtime.stop_donut(acct, log=log)
    time.sleep(2.0)

    os.environ["CHATGPTWEB_BROWSER"] = "patchright"
    os.environ["CHATGPTWEB_PROFILES_DIR"] = target_base
    os.environ["CHATGPTWEB_MODE"] = "xvfb"

    target_dir = os.path.join(target_base, acct)
    if clear_existing and os.path.exists(target_dir):
        shutil.rmtree(target_dir)
    _seed_static_cache(cache_seed_dir, target_dir)

    pw_cookies = _normalize_cookies_for_pw(cookies_raw)

    # Phase 1: launch Patchright + Chrome 145, inject cookies + localStorage, verify auth & online state
    g = web.ChatGPT(acct, mode="xvfb", log=log).start()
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

        if ls_data.get("https://chatgpt.com"):
            g.page.add_init_script(
                """(entries) => {
                    if (location.origin === 'https://chatgpt.com') {
                        for (const [k, v] of Object.entries(entries)) {
                            try {
                                if (!localStorage.getItem(k)) localStorage.setItem(k, v);
                            } catch (_) {}
                        }
                    }
                }""",
                ls_data["https://chatgpt.com"],
            )

        st1, info1 = _wait_ready_state(g)
        log.info("phase1 (post-inject) acct=%s injected=%d/%d st=%s info=%s",
                 acct, injected, len(pw_cookies), st1, info1)
    finally:
        g.close()

    time.sleep(2.0)

    # Phase 2: COLD RESTART without re-injecting anything — proves login survives Chrome exit/relaunch!
    g2 = web.ChatGPT(acct, mode="xvfb", log=log).start()
    ask_res = None
    try:
        st2, info2 = _wait_ready_state(g2)
        log.info("phase2 (cold-restart persistent) acct=%s st=%s info=%s", acct, st2, info2)
        if run_ask_canary and st2 == "ok" and info2.get("ac_status") == 200:
            a_st, a_md, a_conv = g2.ask("请只回复两个字：正常", timeout=60, think=False)
            ask_res = {
                "state": a_st,
                "reply": (a_md or "")[:120],
                "conv": a_conv,
                "model": (g2.last or {}).get("model"),
                "plan": (g2.last or {}).get("plan"),
            }
            log.info("canary ask acct=%s res=%s", acct, ask_res)
    finally:
        g2.close()

    return {
        "acct": acct,
        "extracted_total": len(cookies_raw),
        "extracted_oai": oai_count,
        "has_session_token": has_sess,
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
    ap.add_argument("--all-bound", action="store_true", help="Migrate all enabled accounts bound to chatgpt-web1")
    ap.add_argument("--target-base", required=True, help="Target profiles base dir")
    ap.add_argument("--cache-seed", default=None, help="Warmed Chrome Default cache source dir")
    ap.add_argument("--canary-ask", action="store_true", help="Run a lightweight ask check after cold restart")
    ap.add_argument("--clear-existing", action="store_true", help="Remove existing target acct dir before injecting")
    ap.add_argument("--pace-sec", type=float, default=3.0, help="Seconds to wait between accounts")
    args = ap.parse_args()

    if args.all_bound:
        cfg = gpool.load_config()
        accts = [a["name"] for a in cfg.get("accounts", []) if a.get("enabled", True)]
    else:
        accts = args.acct or []
    if not accts:
        raise SystemExit("specify --acct or --all-bound")

    results = []
    for i, acct in enumerate(accts):
        if i > 0 and args.pace_sec > 0:
            time.sleep(args.pace_sec)
        try:
            res = migrate_one(
                acct,
                target_base=args.target_base,
                cache_seed_dir=args.cache_seed,
                run_ask_canary=args.canary_ask,
                clear_existing=args.clear_existing,
            )
        except Exception as e:
            log.exception("migrate failed acct=%s", acct)
            res = {"acct": acct, "error": f"{type(e).__name__}: {e}"}
        results.append(res)

    print("=== SUMMARY ===")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

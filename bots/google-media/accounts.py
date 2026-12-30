#!/usr/bin/env python3
"""Account pool manager CLI for google-media (Google Flow / Music / Image / Colab / Kaggle / Research)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIR = Path(__file__).resolve().parent
SHARED_DIR = ROOT / "bots" / "shared"
UI_DIR = ROOT / "ui"
for p in (str(DIR), str(SHARED_DIR), str(UI_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import google_sso_vault as gsv  # noqa: E402

CFG_PATH = DIR / "config.json"
ST_PATH = DIR / "state" / "accounts-status.json"


def _load(p: Path, default):
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, type(default)):
                return d
        except Exception:
            pass
    return default


def _save(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def cmd_check(acct: str) -> int:
    cfg = _load(CFG_PATH, {"accounts": []})
    entry = next((a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and a.get("name") == acct), None)
    if entry is None:
        print(f"missing account: {acct}")
        return 1
    email = str(entry.get("email") or "").strip()
    prof_dir = DIR / "profiles" / acct
    ss_path = prof_dir / "storage_state.json"
    if not ss_path.is_file():
        # Fall back to Gmail Master Vault profile if cloned/available
        canon, _ = gsv.canonical_email(email)
        gm_ss = ROOT / "state/email_web_profiles/gmail" / canon.split("@", 1)[0] / "storage_state.json"
        if gm_ss.is_file():
            ss_path = gm_ss
    if not ss_path.is_file():
        print(f"{acct}: missing_storage_state")
        return 3

    pinned = gsv.ensure_live_proxy_for_email(ROOT, email, prefer_us=True, check_connectivity=True)
    port = int((pinned or {}).get("proxy_port") or 7890)

    try:
        from patchright.sync_api import sync_playwright  # type: ignore
    except Exception:
        from playwright.sync_api import sync_playwright
    import google_web_sso as gwsso  # noqa: E402

    try:
        import desktop_login_flow as _dlf
    except Exception:
        _dlf = None
    flow_ok = False
    colab_ok = False
    gdp_ok = False
    kaggle_ok = False
    kaggle_phone_ok = False
    kaggle_banned = False
    kaggle_uname = ""
    detail_parts = []
    env_gmed, is_hl_gmed, xvfb_gmed = gwsso.launch_xvfb_or_env(acct, headful=False)
    for _ek, _ev in env_gmed.items():
        os.environ[_ek] = _ev
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(
                headless=is_hl_gmed,
                executable_path="/opt/google/chrome/chrome",
                env=env_gmed,
                args=(["--headless=new"] if is_hl_gmed else []) + ["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                ignore_default_args=["--enable-automation"],
            )
            ctx = b.new_context(
                storage_state=str(ss_path),
                proxy={"server": f"http://127.0.0.1:{port}", "bypass": "127.0.0.1,localhost"},
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
            p = ctx.new_page()
            p.set_default_timeout(15000)
            p.goto("https://accounts.google.com/ServiceLogin?continue=https://colab.research.google.com/?hl%3Den&passive=true", wait_until="domcontentloaded")
            p.wait_for_timeout(3500)
            cu = p.url or ""
            colab_ok = ("colab.research.google.com" in cu) and ("accounts.google.com" not in cu)

            p.goto("https://flow.google.com/", wait_until="domcontentloaded")
            p.wait_for_timeout(3500)
            fu = p.url or ""
            ftxt = (p.inner_text("body") or "")[:400]
            flow_ok = ("flow.google.com" in fu) and ("/about" not in fu) and any(k in ftxt for k in ("Nano Banana", "Projects", "Projekte", "Create", "erstellen", "Flow"))

            detail_parts.append(f"flow={'ok' if flow_ok else 'out'}")
            detail_parts.append(f"colab={'ok' if colab_ok else 'out'}")

            p.goto("https://me.developers.google.com/benefits", wait_until="domcontentloaded")
            p.wait_for_timeout(2500)
            gtxt = (p.inner_text("body") or "")[:500]
            gdp_ok = ("Sign in" not in gtxt) and ("Anmelden" not in gtxt)
            detail_parts.append(f"gdp={'ok' if gdp_ok else 'out'}")

            try:
                p.goto("https://www.kaggle.com/settings/account", wait_until="domcontentloaded", timeout=18000)
                p.wait_for_timeout(2800)
                ku = p.url or ""
                kt = p.title() or ""
                kb = (p.inner_text("body") or "")[:3000]
                kst = _dlf.evaluate_kaggle_page_state(ku, kt, kb) if _dlf is not None else {"status": "verified" if ("kaggle.com" in ku and "/account/login" not in ku) else "needs_login", "phone_verified": False, "logged_in": "kaggle.com" in ku and "/account/login" not in ku, "banned": False}
                kaggle_banned = bool(kst.get("banned"))
                kaggle_phone_ok = bool(kst.get("phone_verified"))
                kaggle_ok = bool(kst.get("logged_in") and not kaggle_banned)
                detail_parts.append("kaggle=ban" if kaggle_banned else ("kaggle=ok+sms" if kaggle_phone_ok else ("kaggle=ok" if kaggle_ok else "kaggle=out")))
            except Exception:
                detail_parts.append("kaggle=err")

            try:
                if ss_path.parent == prof_dir:
                    ss_fresh = ctx.storage_state()
                    ss_path.write_text(json.dumps(ss_fresh, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            ctx.close()
            b.close()
    except Exception as exc:
        print(f"{acct}: probe_err={str(exc)[:140]}")
        return 1
    finally:
        if xvfb_gmed:
            try:
                xvfb_gmed.terminate()
            except Exception:
                pass

    st = _load(ST_PATH, {"accounts": {}})
    st_accts = st.setdefault("accounts", {})
    summary = " / ".join(detail_parts) + f" (:{port})"
    if flow_ok or colab_ok or kaggle_ok:
        st_accts[acct] = {
            "state": "ok",
            "until": 0,
            "detail": summary,
            "last_ok": int(time.time()),
            "flow_ok": flow_ok,
            "colab_ok": colab_ok,
            "gdp_ok": gdp_ok,
            "kaggle_ok": kaggle_ok,
            "kaggle_phone_verified": kaggle_phone_ok,
            "kaggle_banned": kaggle_banned,
        }
        _save(ST_PATH, st)
        print(f"{acct}: ok | {summary}")
        return 0

    st_accts[acct] = {
        "state": "logged_out",
        "until": int(time.time()) + 3600,
        "detail": summary,
        "flow_ok": flow_ok,
        "colab_ok": colab_ok,
        "gdp_ok": gdp_ok,
        "kaggle_ok": kaggle_ok,
        "kaggle_phone_verified": kaggle_phone_ok,
        "kaggle_banned": kaggle_banned,
    }
    _save(ST_PATH, st)
    print(f"{acct}: logged_out | {summary}")
    return 3


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p_chk = sub.add_parser("check"); p_chk.add_argument("acct")
    p_rst = sub.add_parser("reset"); p_rst.add_argument("acct")
    p_en = sub.add_parser("enable"); p_en.add_argument("acct")
    p_dis = sub.add_parser("disable"); p_dis.add_argument("acct")
    args = ap.parse_args()
    if args.cmd == "status":
        c = _load(CFG_PATH, {"accounts": []})
        st = (_load(ST_PATH, {"accounts": {}}) or {}).get("accounts") or {}
        for a in c.get("accounts") or []:
            nm = a.get("name", "")
            print(f"{nm:24s} {a.get('email','-'):32s} state={(st.get(nm) or {}).get('state','-')}")
        return 0
    if args.cmd == "check":
        return cmd_check(args.acct)
    if args.cmd == "reset":
        st = _load(ST_PATH, {"accounts": {}})
        st.setdefault("accounts", {})[args.acct] = {"state": "ok", "until": 0, "detail": "reset", "last_ok": int(time.time())}
        _save(ST_PATH, st)
        return 0
    if args.cmd in ("enable", "disable"):
        c = _load(CFG_PATH, {"accounts": []})
        for a in c.get("accounts") or []:
            if a.get("name") == args.acct:
                a["enabled"] = (args.cmd == "enable")
        _save(CFG_PATH, c)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

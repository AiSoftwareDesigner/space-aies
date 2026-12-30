#!/usr/bin/env python3
"""Sync Google accounts & v10 plaintext SSO sessions from Master Vault / Gmail / gemini-web into bots/google-web."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GDIR = Path(__file__).resolve().parent
GMDIR = ROOT / "bots" / "gemini-web"
SHARED_DIR = ROOT / "bots" / "shared"
if str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

import google_sso_vault as gsv  # noqa: E402
from cred_lookup import canonical_email  # noqa: E402


def _clone_profile(src: Path, dst: Path, email: str = "") -> bool:
    """Clone compact v10 DBSC bundle (Master Vault or pure-v10 source) or inject plaintext v10 cookies."""
    canon = canonical_email(email)[0] if email else ""
    def _ensure_ss(target: Path) -> None:
        sf = target / "storage_state.json"
        if not sf.is_file():
            cks, _ = gsv.extract_profile_cookies_plaintext(target, domain_filter=gsv.is_google_domain)
            if not cks and canon:
                cks, _ = gsv.load_master_vault_cookies(ROOT, canon)
            if cks:
                sf.write_text(json.dumps({"cookies": cks, "origins": []}, ensure_ascii=False), encoding="utf-8")
                os.chmod(sf, 0o600)

    if canon and gsv.restore_v10_profile_bundle(ROOT, canon, dst, clear_v11_chrome_marker=True, acct_name=dst.name):
        _ensure_ss(dst)
        return True
    if src and src.is_dir() and gsv.profile_is_pure_v10(src) and canon:
        gsv.snapshot_v10_profile_bundle(ROOT, canon, src)
        if gsv.restore_v10_profile_bundle(ROOT, canon, dst, clear_v11_chrome_marker=True, acct_name=dst.name):
            _ensure_ss(dst)
            return True
    cookies: list[dict] = []
    if src and src.is_dir():
        cookies, _ = gsv.extract_profile_cookies_plaintext(src, domain_filter=gsv.is_google_domain)
    if not cookies and email:
        canon, _ = canonical_email(email)
        if canon:
            cookies, _ = gsv.load_master_vault_cookies(ROOT, canon)
            if not cookies:
                gp = gsv.gmail_profile_dir(ROOT, canon)
                cookies, _ = gsv.extract_profile_cookies_plaintext(gp, domain_filter=gsv.is_google_domain)
    if not cookies:
        return False
    pin = gsv.resolve_pinned_proxy(ROOT, email, auto_assign=False) if email else {}
    res = gsv.inject_plaintext_cookies_v10(
        dst,
        cookies,
        proxy_url=str(pin.get("proxy_url") or ""),
        flush_sqlite=(not str(dst).startswith("/tmp")),
        clear_v11_chrome_marker=True,
        acct_name=dst.name,
    )
    return bool(res.get("ok"))


def sync_from_gemini(overwrite_profiles: bool = False) -> dict:
    sys.path.insert(0, str(GDIR))
    import gpool as P

    gm_cfg_p = GMDIR / "config.json"
    if not gm_cfg_p.is_file():
        return {"ok": False, "error": "bots/gemini-web/config.json not found", "added": 0, "cloned_profiles": 0}

    gm_cfg = json.loads(gm_cfg_p.read_text(encoding="utf-8"))
    gm_st = {}
    gm_st_p = GMDIR / "state" / "accounts-status.json"
    if gm_st_p.is_file():
        try:
            gm_st = json.loads(gm_st_p.read_text(encoding="utf-8")).get("accounts") or {}
        except Exception:
            gm_st = {}

    cfg = P.load_config()
    cfg.setdefault("strategy", "balance")
    cfg.setdefault("quota_cooldown_min", 120)
    cfg.setdefault("invalid_cooldown_min", 240)
    existing = {a["name"]: a for a in cfg.get("accounts", []) if isinstance(a, dict) and a.get("name")}
    added = 0
    cloned = 0
    seeded_ok = []

    with P._locked() as st:
        for item in gm_cfg.get("accounts") or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            name = str(item["name"])
            note = str(item.get("note") or "")
            if "deactivated" in note.lower():
                continue
            em = str(item.get("email") or existing.get(name, {}).get("email") or "")
            if name not in existing:
                rec = {
                    "name": name,
                    "email": em,
                    "enabled": bool(item.get("enabled", True)),
                    "note": note,
                }
                pin = gsv.resolve_pinned_proxy(ROOT, em, auto_assign=False) if em else {}
                if pin.get("proxy_port"):
                    rec["proxy_port"] = pin["proxy_port"]
                    if pin.get("proxy_node"):
                        rec["proxy_node"] = pin["proxy_node"]
                cfg["accounts"].append(rec)
                existing[name] = rec
                added += 1
            elif em and not existing[name].get("email"):
                existing[name]["email"] = em

            dst_prof = GDIR / "profiles" / name
            has_dst = gsv.profile_has_valid_google_auth(dst_prof)
            if overwrite_profiles or not has_dst:
                if _clone_profile(GMDIR / "profiles" / name, dst_prof, email=em):
                    cloned += 1
                    has_dst = True

            gm_rec = gm_st.get(name) or {}
            cur_rec = st["accounts"].get(name)
            if (cur_rec is None or not has_dst) and has_dst:
                if gm_rec.get("state") == "ok":
                    st["accounts"][name] = {"state": "ok", "until": 0, "last_ok": gm_rec.get("last_ok") or 0, "detail": "synced v10 SSO"}
                    seeded_ok.append(name)
                elif cur_rec is None:
                    st["accounts"][name] = {"state": str(gm_rec.get("state") or "unknown"), "until": 0, "detail": "synced v10 profile"}

        P.save_config(cfg)
    P.refresh_table(cfg)

    return {"ok": True, "added": added, "cloned_profiles": cloned, "seeded_ok": seeded_ok, "total": len(cfg.get("accounts") or [])}


if __name__ == "__main__":
    over = "--overwrite" in sys.argv[1:]
    print(json.dumps(sync_from_gemini(overwrite_profiles=over), ensure_ascii=False))

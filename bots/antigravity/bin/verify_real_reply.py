#!/usr/bin/env python3
"""Real prompt-and-reply verifier for Antigravity accounts on leishen.

Never infers account health from generic Google OAuth `tokeninfo` HTTP 200.
Instead, for each target account:
1. Optionally pulls latest OAuth ticket from ECS (`pool.pull_auth_from_server`).
2. Runs `agy models` in the account's isolated HOME to discover its exact supported models & tier.
3. Sends a real prompt (`Reply with the exact word PONG and nothing else.`) to supported model(s)
   and requires `status == "SUCCESS"` plus a non-empty text reply before marking healthy.
4. Persists verified capabilities, per-(account, model) quota cooldowns, and `accounts-status.json`.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("OPENAB_HOME") or "/home/ubuntu/ai-group-chat")
AGY = ROOT / "bots" / "antigravity"
if str(AGY) not in sys.path:
    sys.path.insert(0, str(AGY))

import model_policy as MP  # noqa: E402
import pool as AP  # noqa: E402

AGY_BIN = os.environ.get("AGY_BIN", "/home/ubuntu/.local/bin/agy")
PROXY = os.environ.get("BOTS_PROXY") or os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
CAP_FILE = AGY / "state" / "account-capabilities.json"


def infer_tier(avail: list[str], enabled: bool = True) -> str:
    if not enabled:
        return "disabled"
    if len(avail) >= 25:
        return "ultra-27m (claude-5.5 + gemini-4-full)"
    if len(avail) >= 20:
        return "pro-plus-23m (gemini-4-full + claude-4.6)"
    if len(avail) >= 8:
        return "standard-10m"
    return "unauthenticated"


def run_prompt_probe(home_dir: str, model: str, timeout: int = 45) -> dict:
    env = AP.env_for_home(home_dir) if hasattr(AP, "env_for_home") else dict(os.environ)
    env = dict(env, HOME=home_dir, HTTPS_PROXY=PROXY, HTTP_PROXY=PROXY, http_proxy=PROXY, https_proxy=PROXY)
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    env.pop("GNOME_KEYRING_CONTROL", None)
    run_dir = os.path.join(home_dir, ".run")
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    env["XDG_RUNTIME_DIR"] = run_dir

    t0 = time.time()
    try:
        r = subprocess.run(
            [
                AGY_BIN,
                "-p",
                "Reply with the exact word PONG and nothing else.",
                "--model",
                model,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--dangerously-skip-permissions",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "latency_s": round(time.time() - t0, 2), "reply": "", "error": f"timeout ({timeout}s)"}
    except Exception as exc:
        return {"ok": False, "latency_s": round(time.time() - t0, 2), "reply": "", "error": repr(exc)}

    dt = round(time.time() - t0, 2)
    reply = MP.delivered_text(r.stdout or "")
    if r.returncode == 0 and reply:
        return {"ok": True, "latency_s": dt, "reply": reply[:80], "error": ""}

    err_blob = ((r.stderr or "").strip() + " " + (r.stdout or "").strip()).strip()
    err_line = " ".join(err_blob.split())[:220]
    return {"ok": False, "latency_s": dt, "reply": reply[:80], "error": err_line or f"rc={r.returncode}"}


def verify_account(acct: str, c: dict | None = None, pull_ecs: bool = True, quick: bool = False) -> dict:
    """Verify `acct` by discovering its models and sending real prompt(s).

    If `quick=True`, stops as soon as the first model in `acct`'s ladder replies with text.
    If `quick=False`, tests every candidate family in `acct`'s ladder for a complete capability map.
    """
    c = c or AP.load_config()
    a = AP.account(c, acct) or {}
    enabled = bool(a.get("enabled", True))
    acct_email = AP.email(acct, c) or a.get("email") or "-"
    now = time.time()

    if not enabled:
        return {
            "acct": acct,
            "email": acct_email,
            "enabled": False,
            "tier": "disabled",
            "available_models": [],
            "working_models": [],
            "tested_models": {},
        }

    if pull_ecs:
        try:
            AP.pull_auth_from_server(acct, detailed=True)
        except Exception:
            pass

    home_dir = AP.home(acct, c)
    env = AP.env_for(acct, dict(os.environ, HTTPS_PROXY=PROXY, HTTP_PROXY=PROXY), c)
    avail: list[str] = []
    models_err = ""
    try:
        rm = subprocess.run(
            [AGY_BIN, "models"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if rm.returncode == 0:
            avail = [ln.split("\t")[0].strip() for ln in (rm.stdout or "").splitlines() if "\t" in ln]
        else:
            models_err = " ".join(((rm.stderr or "") + " " + (rm.stdout or "")).split())[:200]
    except Exception as exc:
        models_err = repr(exc)

    tier = infer_tier(avail, enabled=True)
    candidates = [m for m in MP.MODEL_PREFERENCE if m in set(avail)]
    tested: dict[str, dict] = {}
    working: list[str] = []
    account_ineligible = False
    tos_banned = False
    subscription_required = False
    perm_err = ""

    for m in candidates:
        res = run_prompt_probe(home_dir, m)
        tested[m] = res
        if res["ok"]:
            working.append(m)
            MP.note_primary_ok(acct, model=m)
            if quick:
                break
        else:
            err_raw = res["error"]
            err_l = err_raw.lower()
            perm = AP.permanent_block_reason(err_raw)
            if perm == "tos_violation":
                tos_banned = True
                perm_err = err_raw
                break
            if perm == "subscription_required":
                subscription_required = True
                perm_err = err_raw
                break
            if ("not eligible for antigravity" in err_l
                    or "not eligible for gemini code assist" in err_l
                    or "not currently available in your location" in err_l):
                account_ineligible = True
                perm_err = err_raw
                break
            if MP.explicit_quota_exhausted(err_raw) or "quota" in err_l:
                MP.note_quota(acct, err_raw, c=c, model=m)

    # Persist capabilities
    def _save_cap(doc: dict):
        accts = doc.setdefault("accounts", {})
        accts[acct] = {
            "email": acct_email,
            "enabled": True,
            "tier": tier,
            "available_models": avail,
            "verified_working_models": working,
            "account_ineligible": account_ineligible,
            "tos_banned": tos_banned,
            "subscription_required": subscription_required,
            "tested_models": tested,
            "models_err": models_err,
            "verified_at": time.time(),
        }
        doc["updated_at"] = time.time()

    MP._mutate(_save_cap, str(CAP_FILE))

    # Persist accurate account status without allowing false ECS OAuth override
    with AP.locked() as st:
        s = st["accounts"].setdefault(acct, {})
        ts_now = time.time()
        if working:
            s.update(
                state="ok",
                until=0,
                last_ok=ts_now,
                detail=f"real-pong verified ({len(working)}/{len(tested)} ok; top={working[0]}; tier={tier})"[:200],
            )
            s.pop("marked_dead_reason", None)
        elif tos_banned:
            s.update(
                state="invalid",
                until=ts_now + 30 * 86400,
                last_error=ts_now,
                marked_dead_reason="tos_violation",
                detail=f"DEAD tos_violation: {perm_err}"[:200],
            )
            AP._drop_thread_pins(st, acct)
        elif subscription_required:
            s.update(
                state="invalid",
                until=ts_now + 7 * 86400,
                last_error=ts_now,
                marked_dead_reason="subscription_required",
                detail=f"DEAD subscription_required: {perm_err}"[:200],
            )
            AP._drop_thread_pins(st, acct)
        elif account_ineligible:
            s.update(
                state="invalid",
                until=ts_now + 86400,
                last_error=ts_now,
                detail=f"real-test ineligible: {perm_err}"[:200],
            )
            AP._drop_thread_pins(st, acct)
        elif not avail:
            s.update(
                state="invalid",
                until=ts_now + 6 * 3600,
                last_error=ts_now,
                detail=f"real-test no-antigravity-models: {models_err or 'sign-in required'}"[:200],
            )
            AP._drop_thread_pins(st, acct)
        else:
            errs = " | ".join(v.get("error", "") for v in tested.values())
            st_kind = "quota" if "quota" in errs.lower() else "invalid"
            s.update(
                state=st_kind,
                until=ts_now + 6 * 3600,
                last_error=ts_now,
                detail=f"real-test {st_kind}: {errs}"[:200],
            )
            AP._drop_thread_pins(st, acct)
        st["table"] = AP.rows(c, st, ts_now)
        st["table_at"] = ts_now

    return {
        "acct": acct,
        "email": acct_email,
        "enabled": True,
        "tier": tier,
        "available_models_count": len(avail),
        "working_models": working,
        "account_ineligible": account_ineligible,
        "tos_banned": tos_banned,
        "subscription_required": subscription_required,
        "tested_models": tested,
        "models_err": models_err,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify Antigravity accounts via real prompt round-trip.")
    ap.add_argument("accounts", nargs="*", help="Account names (default: all enabled accounts)")
    ap.add_argument("--quick", action="store_true", help="Stop at first working model per account")
    ap.add_argument("--no-pull", action="store_true", help="Skip ECS token pull before probing")
    args = ap.parse_args()

    c = AP.load_config()
    targets = args.accounts or [a["name"] for a in c["accounts"] if a.get("enabled", True)]
    out = []
    for name in targets:
        res = verify_account(name, c=c, pull_ecs=not args.no_pull, quick=args.quick)
        out.append(res)
        print(json.dumps(res, ensure_ascii=False), flush=True)
    return 0 if any(r.get("working_models") for r in out) else 1


if __name__ == "__main__":
    raise SystemExit(main())

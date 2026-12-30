#!/usr/bin/env python3
"""Periodic non-disruptive health checker for ChatGPT Web & Gemini Web account pools.

- Skips any account currently holding <acct>.lock or <acct>.turn.lock (Slack or active MCP turn).
- Probes via real web driver (bots/chatgpt-web or bots/gemini-web with GEMINIWEB_BROWSER=playwright).
- Updates state/accounts-status.json cleanly without corrupting Slack assignments.
- Clears stale mcp-bridge cooldowns when probe passes with state='ok'.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import importlib.util
import json
import os
import pathlib
import sys
import time

REPO = pathlib.Path("/home/ubuntu/ai-group-chat")
PROXY = os.environ.get("BOTS_PROXY") or "http://127.0.0.1:7890"


def _load_mod(path: pathlib.Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _is_locked(prof_dir: pathlib.Path, acct: str) -> bool:
    acct_dir = prof_dir / acct
    for lp in (prof_dir / f"{acct}.lock", prof_dir / f"{acct}.turn.lock", acct_dir / ".agui_login.lock"):
        if not lp.exists():
            continue
        try:
            with open(lp, "r+", encoding="utf-8") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
        except BlockingIOError:
            return True
        except OSError:
            continue
    slock = acct_dir / "SingletonLock"
    if slock.is_symlink():
        try:
            import re as _re
            m = _re.search(r"-(\d+)$", os.readlink(slock))
            if m and os.path.exists(f"/proc/{m.group(1)}"):
                pid_c = int(m.group(1))
                cmd_b = pathlib.Path(f"/proc/{pid_c}/cmdline").read_bytes()
                if f"--user-data-dir={acct_dir.resolve()}".encode() in cmd_b or f"--user-data-dir={acct_dir}".encode() in cmd_b:
                    env_parts = set(pathlib.Path(f"/proc/{pid_c}/environ").read_bytes().split(b"\x00"))
                    if b"DISPLAY=:98" in env_parts or b"DISPLAY=:0" in env_parts or (b"--remote-debugging-port=" in cmd_b and b"--headless" not in cmd_b):
                        return True
        except OSError:
            pass
    return False


_PROVIDER_CFG = {
    "chatgpt": ("chatgpt-web", "state"),
    "gemini": ("gemini-web", "state-gemini"),
    "deepseek": ("deepseek-web", "state-deepseek"),
    "google": ("google-web", "state-google"),
}


def _has_profile(provider: str, bot_dir: pathlib.Path, acct: str) -> bool:
    pdir = bot_dir / "profiles" / acct
    if not pdir.is_dir():
        return False
    if provider in ("gemini", "google"):
        return (
            (pdir / "Default" / "Cookies").is_file()
            or (pdir / "Cookies").is_file()
            or (pdir / "storage_state.json").is_file()
            or (bot_dir / "sessions" / f"{acct}.json").is_file()
        )
    return True


def _bridge_cooldown_path(provider: str) -> pathlib.Path:
    sdir = (_PROVIDER_CFG.get(provider) or ("", "state"))[1]
    return REPO / "mcp-bridge" / sdir / "cooldowns.json"


def _load_bridge_cooldowns(provider: str) -> dict:
    cd_path = _bridge_cooldown_path(provider)
    if not cd_path.exists():
        return {}
    try:
        data = json.loads(cd_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _clear_bridge_cooldown(provider: str, acct: str) -> None:
    cd_path = _bridge_cooldown_path(provider)
    if not cd_path.exists():
        return
    try:
        cd_path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(cd_path) + ".lock", "w", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = _load_bridge_cooldowns(provider)
            if acct in data:
                data.pop(acct, None)
                tmp = cd_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(cd_path)
    except Exception:
        pass


def _write_bridge_cooldown(provider: str, acct: str, state: str, detail: str = "", mins: float = 360.0) -> None:
    cd_path = _bridge_cooldown_path(provider)
    now_wall = time.time()
    try:
        cd_path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(cd_path) + ".lock", "w", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            data = _load_bridge_cooldowns(provider)
            data[acct] = {
                "state": str(state),
                "until": now_wall + float(mins) * 60.0,
                "detail": str(detail or "")[:240],
                "at": now_wall,
            }
            tmp = cd_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(cd_path)
    except Exception:
        pass


def _update_status_clean(gpool, cfg: dict, acct: str, st: str, detail: str = "") -> None:
    now = time.time()
    with gpool._locked() as status_doc:
        rec = status_doc["accounts"].setdefault(acct, {})
        if st == "ok":
            rec.update(state="ok", until=0, last_ok=now, detail="")
        elif st in gpool.BAD:
            verdict = gpool.BAD[st]
            if verdict == "quota":
                mins = cfg.get("quota_cooldown_min", 180)
            elif verdict == "cf_wall":
                mins = cfg.get("cf_wall_cooldown_min", cfg.get("cf_cooldown_min", 5))
            else:
                mins = cfg.get("invalid_cooldown_min", 360)
            rec.update(
                state=verdict,
                until=now + mins * 60,
                last_error=now,
                detail=f"{st} {detail}".strip()[:200],
            )
        else:
            rec["last_error"] = now
            if rec.get("state") in ("", "ok", "unknown", None):
                rec["detail"] = f"transient {st} {detail}".strip()[:200]
        status_doc["table"] = gpool.rows(cfg, status_doc, now)
        status_doc["table_at"] = now


def _should_probe_due(
    acct_cfg: dict,
    acct_st: dict,
    now: float,
    force_all: bool,
    *,
    skip_ok: bool = False,
    bridge_cd: dict | None = None,
) -> tuple[bool, str]:
    if force_all:
        return True, "forced"
    note = str(acct_cfg.get("note") or "").lower()
    if "deactivated" in note:
        return False, "deactivated_note"
    state = acct_st.get("state", "unknown")
    detail = str(acct_st.get("detail") or "").lower()
    until = float(acct_st.get("until", 0) or 0)
    last_ok = float(acct_st.get("last_ok", 0) or 0)
    last_err = float(acct_st.get("last_error", 0) or 0)

    if until > now:
        return False, "in_cooldown"
    if isinstance(bridge_cd, dict) and bridge_cd:
        b_until = float(bridge_cd.get("until", 0) or 0)
        b_at = float(bridge_cd.get("at") or bridge_cd.get("updated") or 0)
        b_st = str(bridge_cd.get("state") or "").lower()
        superseded = bool(last_ok > 0 and b_at > 0 and last_ok > b_at and state == "ok")
        if not superseded:
            if b_until > now:
                return False, "in_cooldown"
            if b_st in ("logged_out", "token_revoked", "deactivated", "cf_wall", "invalid"):
                state = b_st
                last_err = max(last_err, b_at)

    if "token_revoked" in detail or "deactivated" in detail:
        dead_recheck = float(os.environ.get("WEB_HEALTH_LOGGED_OUT_RECHECK_SEC", "21600"))  # 6h
        if (now - max(last_ok, last_err)) >= dead_recheck:
            return True, "recheck_logged_out"
        return False, "recent_logged_out"
    if state == "cf_wall" or "cf_wall" in detail:
        cf_recheck = float(os.environ.get("WEB_HEALTH_CF_RECHECK_SEC", "300"))  # 5m
        if (now - max(last_ok, last_err)) >= cf_recheck:
            return True, "recheck_cf_wall"
        return False, "recent_cf_wall"
    if state in ("logged_out", "invalid") or "logged_out" in detail:
        dead_recheck = float(os.environ.get("WEB_HEALTH_LOGGED_OUT_RECHECK_SEC", "21600"))  # 6h
        if (now - max(last_ok, last_err)) >= dead_recheck:
            return True, "recheck_logged_out"
        return False, "recent_logged_out"
    if state == "ok":
        if skip_ok:
            return False, "skip_ok"
        stale_sec = float(os.environ.get("WEB_HEALTH_OK_RECHECK_SEC", "21600"))  # 6h
        if stale_sec <= 0:
            return False, "skip_ok"
        if (now - last_ok) >= stale_sec:
            return True, "stale_ok"
        return False, "fresh_ok"
    return True, f"recover_{state}"


def check_provider(
    provider: str,
    *,
    only_accounts: set[str] | None = None,
    force_all: bool = False,
    include_disabled: bool = False,
    skip_ok: bool = False,
    limit: int = 0,
) -> list[dict]:
    bot_dir = REPO / "bots" / _PROVIDER_CFG[provider][0]
    os.environ.setdefault("HTTP_PROXY", PROXY)
    os.environ.setdefault("HTTPS_PROXY", PROXY)
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    gemini_donut_only = False
    if provider == "gemini":
        d_dir = pathlib.Path.home() / ".config/systemd/user/aigroupchat-geminiweb@gemini-web1.service.d"
        gemini_donut_only = (d_dir / "browser-donut.conf").exists() and not (d_dir / "zzz-patchright.conf").exists()
        os.environ["GEMINIWEB_BROWSER"] = "patchright"
        os.environ["GEMINIWEB_MODE"] = "xvfb"
        os.environ.pop("GEMINIWEB_PROXY", None)
        os.environ.setdefault("GEMINIWEB_BACKUP_PROXY", PROXY)
    elif provider == "deepseek":
        os.environ["DEEPSEEKWEB_BROWSER"] = "patchright"
        os.environ["DEEPSEEKWEB_MODE"] = "xvfb"
        os.environ.setdefault("DEEPSEEKWEB_PROXY", PROXY)
        os.environ["DEEPSEEKWEB_USE_CHROME"] = "1"
    elif provider == "google":
        os.environ["GOOGLEWEB_MODE"] = "xvfb"
        os.environ.pop("GOOGLEWEB_PROXY", None)
        os.environ.setdefault("GOOGLEWEB_PROXY_PORTS", "17901,17910,17916,17944,17948,17949,17953,17955,17902,17903,17904,17905,17906,17907,17909,17911,17912,17914")
        os.environ.setdefault("GOOGLEWEB_BACKUP_PROXY", "http://127.0.0.1:17944")
    else:
        os.environ["CHATGPTWEB_BROWSER"] = "patchright"
        os.environ["CHATGPTWEB_MODE"] = "xvfb"
        os.environ.pop("CHATGPTWEB_PROXY", None)
        os.environ.setdefault("CHATGPTWEB_BACKUP_PROXY", "http://127.0.0.1:17916")

    if str(bot_dir) not in sys.path:
        sys.path.insert(0, str(bot_dir))

    # Avoid sys.modules collision if called sequentially for both providers in one process.
    for mod_k in ("gpool", "web"):
        sys.modules.pop(mod_k, None)
    gpool = _load_mod(bot_dir / "gpool.py", f"{provider}_gpool")
    web = _load_mod(bot_dir / "web.py", f"{provider}_web")

    cfg = gpool.load_config()
    st_doc = gpool.read_status()
    bridge_cds = _load_bridge_cooldowns(provider)
    now = time.time()
    results = []
    probed = 0

    for a in cfg.get("accounts", []):
        acct = a.get("name", "")
        if not acct:
            continue
        if only_accounts and acct not in only_accounts:
            continue
        if not include_disabled and not a.get("enabled", True):
            continue
        if provider == "gemini" and gemini_donut_only and (bot_dir / "geminiweb_donut_profiles" / acct / "profile").is_dir():
            results.append({"provider": provider, "account": acct, "status": "skipped_donut_profile"})
            continue
        if not _has_profile(provider, bot_dir, acct):
            results.append({"provider": provider, "account": acct, "status": "missing_profile"})
            continue
        if _is_locked(bot_dir / "profiles", acct):
            results.append({"provider": provider, "account": acct, "status": "skipped_locked"})
            continue

        acct_st = (st_doc.get("accounts") or {}).get(acct, {}) or {}
        due, why = _should_probe_due(
            a,
            acct_st,
            now,
            force_all,
            skip_ok=skip_ok,
            bridge_cd=bridge_cds.get(acct),
        )
        if not due:
            results.append({"provider": provider, "account": acct, "status": f"skipped_{why}"})
            continue
        if limit and probed >= limit:
            break

        probed += 1
        drv = None
        probe_st = "error"
        snap_url = ""
        snap_signin = False
        try:
            cls = web.Gemini if provider == "gemini" else (web.GoogleAI if provider == "google" else (web.DeepSeek if provider == "deepseek" else web.ChatGPT))
            if provider == "gemini":
                # Patchright Chrome 145 prefers xvfb first, falling back to headless
                modes = ("xvfb", "headless")
                mode_file = bot_dir / "profiles" / f"{acct}.mode"
                if mode_file.exists():
                    saved_m = mode_file.read_text(encoding="utf-8").strip()
                    if saved_m in ("xvfb", "headless"):
                        modes = (saved_m,) + tuple(m for m in ("xvfb", "headless") if m != saved_m)
                for m in modes:
                    drv = cls(acct, mode=m)
                    try:
                        drv.start()
                        open_st, _box, snap = drv.open()
                        probe_st = open_st
                        snap_url = (snap or {}).get("url", "")
                        snap_signin = bool((snap or {}).get("signin"))
                    finally:
                        drv.close()
                        drv = None
                    if probe_st == "ok":
                        mode_file.write_text(m + "\n", encoding="utf-8")
                        break
            else:
                drv = cls(acct, mode="xvfb") if provider in ("deepseek", "chatgpt") else cls(acct)
                _use_headful = (provider == "chatgpt" and os.environ.get("WEB_HEALTH_CHATGPT_HEADFUL", "0") == "1")
                drv.start(headful=_use_headful)
                open_st, _box, snap = drv.open()
                if open_st == "logged_out":
                    u_low = ((snap or {}).get("url") or "").lower()
                    if "/auth/login" not in u_low and "auth.openai.com" not in u_low and "accounts.google.com" not in u_low:
                        import time as _time
                        _time.sleep(2)
                        open_st, _box, snap = drv.open()
                # For DeepSeek: if open() passed AND account has an active bridge captcha cooldown, also test a quick send so inline Shumei solver clears it before dropping cooldown
                if provider == "deepseek" and open_st == "ok":
                    cd_file = REPO / "mcp-bridge" / "state-deepseek" / "cooldowns.json"
                    has_cap_cd = False
                    try:
                        if cd_file.is_file():
                            cd_map = json.loads(cd_file.read_text(encoding="utf-8"))
                            has_cap_cd = isinstance(cd_map, dict) and acct in cd_map
                    except Exception:
                        has_cap_cd = False
                    if has_cap_cd:
                        ask_st, _rep, _conv = drv.ask("只回复 OK", think=False, timeout=35)
                        if ask_st != "ok":
                            open_st = ask_st
                probe_st = open_st
                snap_url = (snap or {}).get("url", "")
                snap_signin = bool((snap or {}).get("signin"))
        except Exception as exc:
            err_msg = str(exc).lower()
            if "enospc" in err_msg or "no space left on device" in err_msg:
                probe_st = "infra_error:disk_full"
            else:
                probe_st = f"error:{type(exc).__name__}"
        finally:
            if drv is not None:
                try:
                    drv.close()
                except Exception:
                    pass

        if probe_st == "infra_error:disk_full":
            rec = {"provider": provider, "account": acct, "status": probe_st, "why": why, "url": snap_url}
            results.append(rec)
            print(json.dumps(rec, ensure_ascii=False), flush=True)
            break
        if probe_st == "ok":
            _update_status_clean(gpool, cfg, acct, "ok", "periodic_health_check")
            _clear_bridge_cooldown(provider, acct)
        elif probe_st in gpool.BAD:
            u_low_chk = (snap_url or "").lower()
            hard_auth = (
                "accounts.google.com" in u_low_chk
                or "/auth/login" in u_low_chk
                or "auth.openai.com" in u_low_chk
                or bool(snap_signin)
            )
            if probe_st == "logged_out" and not hard_auth:
                # Never stamp a 4-6h logged_out lock without explicit auth-page or sign-in evidence.
                _update_status_clean(gpool, cfg, acct, "transient_logged_out", "periodic_health_check_unconfirmed")
            elif provider == "google" and probe_st == "unsupported":
                _update_status_clean(gpool, cfg, acct, "transient_unsupported", "periodic_health_check_proxy_region")
                _write_bridge_cooldown(provider, acct, "unsupported", "periodic_health_check:unsupported", mins=5.0)
            else:
                _update_status_clean(gpool, cfg, acct, probe_st, "periodic_health_check")
                verdict = gpool.BAD[probe_st]
                if verdict == "quota":
                    mins = float(cfg.get("quota_cooldown_min", 180))
                elif verdict == "cf_wall":
                    mins = float(cfg.get("cf_wall_cooldown_min", cfg.get("cf_cooldown_min", 5)))
                else:
                    mins = float(cfg.get("invalid_cooldown_min", 360))
                _write_bridge_cooldown(
                    provider,
                    acct,
                    probe_st,
                    f"periodic_health_check:{probe_st}",
                    mins=mins,
                )
        else:
            _update_status_clean(gpool, cfg, acct, probe_st, "periodic_health_check")

        rec = {"provider": provider, "account": acct, "status": probe_st, "why": why, "url": snap_url}
        results.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)

    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=("chatgpt", "gemini", "deepseek", "google", "all"), default="all")
    ap.add_argument("--accounts", default="", help="Comma-separated account names to check")
    ap.add_argument("--all", dest="force_all", action="store_true", help="Probe all profiles regardless of recency")
    ap.add_argument("--include-disabled", action="store_true")
    ap.add_argument("--skip-ok", action="store_true", help="Skip accounts currently in state=ok (unless --all)")
    ap.add_argument("--limit", type=int, default=8, help="Max probes per provider per periodic tick (0=unlimited)")
    ap.add_argument("--summary-file", default="")
    args = ap.parse_args()

    only = {x.strip() for x in args.accounts.split(",") if x.strip()} or None
    providers = list(_PROVIDER_CFG.keys()) if args.provider == "all" else [args.provider]
    # Run each provider in its own subprocess if --provider all? No, separate threads/processes avoid sys.modules collision cleanly!
    all_res = {}
    if len(providers) == 1:
        all_res[providers[0]] = check_provider(
            providers[0],
            only_accounts=only,
            force_all=args.force_all,
            include_disabled=args.include_disabled,
            skip_ok=args.skip_ok,
            limit=args.limit,
        )
    else:
        import subprocess
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            futs = {}
            for p in providers:
                cmd = [sys.executable, __file__, "--provider", p, "--limit", str(args.limit)]
                if args.force_all:
                    cmd.append("--all")
                if args.include_disabled:
                    cmd.append("--include-disabled")
                if args.skip_ok:
                    cmd.append("--skip-ok")
                if args.accounts:
                    cmd.extend(["--accounts", args.accounts])
                futs[p] = ex.submit(subprocess.run, cmd, capture_output=True, text=True)
            for p, fut in futs.items():
                proc = fut.result()
                rows = []
                for line in proc.stdout.splitlines():
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
                all_res[p] = rows
                if proc.stderr.strip():
                    print(f"[{p} stderr] {proc.stderr.strip()[:400]}", file=sys.stderr)

    if args.summary_file:
        pathlib.Path(args.summary_file).write_text(json.dumps(all_res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""ChatGPT app account pool.

  accounts.py status
  accounts.py sync              copy the current desktop login (~/.codex) into the pool
  accounts.py check <acct>      read official usage; quota reached -> cooldown
  accounts.py enable|disable|reset <acct>
  accounts.py reconcile [acct]  clear local false invalid if ECS healthy
  (reset/enable clear stale invalid after reauth seed)
"""
import os
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pool as P


def width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def table(rows, cols, heads):
    w = [max([width(h)] + [width(str(r.get(c, ""))) for r in rows]) for c, h in zip(cols, heads)]

    def line(vals):
        return "  ".join(str(v) + " " * (wi - width(str(v))) for v, wi in zip(vals, w))

    return "\n".join([line(heads)] + [line([r.get(c, "") for c in cols]) for r in rows])


def status():
    cfg = P.load_config()
    # HARD: never trust stale local invalid alone — reconcile vs ECS first
    try:
        P.reconcile_status_with_ecs(caller="accounts.status")
    except Exception as exc:
        print(f"[reconcile] warn: {exc!r}", flush=True)
    rows = P.refresh_table(cfg)
    if not rows:
        print("账号池是空的。桌面登录 ChatGPT 后运行: accounts.py sync")
    else:
        print(table(rows, ["account", "email", "plan", "state", "today", "used", "reset", "last_ok", "detail"],
                    ["账号", "邮箱", "套餐", "状态", "今日轮次", "已用", "额度恢复", "最近成功", "详情"]))
    print("策略:", cfg.get("strategy", "balance"),
          "(额度用尽或登录失效就换下一个可用号；桌面新登录的邮箱，下一条消息自动收进池)")
    print("候选:", ",".join(P.pick("")) or "无")
    print("再登一个号之后运行: python3", os.path.join(P.DIR, "accounts.py"), "sync")


def sync():
    action = P.adopt_current_login()
    print(action or "桌面登录没有变化")
    cfg = P.load_config()
    ident_email = ""
    try:
        ident_email = P.read_login().get("email") or ""
    except (OSError, ValueError, IndexError, KeyError):
        pass
    acct = P.find_email(cfg, ident_email) if ident_email else None
    if acct:
        _check(acct["name"], cfg)
    status()


def _check(name, cfg) -> int:
    acct = P.account(cfg, name)
    if not acct:
        print(f"没有账号 {name}")
        return 1
    # If local looks falsely invalid, reconcile with ECS before live probe
    try:
        st = P.read_status()
        info = (st.get("accounts") or {}).get(name) or {}
        if P.local_looks_false_invalid(info):
            P.reconcile_status_with_ecs(name, caller="accounts.check", force=True)
    except Exception as exc:
        print(f"[reconcile] warn: {exc!r}", flush=True)
    path = os.path.join(P.home(name), "auth.json")
    if not os.path.isfile(path):
        print(f"{name}: 没有登录文件")
        return 1
    try:
        snap = P.usage_snapshot(path)
    except Exception as exc:
        kind = P.record_error(name, str(exc), cfg)
        print(f"{name}: 查询额度失败 [{kind}] {exc}")
        return 1
    with P._locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(name, {})
        info["used_percent"] = snap.get("used_percent")
        reset_at = float(snap.get("reset_at") or 0)
        info["reset_at"] = reset_at
        info["detail"] = ""
        used = snap.get("used_percent")
        quota_hit = (
            snap.get("limit_reached")
            or snap.get("allowed") is False
            or (used is not None and float(used) >= 100)
        )
        if quota_hit:
            info["state"] = "quota"
            fallback = time.time() + cfg.get("quota_cooldown_min", 180) * 60
            info["until"] = reset_at if reset_at > time.time() else fallback
            info["last_error"] = time.time()
            P._drop_thread_pins(st, name)
        else:
            info["state"] = "ok"
            info["until"] = 0
            info["last_ok"] = time.time()
    if snap.get("plan"):
        acct["plan"] = snap["plan"]
        P.save_config(cfg)
    P.refresh_table(cfg)
    used = snap.get("used_percent")
    reached = (
        "额度已用完"
        if snap.get("limit_reached") or snap.get("allowed") is False or (used is not None and float(used) >= 100)
        else "可用"
    )
    print(f"{name}: {acct.get('email')} {snap.get('plan')} 已用 {snap.get('used_percent')}% {reached}")
    return 0 if reached == "可用" else 2


def set_enabled(name, enabled: bool):
    cfg = P.load_config()
    acct = P.account(cfg, name)
    if not acct:
        sys.exit(f"没有账号 {name}")
    acct["enabled"] = enabled
    P.save_config(cfg)
    if not enabled:
        with P._locked_status() as st:
            st.setdefault("accounts", {}).setdefault(name, {})["state"] = "disabled"
    else:
        # Re-enable after reauth: drop stale invalid detail so status is not stuck 🔴
        P.clear_status_after_seed(name, cfg)
        return
    P.refresh_table(cfg)


def reset(name):
    """Clear stale invalid/quota cooldown (e.g. after reauth seed)."""
    cfg = P.load_config()
    if not P.account(cfg, name):
        sys.exit(f"没有账号 {name}")
    P.clear_status_after_seed(name, cfg)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        return status()
    if cmd == "sync":
        return sync()
    if cmd == "reconcile":
        name = argv[1] if len(argv) > 1 else None
        got = P.reconcile_status_with_ecs(name, caller="accounts.reconcile", force=True)
        print("reconcile:", got or "(nothing to do)")
        return status()
    if cmd in ("enable", "disable", "reset", "check"):
        if len(argv) < 2:
            sys.exit(f"用法: accounts.py {cmd} <acct>")
        name = argv[1]
        if cmd == "check":
            return _check(name, P.load_config())
        if cmd == "reset":
            reset(name)
        else:
            set_enabled(name, cmd == "enable")
        return status()
    sys.exit("用法: accounts.py status|sync|check|enable|disable|reset|reconcile")


if __name__ == "__main__":
    main()

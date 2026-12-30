#!/usr/bin/env python3
"""Cursor account pool CLI (status / probe / check / enable / disable / reset / use / add)."""
from __future__ import annotations

import argparse
import os
import sys

DIR = os.path.dirname(os.path.abspath(__file__))
if DIR not in sys.path:
    sys.path.insert(0, DIR)

import pool as P  # type: ignore


def cmd_status() -> int:
    cfg = P.load_config()
    st = P.read_status().get("accounts") or {}
    active = cfg.get("active") or ""
    accts = cfg.get("accounts") or []
    if not accts:
        print("Cursor 账号池为空，可在 UI 点击「新增账号」或导入 WorkosCursorSessionToken / auth.json。")
        return 0
    for a in accts:
        name = str(a.get("name") or "")
        rec = st.get(name) or {}
        mark = "*" if name == active else " "
        has_tok = "Y" if (P.xdg_auth_file(name).is_file() or P.acct_auth_file(name).is_file() or P.meta_file(name).is_file()) else "N"
        print(f"{mark} {name:16s} {str(a.get('email') or '-'):30s} state={rec.get('state', 'ok' if has_tok == 'Y' else 'missing_token'):13s} tok={has_tok} plan={a.get('membership_type', 'free')}")
    cand = P.select_candidate(cfg)
    print(f"当前可用候选: {cand or '无'}")
    return 0


def cmd_check(acct: str) -> int:
    cfg = P.load_config()
    obj = P.get_account(acct, cfg)
    if not obj:
        print(f"错误: 账号 {acct} 不存在", file=sys.stderr)
        return 1
    ok, detail = P.probe_account(obj)
    if ok:
        P.record_ok(acct, detail)
        print(f"check {acct}: 🟢 正常 ({detail})")
        return 0
    P.record_error(acct, detail, cfg)
    print(f"check {acct}: 🔴 失败 ({detail})")
    return 1


def cmd_probe() -> int:
    cfg = P.load_config()
    rc_all = 0
    for a in cfg.get("accounts") or []:
        if isinstance(a, dict) and a.get("enabled", True) and a.get("name"):
            if cmd_check(str(a["name"])) != 0:
                rc_all = 1
    return rc_all


def cmd_toggle(acct: str, enabled: bool) -> int:
    cfg = P.load_config()
    obj = P.get_account(acct, cfg)
    if not obj:
        print(f"错误: 账号 {acct} 不存在", file=sys.stderr)
        return 1
    obj["enabled"] = enabled
    P.save_config(cfg)
    with P._locked_status() as st:
        rec = st.setdefault("accounts", {}).setdefault(acct, {})
        rec["state"] = "ok" if enabled else "disabled"
        rec["until"] = 0
    print(f"已{'启用' if enabled else '禁用'} Cursor 账号 {acct}")
    return 0


def cmd_reset(acct: str) -> int:
    with P._locked_status() as st:
        st.setdefault("accounts", {})[acct] = {"state": "ok", "until": 0, "detail": "manually reset"}
    print(f"已重置 Cursor 账号 {acct} 状态")
    return 0


def cmd_use(acct: str) -> int:
    cfg = P.load_config()
    if not P.get_account(acct, cfg):
        print(f"错误: 账号 {acct} 不存在", file=sys.stderr)
        return 1
    cfg["active"] = acct
    P.save_config(cfg)
    P.sync_xdg_from_account_auth(acct)
    print(f"已切换当前默认 Cursor 账号为 {acct}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    sub.add_parser("probe")
    for c in ("check", "enable", "disable", "reset", "use"):
        p = sub.add_parser(c)
        p.add_argument("acct")
    args = ap.parse_args()
    if not args.cmd or args.cmd == "status":
        return cmd_status()
    if args.cmd == "probe":
        return cmd_probe()
    if args.cmd == "check":
        return cmd_check(args.acct)
    if args.cmd == "enable":
        return cmd_toggle(args.acct, True)
    if args.cmd == "disable":
        return cmd_toggle(args.acct, False)
    if args.cmd == "reset":
        return cmd_reset(args.acct)
    if args.cmd == "use":
        return cmd_use(args.acct)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

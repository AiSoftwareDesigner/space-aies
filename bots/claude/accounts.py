#!/usr/bin/env python3
"""Claude account pool CLI (stdlib only).

  accounts.py status
  accounts.py probe
  accounts.py check <acct>
  accounts.py enable <acct> | disable <acct>
  accounts.py reset <acct>
"""
import argparse
import os
import sys
import unicodedata

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import pool as P


def width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def table(rows, cols, heads):
    w = [max([width(h)] + [width(str(r.get(c, ""))) for r in rows]) for c, h in zip(cols, heads)]
    line = lambda vals: "  ".join(str(v) + " " * (wi - width(str(v))) for v, wi in zip(vals, w))
    return "\n".join([line(heads)] + [line([r.get(c, "") for c in cols]) for r in rows])


def status():
    cfg = P.load_config()
    rows = P.refresh_table(cfg)
    print(table(rows, ["account", "user", "state", "today", "score", "last_ok", "last_error", "detail"],
                ["账号", "持有人", "状态", "今日轮次", "负载分", "最近成功", "最近错误", "详情"]))
    print(f"策略: {cfg.get('strategy', 'balance')} (balance=负载最低优先; sticky=单会话固定)")
    cands = P.candidates(cfg)
    print(f"当前可用候选: {', '.join(cands) if cands else '无'}")


def probe():
    print("正在探活所有 Claude 账号...")
    res = P.probe_all()
    for acct, (ok, detail) in res.items():
        st = "🟢 正常" if ok else "🔴 失败"
        print(f"  {acct}: {st} ({detail})")
    print()
    status()


def check(acct_name):
    cfg = P.load_config()
    acct = P.get_account(acct_name, cfg)
    if not acct:
        print(f"错误: 账号 {acct_name} 不存在")
        sys.exit(1)
    ok, detail = P.probe_account(acct)
    if ok:
        P.record_ok(acct_name, cfg)
        print(f"check {acct_name}: 🟢 成功")
    else:
        P.record_error(acct_name, detail, cfg)
        print(f"check {acct_name}: 🔴 失败 ({detail})")


def enable(acct_name, state=True):
    cfg = P.load_config()
    found = False
    for a in cfg.get("accounts", []):
        if a.get("name") == acct_name:
            a["enabled"] = state
            found = True
            break
    if not found:
        print(f"错误: 账号 {acct_name} 不存在")
        sys.exit(1)
    P.save_config(cfg)
    P.refresh_table(cfg)
    print(f"已{'启用' if state else '禁用'}账号 {acct_name}")


def reset(acct_name):
    cfg = P.load_config()
    with P._locked_status() as st:
        info = st.setdefault("accounts", {}).setdefault(acct_name, {})
        info["until"] = 0
        info["state"] = "ok"
        info["detail"] = "manually reset"
    P.refresh_table(cfg)
    print(f"已重置账号 {acct_name} 状态")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    sub.add_parser("probe")
    chk = sub.add_parser("check"); chk.add_argument("acct")
    en = sub.add_parser("enable"); en.add_argument("acct")
    dis = sub.add_parser("disable"); dis.add_argument("acct")
    rst = sub.add_parser("reset"); rst.add_argument("acct")

    args = ap.parse_args()
    if args.cmd == "status" or not args.cmd:
        status()
    elif args.cmd == "probe":
        probe()
    elif args.cmd == "check":
        check(args.acct)
    elif args.cmd == "enable":
        enable(args.acct, True)
    elif args.cmd == "disable":
        enable(args.acct, False)
    elif args.cmd == "reset":
        reset(args.acct)


if __name__ == "__main__":
    main()

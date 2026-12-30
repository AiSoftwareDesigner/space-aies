#!/usr/bin/env python3
"""grokbot webhook accounts CLI (keys are never printed).

  accounts.py status                         table: account | app | state | last ok | last error
  accounts.py add <name> <url> [--key K | (prompted)] [--header H] [--reset 7d|daily|monthly|none]
                [--anchor ISO] [--note TEXT] [--bind APP]
  accounts.py remove <name>
  accounts.py bind <app> <name> [--share]    explicit binding; --share allows an account already on another app
  accounts.py unbind <app>
  accounts.py share <name> [--off]           allow/forbid reuse of an account across explicitly bound apps
  accounts.py enable|disable <name>
  accounts.py probe [<name>] [--force]       POST {"test": true}; --force also probes exhausted accounts
Status file: state/accounts-status.json (also read by the 📂 线程目录 canvas).
"""
import argparse, datetime as dt, getpass, json, logging, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pool

ICON = {"ok": "🟢 正常", "unknown": "⚪ 未测", "invalid": "⚪ key 无效", "gone": "⚪ 地址失效"}


def fmt(t):
    return dt.datetime.fromtimestamp(float(t), pool.TZ).strftime("%m-%d %H:%M") if t else "-"


def apps_of(cfg, st, name):
    out = []
    for app in sorted(set(cfg["bindings"]) | set(st["assignments"])):
        if name in pool.bound(cfg, app):
            out.append(app)
        elif st["assignments"].get(app) == name:
            out.append(app + "(自动)")
    return out


def rows(now=None):
    now = now or time.time()
    midnight = dt.datetime.fromtimestamp(now, pool.TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cfg, st = pool.config(), pool.read_status()
    out = []
    for a in cfg["accounts"]:
        r = st["accounts"].get(a["name"]) or {}
        s = r.get("state", "unknown")
        if a.get("enabled", True) is False:
            label = "⏸ 已停用"
        elif s == "exhausted":
            nr = float(r.get("next_reset") or 0)
            label = ("🔴 额度用完，" + (f"{fmt(nr)} 恢复" if nr else "需手动恢复")) if not nr or nr > now else "🟡 已到恢复时间，待探测"
        else:
            label = ICON.get(s, s)
        apps = apps_of(cfg, st, a["name"])
        shared = " (共享)" if a["name"] in cfg.get("shared", []) else ""
        today = len(pool._recent(r.get("turns"), midnight))
        score = round(pool.load_score(st, a["name"], now), 1)
        out.append({"account": a["name"], "apps": ",".join(apps) or "空闲", "shared": shared, "state": label,
                    "today": today, "score": score,
                    "reset": a.get("reset", "7d"), "last_ok": fmt(r.get("last_ok")),
                    "last_error": (fmt(r.get("last_error_at")) + " " + r.get("last_error", "")) if r.get("last_error") else "-",
                    "note": a.get("note", "")})
    unassigned = [app for app in known_apps() if not pool.bound(cfg, app) and not st["assignments"].get(app)]
    return out, unassigned


def known_apps():
    d = os.path.join(pool.DIR, "apps")
    return ["main"] + (sorted(x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))) if os.path.isdir(d) else [])


def snapshot():
    """Key-free table into the status file for other readers (canvas)."""
    r, un = rows()
    pool._rw(lambda st: st.update(table=r, unassigned=un, table_at=time.time()))


def print_status():
    cfg = pool.config()
    strat = cfg.get("strategy", "balance")
    print(f"策略: {strat} (balance=损耗均衡，动态按负载最低分配；sticky=粘滞使用)")
    r, un = rows()
    hdr = ["账号", "应用", "状态", "负载分", "重置", "最近成功", "最近错误"]
    data = [[x["account"], x["apps"] + x["shared"], x["state"], str(x.get("score", 0.0)), x["reset"], x["last_ok"], x["last_error"][:60]] for x in r]
    w = [max(len(str(c)) for c in col) for col in zip(hdr, *data)] if data else [len(h) for h in hdr]
    for line in [hdr] + data:
        print("  ".join(str(c).ljust(n) for c, n in zip(line, w)))
    if un:
        print("没有账号的应用：" + ", ".join(un))
    snapshot()


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("strategy").add_argument("mode", choices=["balance", "sticky"])
    a = sub.add_parser("add"); a.add_argument("name"); a.add_argument("url"); a.add_argument("--key")
    a.add_argument("--header", default="Authorization"); a.add_argument("--reset", default="7d")
    a.add_argument("--anchor"); a.add_argument("--note", default=""); a.add_argument("--bind")
    sub.add_parser("remove").add_argument("name")
    b = sub.add_parser("bind"); b.add_argument("app"); b.add_argument("name"); b.add_argument("--share", action="store_true")
    sub.add_parser("unbind").add_argument("app")
    s = sub.add_parser("share"); s.add_argument("name"); s.add_argument("--off", action="store_true")
    sub.add_parser("enable").add_argument("name"); sub.add_parser("disable").add_argument("name")
    p = sub.add_parser("probe"); p.add_argument("name", nargs="?"); p.add_argument("--force", action="store_true")
    x = ap.parse_args(argv)
    cfg = pool.config()
    names = pool.by_name(cfg)
    if x.cmd == "status":
        print_status(); return 0
    if x.cmd == "strategy":
        cfg["strategy"] = x.mode
        pool.save_config(cfg)
        print(f"策略已设置为 {x.mode}")
        print_status(); return 0
    if x.cmd == "add":
        if x.name in names:
            sys.exit(f"账号 {x.name} 已存在")
        if x.reset not in ("7d", "daily", "monthly", "none") and not x.reset.rstrip("d").isdigit():
            sys.exit("--reset 只能是 7d/daily/monthly/none/<N>d")
        key = x.key or getpass.getpass(f"粘贴 {x.name} 的 key（不回显）: ").strip()
        if not key:
            sys.exit("key 为空")
        acct = {"name": x.name, "url": x.url, "key": key, "header": x.header, "reset": x.reset,
                "note": x.note, "enabled": True}
        if x.anchor:
            acct["reset_anchor"] = x.anchor
        cfg["accounts"].append(acct)
        if x.bind:
            cfg["bindings"][x.bind] = x.name
        pool.save_config(cfg)
        print(f"已添加 {x.name}" + (f"，绑定 {x.bind}" if x.bind else "（空闲，没有账号的应用会自动用它）"))
        print(json.dumps(pool.probe(x.name, post=_post()), ensure_ascii=False))
    elif x.cmd == "remove":
        cfg["accounts"] = [a for a in cfg["accounts"] if a["name"] != x.name]
        cfg["bindings"] = {k: v for k, v in cfg["bindings"].items() if x.name not in pool.bound(cfg, k)}
        cfg["shared"] = [n for n in cfg["shared"] if n != x.name]
        pool.save_config(cfg)
        pool._rw(lambda st: (st["accounts"].pop(x.name, None),
                             [st["assignments"].pop(k) for k, v in list(st["assignments"].items()) if v == x.name]))
    elif x.cmd == "bind":
        if x.name not in names:
            sys.exit(f"没有账号 {x.name}")
        st = pool.read_status()
        others = pool.owners(cfg, st, x.name) - {x.app}
        if others and not (x.share or x.name in cfg["shared"]):
            sys.exit(f"{x.name} 已被 {sorted(others)} 使用；确实要共用请加 --share")
        if others and x.name not in cfg["shared"]:
            cfg["shared"].append(x.name)
        cfg["bindings"][x.app] = x.name
        pool.save_config(cfg)
        pool._rw(lambda st: st["assignments"].pop(x.app, None))
    elif x.cmd == "unbind":
        cfg["bindings"].pop(x.app, None)
        pool.save_config(cfg)
    elif x.cmd == "share":
        cfg["shared"] = [n for n in cfg["shared"] if n != x.name] + ([] if x.off else [x.name])
        pool.save_config(cfg)
    elif x.cmd in ("enable", "disable"):
        if x.name not in names:
            sys.exit(f"没有账号 {x.name}")
        names[x.name]["enabled"] = x.cmd == "enable"
        pool.save_config(cfg)
    elif x.cmd == "probe":
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        res = pool.probe(x.name, post=_post(), log=logging.getLogger("probe"), force=x.force)
        print(json.dumps(res, ensure_ascii=False))
    print_status()
    return 0


def _post():
    import slackapi
    return slackapi.post_json


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

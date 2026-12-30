#!/usr/bin/env python3
"""DeepSeek-web account pool CLI (see gpool.py).

  accounts.py status
  accounts.py add <acct> [--bind <app>] [--note ...]     then: ./login.sh <acct>
  accounts.py remove <acct> | enable <acct> | disable <acct>
  accounts.py bind <app> <acct> [--share] | unbind <app> [<acct>] | share <acct> [--off]
  accounts.py check <acct>          headless login check (clears cooldown when ok)
  accounts.py reset <acct>          clear cooldown by hand
"""
import argparse, fcntl, os, shutil, subprocess, sys, time, unicodedata
import gpool as P

LEVEL_ZH = {"low": "低", "medium": "中", "high": "高"}


def norm_level(s):
    m = {"low": "low", "低": "low", "medium": "medium", "中": "medium", "high": "high", "高": "high"}
    return m.get((s or "").strip().lower())


def width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def table(rows, cols, heads):
    w = [max([width(h)] + [width(str(r[c])) for r in rows]) for c, h in zip(cols, heads)]
    line = lambda vals: "  ".join(str(v) + " " * (wi - width(str(v))) for v, wi in zip(vals, w))
    return "\n".join([line(heads)] + [line([r[c] for c in cols]) for r in rows])


def status(c):
    P.refresh_table(c)
    rows = P.rows(c)
    for r in rows: r["profile"] = "有" if r["profile"] else "无"
    print(table(rows, ["account", "email", "app_list", "state", "today", "score", "last_ok", "last_error", "profile"],
                ["账号", "账号备注", "应用", "状态", "今日轮次", "负载分", "最近成功", "最近错误", "登录配置"]))
    print("策略:", c.get("strategy", "balance"), "(balance=新线程分给负载最低的健康账号，线程粘在原账号；sticky=按绑定/顺序用到失效)")
    st = P.read_status()
    for app in sorted(set(c["bindings"]) | set(c["apps"]) | set(st["assignments"])):
        s = P.app_settings(app, c)
        print(f"{app}: 新线程顺序={','.join(P.pick(app, None, c, st)) or '无'} 绑定={','.join(P.bound(c, app)) or '-'} 当前={st['assignments'].get(app) or '-'} "
              f"候选={','.join(P.candidates(app, c, st)) or '无'} 模型={s.get('model', 'Default')} 强度={LEVEL_ZH.get(s.get('strength', 'high'), s.get('strength', 'high'))}")


def busy(acct) -> bool:
    """True when a relay has this account's browser open (profile lock held)."""
    try:
        with open(os.path.join(P.DIR, "profiles", acct + ".lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False


def check(acct, c, app="-") -> int:
    """Headless probe; ok -> 🟢; logged out/captcha -> 🔴 需登录; other -> transient."""
    r = subprocess.run([sys.executable, os.path.join(P.DIR, "deepseekweb.py"), "check", acct])
    if r.returncode == 0:
        with P._locked() as st:
            st["accounts"].setdefault(acct, {}).update(state="ok", until=0, detail="checked", last_ok=time.time())
        try:
            import json as _json
            cd_p = os.path.join(os.path.dirname(os.path.dirname(P.DIR)), "mcp-bridge", "state-deepseek", "cooldowns.json")
            if os.path.isfile(cd_p):
                cds = _json.load(open(cd_p, encoding="utf-8"))
                if isinstance(cds, dict) and acct in cds:
                    cds.pop(acct, None)
                    with open(cd_p + ".tmp", "w", encoding="utf-8") as fh:
                        _json.dump(cds, fh, ensure_ascii=False, indent=2)
                    os.replace(cd_p + ".tmp", cd_p)
        except Exception:
            pass
    elif r.returncode == 3:
        P.record(app, acct, "logged_out", "health check", c=c)
    else:
        P.record(app, acct, "check-failed", c=c)
    P.refresh_table(c)
    return r.returncode


def main():
    import sys
    if "--antigravity" in sys.argv[1:]:
        import subprocess
        sync_script = Path(__file__).resolve().parent.parent / "bin" / "sync_antigravity_to_webpools.py"
        args = [sys.executable, str(sync_script)]
        if "--dry-run" in sys.argv[1:]: args.append("--dry-run")
        sys.exit(subprocess.call(args))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    a = sub.add_parser("add"); a.add_argument("acct"); a.add_argument("--bind"); a.add_argument("--note", default="")
    sub.add_parser("strategy").add_argument("mode", choices=["balance", "sticky"])
    for n in ("remove", "enable", "disable", "check", "reset"):
        sub.add_parser(n).add_argument("acct")
    b = sub.add_parser("bind"); b.add_argument("app"); b.add_argument("acct"); b.add_argument("--share", action="store_true")
    u = sub.add_parser("unbind"); u.add_argument("app"); u.add_argument("acct", nargs="?")
    s = sub.add_parser("share"); s.add_argument("acct"); s.add_argument("--off", action="store_true")
    m = sub.add_parser("model"); m.add_argument("app"); m.add_argument("model"); m.add_argument("--strength")
    x = ap.parse_args()
    c = P.load_config()
    names = {a["name"] for a in c["accounts"]}
    if x.cmd in (None, "status"):
        return status(c)
    if x.cmd == "strategy":
        c["strategy"] = x.mode; P.save_config(c); return status(c)
    if getattr(x, "acct", None) and not P.NAME.match(x.acct):
        sys.exit("账号名只能用小写字母、数字、- 和 _")
    if x.cmd == "add":
        if x.acct in names: sys.exit(f"{x.acct} 已存在")
        c["accounts"].append({"name": x.acct, "enabled": True, "note": x.note})
        if x.bind:
            others = P.owners(c, P.read_status(), x.acct) - {x.bind}
            c["bindings"][x.bind] = P.bound(c, x.bind) + [x.acct] if P.bound(c, x.bind) else x.acct
        P.save_config(c)
        print(f"已添加 {x.acct}。下一步在桌面运行：{P.DIR}/login.sh {x.acct}")
    elif x.cmd in ("remove", "enable", "disable"):
        if x.acct not in names: sys.exit(f"没有账号 {x.acct}")
        if x.cmd == "remove":
            c["accounts"] = [a for a in c["accounts"] if a["name"] != x.acct]
            for app in list(c["bindings"]):
                left = [n for n in P.bound(c, app) if n != x.acct]
                if left: c["bindings"][app] = left if len(left) > 1 else left[0]
                else: c["bindings"].pop(app)
            c["shared"] = [n for n in c["shared"] if n != x.acct]
            print(f"已移除 {x.acct}（profiles/{x.acct} 登录配置保留，需要时手动删除）")
        else:
            next(a for a in c["accounts"] if a["name"] == x.acct)["enabled"] = x.cmd == "enable"
        P.save_config(c)
    elif x.cmd == "bind":
        if x.acct not in names: sys.exit(f"没有账号 {x.acct}，先 add")
        others = P.owners(c, P.read_status(), x.acct) - {x.app}
        if others and x.acct not in c["shared"] and not x.share:
            sys.exit(f"{x.acct} 已被 {','.join(sorted(others))} 使用；确需共用请加 --share")
        if x.share and x.acct not in c["shared"]: c["shared"].append(x.acct)
        cur = P.bound(c, x.app)
        c["bindings"][x.app] = cur + [x.acct] if cur and x.acct not in cur else (cur or x.acct)
        P.save_config(c)
    elif x.cmd == "unbind":
        left = [n for n in P.bound(c, x.app) if x.acct and n != x.acct]
        if left: c["bindings"][x.app] = left if len(left) > 1 else left[0]
        else: c["bindings"].pop(x.app, None)
        P.save_config(c)
    elif x.cmd == "share":
        c["shared"] = [n for n in c["shared"] if n != x.acct] + ([] if x.off else [x.acct])
        P.save_config(c)
    elif x.cmd == "model":
        lv = norm_level(x.strength) if x.strength else None
        if x.strength and not lv: sys.exit("强度只能是 低/中/高 (low/medium/high)")
        s = c["apps"].setdefault(x.app, {}); s["model"] = x.model
        if lv: s["strength"] = lv
        P.save_config(c)
    elif x.cmd == "check":
        rc = check(x.acct, c); status(P.load_config()); sys.exit(rc)
    elif x.cmd == "reset":
        if x.acct not in names: sys.exit(f"没有账号 {x.acct}")
        with P._locked() as st:
            st["accounts"].setdefault(x.acct, {}).update(state="ok", until=0, detail="reset")
        try:
            import json as _json
            cd_p = os.path.join(os.path.dirname(os.path.dirname(P.DIR)), "mcp-bridge", "state-deepseek", "cooldowns.json")
            if os.path.isfile(cd_p):
                cds = _json.load(open(cd_p, encoding="utf-8"))
                if isinstance(cds, dict) and x.acct in cds:
                    cds.pop(x.acct, None)
                    with open(cd_p + ".tmp", "w", encoding="utf-8") as fh:
                        _json.dump(cds, fh, ensure_ascii=False, indent=2)
                    os.replace(cd_p + ".tmp", cd_p)
        except Exception:
            pass
        P.refresh_table(c); print(f"已重置 {x.acct}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Gemini-web account pool CLI (see gpool.py).

  accounts.py status
  accounts.py add <acct> [--bind <app>] [--note ...]     then: ./login.sh <acct>
  accounts.py remove <acct> | enable <acct> | disable <acct>
  accounts.py bind <app> <acct> [--share] | unbind <app> [<acct>] | share <acct> [--off]
  accounts.py check <acct>          headless login check (stop the relay that uses it first); clears cooldown when ok
  accounts.py model <app> <model> [--strength low|medium|high]   per-app default
  accounts.py relogin <acct>        restore a lost login from Mia's normal Chrome (no UI; health does this itself)
  accounts.py login                 = ./add-account-bg.sh (desktop icon 「Gemini 添加账号」): next acctN, sign in, auto-register
  accounts.py health                check every enabled idle account (timer openab-geminiweb-health); 1 = login lost
  accounts.py strategy balance|sticky   load balancing (default balance) or old preference order
  accounts.py reset <acct>          clear cooldown by hand
"""
import argparse, fcntl, os, shutil, subprocess, sys, time, unicodedata
import gpool as P
import models as M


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
                ["账号", "谷歌邮箱", "应用", "状态", "今日轮次", "负载分", "最近成功", "最近错误", "登录配置"]))
    print("策略:", c.get("strategy", "balance"), "(balance=新线程分给负载最低的健康账号，线程粘在原账号；sticky=按绑定/顺序用到失效)")
    st = P.read_status()
    for app in sorted(set(c["bindings"]) | set(c["apps"]) | set(st["assignments"])):
        s = P.app_settings(app, c)
        print(f"{app}: 新线程顺序={','.join(P.pick(app, None, c, st)) or '无'} 绑定={','.join(P.bound(c, app)) or '-'} 当前={st['assignments'].get(app) or '-'} "
              f"候选={','.join(P.candidates(app, c, st)) or '无'} 模型={s['model']} 强度={M.LEVEL_ZH.get(s['strength'], s['strength'])}")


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
    """Headless probe; ok -> 🟢 + email; logged out/captcha -> 🔴 需登录; other -> transient."""
    r = subprocess.run([sys.executable, os.path.join(P.DIR, "geminiweb.py"), "check", acct])
    if r.returncode == 0:
        with P._locked() as st:
            st["accounts"].setdefault(acct, {}).update(state="ok", until=0, detail="checked", last_ok=time.time())
        e = P.email(acct, c)
        a = P.account(c, acct)
        if e and a is not None and a.get("email") != e:
            a["email"] = e; a["note"] = a.get("note") or e; P.save_config(c)
    elif r.returncode == 3:
        P.record(app, acct, "logged_out", "health check", c=c)
    else:
        P.record(app, acct, "check-failed", c=c)
    P.refresh_table(c)
    return r.returncode


def health(c) -> int:
    """Periodic (every 4 h): open each enabled idle account headless. Visiting Gemini refreshes the
    Google session cookies in the profile; a lost login shows as 🔴 需登录 in status and the canvas."""
    now, lost, lines = time.time(), [], []
    st = P.read_status()
    for a in c["accounts"]:
        n = a["name"]
        if not a.get("enabled", True):
            continue
        if busy(n):          # the relay has it open and keeps it fresh; its replies record ok/logged_out
            lines.append(f"{n}=in-use"); continue
        if st["accounts"].get(n, {}).get("state") == "quota" and st["accounts"][n].get("until", 0) > now:
            lines.append(f"{n}=quota"); continue
        rc = check(n, c)
        if rc == 3 and relogin(n, c) == 0:       # auto-restore from Mia's normal Chrome
            rc = check(n, c); lines.append(f"{n}=restored-from-chrome")
        lines.append(f"{n}={'ok' if rc == 0 else 'LOST' if rc == 3 else 'fail'}")
        if rc == 3:
            lost.append(n)
    line = time.strftime("%F %T ") + " ".join(lines) + (" LOGIN LOST: " + ",".join(lost) if lost else "")
    with open(os.path.join(P.DIR, "state", "health.log"), "a") as f:
        f.write(line + "\n")
    print(line)
    return 1 if lost else 0


def drop(name, c):
    c["accounts"] = [a for a in c["accounts"] if a["name"] != name]
    for app in list(c["bindings"]):
        left = [n for n in P.bound(c, app) if n != name]
        if left: c["bindings"][app] = left if len(left) > 1 else left[0]
        else: c["bindings"].pop(app)
    P.save_config(c)
    for p in (os.path.join(P.DIR, "profiles", name), os.path.join(P.DIR, "profiles", name + ".email"),
              os.path.join(P.DIR, "profiles", name + ".mode")):
        if os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)
        elif os.path.exists(p): os.remove(p)
    with P._locked() as st:
        st["accounts"].pop(name, None)
        st["table"] = P.rows(c, st)


def importer(acct, chrome_dir, authuser) -> tuple[int, str]:
    r = subprocess.run([sys.executable, os.path.join(P.DIR, "geminiweb.py"), "import", acct, chrome_dir, str(authuser)],
                       capture_output=True, text=True, timeout=300)
    print(r.stdout.strip()[-400:], flush=True)
    m = [l.split(None, 1)[1] for l in r.stdout.splitlines() if l.startswith("IMPORTED ")]
    return r.returncode, (m[0].strip().lower() if m else "")


def chrome_add(name, c, timeout=900) -> int:
    """Wait until Mia opens Gemini with some Google account in her NORMAL Chrome (any Chrome user, any
    /u/N/ account), then copy that session into profiles/<name>. Accounts already in the pool are skipped
    (she can just switch account in the same window). Returns 0 when imported."""
    import chromecookies as C
    start, tried = time.time() - 5, set()
    pool = {P.email(a["name"], c).lower() for a in c["accounts"] if a["name"] != name} - {""}
    known = {(p["dir"], 0): p["email"] for p in C.profiles()}
    while time.time() - start < timeout:
        for v in C.recent_gemini(start):
            k = (v["dir"], v["authuser"])
            if k in tried:
                continue
            tried.add(k)
            if known.get(k) and known[k] in pool:
                # /app without /u/N may still show a newly added account (Mia signs in via "use another
                # account" in the same Chrome user), so probe that Chrome user's other account slots first.
                for n in range(1, 6):
                    if (k[0], n) in tried:
                        continue
                    tried.add((k[0], n))
                    rc, e = importer(name, k[0], n)
                    if rc == 0 and e and e not in pool:
                        c = P.load_config(); a = P.account(c, name); a["chrome"] = {"profile": k[0], "authuser": n}; P.save_config(c)
                        return 0
                print(f"跳过 {k}: {known[k]} 已在账号池", flush=True); notify(f"{known[k]} 已在账号池，请在 Chrome 里切换到另一个账号再打开 Gemini"); continue
            rc, e = importer(name, *k)
            if rc == 0 and e in pool:
                print(f"跳过 {k}: {e} 已在账号池", flush=True); notify(f"{e} 已在账号池，请切换到另一个账号再打开 Gemini"); continue
            if rc == 0:
                c = P.load_config(); a = P.account(c, name); a["chrome"] = {"profile": k[0], "authuser": k[1]}; P.save_config(c)
                return 0
        time.sleep(3)
    return 1


def relogin(name, c) -> int:
    """Restore a lost session from Mia's normal Chrome without any UI: the recorded Chrome profile first,
    then every Chrome profile / account slot; accept only the same email."""
    import chromecookies as C
    want = P.email(name, c).lower()
    src = (P.account(c, name) or {}).get("chrome")
    tries = ([(src["profile"], src["authuser"])] if src else []) + \
        [(p["dir"], n) for p in C.profiles() for n in range(4) if not src or (p["dir"], n) != (src["profile"], src["authuser"])]
    for k in tries:
        rc, e = importer(name, *k)
        if rc == 0 and (not want or e == want):
            a = P.account(c, name); a["chrome"] = {"profile": k[0], "authuser": k[1]}; P.save_config(c)
            print(f"✔ {name} 已从 Chrome（{k[0]} /u/{k[1]}）恢复登录 {e}"); return 0
        if rc == 3 and k[1] > 0:
            continue
    if want:
        open(P.email_file(name), "w").write(want + "\n")   # keep the label even if the probe overwrote it
    return 1


def notify(msg):
    subprocess.run(["notify-send", "-a", "Gemini 添加账号", "Gemini 添加账号", msg], capture_output=True)


def finish(name, c) -> int:
    """After addlogin: reject aborted / duplicate logins, register with email label, bind, check."""
    e = P.email(name, c)
    if not e:
        drop(name, c); print(f"\n✖ 没有完成登录，已删除空账号 {name}。"); return 1
    dup = next((a["name"] for a in c["accounts"] if a["name"] != name and P.email(a["name"], c).lower() == e.lower()), None)
    if dup:
        drop(name, c); print(f"\n✖ {e} 已经是 {dup}，不重复添加（已删除 {name}）。"); return 1
    a = P.account(c, name)
    a["email"] = e; a["note"] = e; a["enabled"] = True
    apps = sorted(set(c["bindings"]) | set(c["apps"]))
    if len(apps) == 1:                      # single gemini app: put the new account in its pool
        cur = P.bound(c, apps[0])
        if name not in cur: c["bindings"][apps[0]] = cur + [name] if cur else name
    elif name not in c["shared"]:
        c["shared"].append(name)            # several apps: free shared account for all of them
    P.save_config(c)
    print(f"\n✔ 已登录 {name} {e}，检查是否可用…")
    return check(name, c)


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
    sub.add_parser("login"); sub.add_parser("health"); sub.add_parser("_new"); sub.add_parser("_finish").add_argument("acct")
    sub.add_parser("_chrome_add").add_argument("acct"); sub.add_parser("relogin").add_argument("acct")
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
    if x.cmd == "health":
        sys.exit(health(c))
    if x.cmd == "login":
        sh = os.path.join(P.DIR, "add-account-bg.sh"); os.execv(sh, [sh])
    if x.cmd == "_new":
        n = P.next_name(c)
        c["accounts"].append({"name": n, "enabled": False, "note": "添加中"}); P.save_config(c)   # enabled by _finish
        os.makedirs(os.path.join(P.DIR, "profiles", n), mode=0o700, exist_ok=True); print(n); return
    if x.cmd == "_chrome_add":
        sys.exit(chrome_add(x.acct, c))
    if x.cmd == "relogin":
        sys.exit(relogin(x.acct, c))
    if x.cmd == "_finish":
        sys.exit(finish(x.acct, c))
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
        lv = M.norm_level(x.strength) if x.strength else None
        if x.strength and not lv: sys.exit("强度只能是 低/中/高 (low/medium/high)")
        s = c["apps"].setdefault(x.app, {}); s["model"] = x.model
        if lv: s["strength"] = lv
        P.save_config(c)
    elif x.cmd == "check":
        rc = check(x.acct, c); status(P.load_config()); sys.exit(rc)
    elif x.cmd == "reset":
        if x.acct not in names: sys.exit(f"没有账号 {x.acct}")
        with P._locked() as st:
            st["accounts"].setdefault(x.acct, {}).update(until=0, state="", detail="reset")
    status(P.load_config())


if __name__ == "__main__":
    main()

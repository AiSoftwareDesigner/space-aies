#!/usr/bin/env python3
"""Antigravity (agy) account pool CLI (see pool.py).

  accounts.py status
  accounts.py reconcile [acct]  clear local false ticket/invalid if ECS healthy
  accounts.py login             = ./add-account.sh : add the next acctN and sign in (no arguments)
  accounts.py add <acct> [--note ...] [--cooldown-min N]   (manual; ./agy-login.sh <acct> re-logs an existing account)
  accounts.py remove <acct> | enable <acct> | disable <acct>
  accounts.py check <acct>      FORBIDDEN on PC unless AGY_ALLOW_LOCAL_CHECK=1 (execs agy; may rewrite tokens)
  accounts.py health            FORBIDDEN on PC (timer must stay masked). Detection = status only. ECS keepalive refreshes AT.
  accounts.py strategy balance|sticky   load balancing (default balance) or old stick-until-exhausted
  accounts.py reset <acct>      clear cooldown by hand
  accounts.py use <acct>        make it the current (preferred) account
"""
import argparse, json, os, subprocess, sys, time, unicodedata
import pool as P

AGY = os.path.join(P.REAL_HOME, ".local", "bin", "agy")


def _refuse_non_ecs_probe(cmd: str) -> None:
    """HARD 2026-10-28: health/check exec agy and can rewrite oauth tokens.

    Detection must use `accounts.py status` / file stat only.
    ECS sole writer refreshes AT via /opt/agy-pool/bin/refresh_pool_tokens.py.
    Override only with explicit env (never for routine detection).
    """
    here = os.path.realpath(P.DIR)
    if here == "/opt/agy-pool":
        # Even on ECS, prefer status; allow check only with override (health still refused).
        if cmd == "health" and os.environ.get("AGY_ALLOW_HEALTH") != "1":
            print(
                "FORBIDDEN: accounts.py health 已停用。ECS keepalive=refresh_pool_tokens.py；"
                "检测请用 status。如需强制：AGY_ALLOW_HEALTH=1",
                flush=True,
            )
            raise SystemExit(2)
        if cmd == "check" and os.environ.get("AGY_ALLOW_LOCAL_CHECK") != "1":
            print(
                "FORBIDDEN: accounts.py check 会 exec agy 并可能写 token。"
                "检测请用 status。强制：AGY_ALLOW_LOCAL_CHECK=1",
                flush=True,
            )
            raise SystemExit(2)
        return
    # Non-ECS (ThinkBook / 雷神 / box): refuse unless explicit override
    if cmd == "health":
        if os.environ.get("AGY_ALLOW_HEALTH") == "1":
            return
        print(
            "FORBIDDEN: accounts.py health 禁止在非 ECS 运行（会刷本地 oauth）。"
            "openab-agy-health.timer 须保持 masked。"
            "检测=./accounts.py status；票由 ECS */50 keepalive 刷新后 pull。"
            "强制覆盖仅当 AGY_ALLOW_HEALTH=1（不推荐）。",
            flush=True,
        )
        raise SystemExit(2)
    if cmd == "check":
        if os.environ.get("AGY_ALLOW_LOCAL_CHECK") == "1":
            return
        print(
            "FORBIDDEN: accounts.py check 禁止在非 ECS 运行（exec agy，可能写 token）。"
            "检测请用 ./accounts.py status。"
            "强制：AGY_ALLOW_LOCAL_CHECK=1（不推荐；勿作例行检测）。",
            flush=True,
        )
        raise SystemExit(2)



def width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def table(rows, cols, heads):
    w = [max([width(h)] + [width(str(r[c])) for r in rows]) for c, h in zip(cols, heads)]
    line = lambda vals: "  ".join(str(v) + " " * (wi - width(str(v))) for v, wi in zip(vals, w))
    return "\n".join([line(heads)] + [line([r[c] for c in cols]) for r in rows])


def fill_emails(c) -> bool:
    changed = False
    for a in c["accounts"]:
        if not a.get("email"):
            e = P.detect_email(a["name"], c)
            if e:
                a["email"] = e; changed = True
    if changed:
        P.save_config(c)
    return changed


def status(c):
    fill_emails(c)
    # HARD 2026-11-16: mirror chatgpt — never print stale local alone.
    try:
        P.reconcile_status_with_ecs(caller="accounts.status", force=True)
    except Exception as exc:
        print(f"[agy-reconcile] status warn: {exc!r}", flush=True)
    P.refresh_table(c)
    rows = P.rows(c)
    for r in rows:
        r["state"] = r["state"].replace(" ⭐当前", "")
    print(table(rows, ["current", "account", "email", "state", "today", "score", "reset", "last_ok", "mode"],
                ["当前", "账号", "谷歌邮箱", "状态", "今日轮次", "负载分", "额度恢复", "最近成功", "凭据"]))
    print("策略:", c.get("strategy", "balance"), "(balance=不绑定线程，失败自动换负载最低的健康账号；sticky=才钉在原账号)")
    print("新线程候选顺序:", ",".join(P.pick(None, c)) or "无")


def check(name, c) -> int:
    env = P.env_for(name, os.environ.copy(), c)
    for k in ("http_proxy", "https_proxy", "all_proxy"):
        env.setdefault(k, "http://127.0.0.1:7890")
    try:
        r = subprocess.run([AGY, "-p", "只回复 OK", "--output-format", "json", "--print-timeout", "120s"],
                           env=env, cwd=P.home(name, c), capture_output=True, text=True, timeout=180)
        out, err = r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        print("超时"); return 2
    try:
        d = json.loads(out)
    except ValueError:
        d = {"error": (err or out)[-400:]}
    if d.get("response"):
        P.record(name, "ok", c=c, set_current=False); print(f"{name}: 正常 ({d['response'][:40]!r})"); return 0
    msg = str(d.get("error") or d.get("status") or err)[-400:]
    v = P.verdict(msg + " " + err[-800:])
    P.record(name, v if v in ("quota", "invalid") else "transient", msg[:150], c=c)
    print(f"{name}: 失败 [{v or 'other'}] {msg[:200]}"); return 1


def drop(name, c):
    import shutil
    c["accounts"] = [a for a in c["accounts"] if a["name"] != name]; P.save_config(c)
    h = os.path.join(P.HOMES, name)
    if os.path.isdir(h) and not os.path.islink(h):
        shutil.rmtree(h)          # does not follow the symlinks into the real home
    with P.locked() as st:
        st["accounts"].pop(name, None)
        if st.get("current") == name: st.pop("current", None)
        st["table"] = P.rows(c, st)


def finish(name, c) -> int:
    """After agy-login: detect email, reject duplicates / aborted logins, check, label."""
    e = P.detect_email(name, c)
    if not e and not P.token_files(name):
        drop(name, c); print(f"\n✖ 没有完成登录，已删除空账号 {name}。"); return 1
    if e:
        dup = next((a["name"] for a in c["accounts"] if a["name"] != name and
                    (a.get("email") or P.detect_email(a["name"], c)).lower() == e.lower()), None)
        if dup:
            drop(name, c); print(f"\n✖ {e} 已经是 {dup}，不重复添加（已删除 {name}）。"); return 1
        P.account(c, name)["email"] = e; P.account(c, name)["note"] = e; P.save_config(c)
    print(f"\n✔ 已登录 {name} {e or '(邮箱暂未识别)'}，检查是否可用…")
    rc = check(name, c)
    if not e:
        e = P.detect_email(name, c)
        if e:
            P.account(c, name)["email"] = e; P.save_config(c)
    return rc


def health(c) -> int:
    """Periodic: one tiny call per account (this also makes agy refresh its OAuth access token from the
    stored refresh token). Login loss shows as 🔴 需登录 in status and the canvas; logged to state/health.log."""
    now, lost = time.time(), []
    st = P.read_status()
    for a in c["accounts"]:
        n = a["name"]
        if not a.get("enabled", True) or st["accounts"].get(n, {}).get("until", 0) > now:
            continue
        rc = check(n, c)
        s = P.read_status()["accounts"].get(n, {})
        if rc and s.get("state") == "invalid":
            lost.append(n)
    line = time.strftime("%F %T ") + ("LOGIN LOST: " + ",".join(lost) if lost else "ok")
    with open(os.path.join(P.DIR, "state", "health.log"), "a") as f:
        f.write(line + "\n")
    print(line)
    return 1 if lost else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    a = sub.add_parser("add"); a.add_argument("acct"); a.add_argument("--note", default="")
    a.add_argument("--cooldown-min", type=int)
    sub.add_parser("login"); sub.add_parser("health")
    sub.add_parser("_new"); sub.add_parser("_wait").add_argument("acct"); sub.add_parser("_finish").add_argument("acct")
    sub.add_parser("strategy").add_argument("mode", choices=["balance", "sticky"])
    rcmd = sub.add_parser("reconcile"); rcmd.add_argument("acct", nargs="?", default=None)
    for n in ("remove", "enable", "disable", "check", "reset", "use"):
        sub.add_parser(n).add_argument("acct")
    x = ap.parse_args()
    c = P.load_config()
    names = {a["name"] for a in c["accounts"]}
    if x.cmd in (None, "status"):
        return status(c)
    if x.cmd == "strategy":
        c["strategy"] = x.mode; P.save_config(c); return status(c)
    if x.cmd == "health":
        _refuse_non_ecs_probe("health")
        sys.exit(health(c))
    if x.cmd == "login":
        os.execv(os.path.join(P.DIR, "add-account.sh"), [os.path.join(P.DIR, "add-account.sh")])
    if x.cmd == "_new":                       # create next acctN + its home, print the name
        n = P.next_name(c)
        c["accounts"].append({"name": n, "enabled": True, "mode": "home", "note": ""}); P.save_config(c)
        P.prepare_home(n); print(n); return
    if x.cmd == "_wait":                      # block until agy stored a login for this account
        start = time.time()
        while time.time() - start < 1800:
            if P.token_files(x.acct) or P.detect_email(x.acct, c):
                time.sleep(4); print("LOGGED_IN"); return
            time.sleep(1)
        sys.exit(1)
    if x.cmd == "_finish":
        sys.exit(finish(x.acct, c))
    if x.cmd == "reconcile":
        if x.acct is not None and not P.NAME.match(x.acct):
            sys.exit("账号名只能用小写字母、数字、- 和 _")
        got = P.reconcile_status_with_ecs(x.acct, caller="accounts.reconcile", force=True)
        print("reconcile:", got or "(nothing to do)")
        status(P.load_config())
        return
    if not P.NAME.match(x.acct):
        sys.exit("账号名只能用小写字母、数字、- 和 _")
    if x.cmd != "add" and x.acct not in names:
        sys.exit(f"没有账号 {x.acct}")
    if x.cmd == "add":
        if x.acct in names: sys.exit(f"{x.acct} 已存在")
        acc = {"name": x.acct, "enabled": True, "mode": "home", "note": x.note}
        if x.cooldown_min: acc["cooldown_min"] = x.cooldown_min
        c["accounts"].append(acc); P.save_config(c)
        P.prepare_home(x.acct)
        print(f"已添加 {x.acct}。下一步在桌面终端运行：{P.DIR}/agy-login.sh {x.acct}")
    elif x.cmd == "remove":
        if P.account(c, x.acct).get("mode") == "system": sys.exit("acct1(keyring) 不能删除，可 disable")
        c["accounts"] = [a for a in c["accounts"] if a["name"] != x.acct]; P.save_config(c)
        print(f"已移除 {x.acct}（homes/{x.acct} 保留，需要时手动删除）")
    elif x.cmd in ("enable", "disable"):
        P.account(c, x.acct)["enabled"] = x.cmd == "enable"; P.save_config(c)
    elif x.cmd == "check":
        _refuse_non_ecs_probe("check")
        rc = check(x.acct, c); status(c); sys.exit(rc)
    elif x.cmd == "reconcile":
        got = P.reconcile_status_with_ecs(getattr(x, "acct", None), caller="accounts.reconcile", force=True)
        print("reconcile:", got or "(nothing to do)")
    elif x.cmd == "reset":
        with P.locked() as st:
            st["accounts"].setdefault(x.acct, {}).update(until=0, state="", detail="reset")
    elif x.cmd == "use":
        with P.locked() as st:
            st["current"] = x.acct
    status(P.load_config())


if __name__ == "__main__":
    main()

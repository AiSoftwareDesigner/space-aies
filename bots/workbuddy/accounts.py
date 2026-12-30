#!/usr/bin/env python3
"""CodeBuddy / WorkBuddy account pool CLI.

  accounts.py status
  accounts.py list-gmail
  accounts.py add <acct> --gmail <gmail_id> [--note ...]
  accounts.py remove|enable|disable <acct>
  accounts.py use <acct>          # switch active auth; keep shared workspace

Adding accounts is the trigger for team/skills/codebuddy-account-pool.
Credentials stay on disk; never print passwords/tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import unicodedata
from pathlib import Path

DIR = Path(__file__).resolve().parent
ROOT = DIR.parent.parent  # ai-group-chat
CONFIG = DIR / "config.json"
STATUS = DIR / "state" / "accounts-status.json"
DONUT_MAP = DIR / "donut_app_profile_map.json"
GMAIL_MAP = ROOT / "gmail" / "donut_gmail_profile_map.json"
HOMES = DIR / "homes"
AUTH_LIVE = Path.home() / ".local/share/CodeBuddyExtension/Data/Public/auth"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(s))


def table(rows, cols, heads):
    w = [max([width(h)] + [width(r.get(c, "")) for r in rows]) for c, h in zip(cols, heads)]

    def line(vals):
        return "  ".join(str(v) + " " * (wi - width(str(v))) for v, wi in zip(vals, w))

    return "\n".join([line(heads)] + [line([r.get(c, "") for c in cols]) for r in rows])


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_config():
    c = load_json(CONFIG, {"accounts": [], "active": None, "apps": ["workbuddy"], "bindings": {}})
    c.setdefault("accounts", [])
    c.setdefault("active", None)
    return c


def load_gmail_profiles() -> dict:
    raw = load_json(GMAIL_MAP, {"profiles": {}})
    return raw.get("profiles") or {}


def status():
    c = load_config()
    st = load_json(STATUS, {"accounts": {}})
    gmail = load_gmail_profiles()
    dmap = load_json(DONUT_MAP, {"profiles": {}}).get("profiles") or {}
    rows = []
    for a in c["accounts"]:
        n = a["name"]
        s = (st.get("accounts") or {}).get(n, {})
        home = HOMES / n
        auth_ok = (home / "auth").exists() or any(
            p for p in home.glob("**/*")
            if p.is_file() and p.name not in {"README.md", ".gitkeep"} and not p.name.startswith(".")
        )
        rows.append(
            {
                "account": n,
                "gmail": a.get("gmail_id") or "-",
                "email": a.get("email") or "-",
                "enabled": "是" if a.get("enabled", True) else "否",
                "active": "←" if c.get("active") == n else "",
                "donut": "有" if (n in dmap or a.get("gmail_id") in gmail) else "无",
                "auth": "有" if auth_ok else "无",
                "state": s.get("state") or ("pending_login" if not auth_ok else "ok"),
                "detail": s.get("detail") or "",
            }
        )
    if not rows:
        print("CodeBuddy 账号池为空。加号：accounts.py add <acct> --gmail <gmail_id>")
        print(f"可用 Donut Gmail：{', '.join(sorted(gmail)) or '（无）'}")
        return
    print(
        table(
            rows,
            ["account", "gmail", "email", "enabled", "active", "donut", "auth", "state", "detail"],
            ["账号", "Gmail id", "邮箱", "启用", "当前", "Donut", "鉴权", "状态", "详情"],
        )
    )
    print(f"active={c.get('active') or '-'}  shared_workspace=bots/workbuddy/shared_workspace.json")


def list_gmail():
    c = load_config()
    used = {a.get("gmail_id") for a in c["accounts"] if a.get("gmail_id")}
    gmail = load_gmail_profiles()
    rows = []
    for gid, pid in sorted(gmail.items()):
        rows.append(
            {
                "gmail_id": gid,
                "donut_uuid": str(pid)[:8] + "…",
                "in_pool": "已入库" if gid in used else "未入库",
                "email": f"{gid}@gmail.com" if "@" not in gid else gid,
            }
        )
    if not rows:
        print(f"未找到 {GMAIL_MAP}")
        return
    print(table(rows, ["gmail_id", "email", "in_pool", "donut_uuid"], ["Gmail id", "邮箱", "池状态", "Donut"]))


def add(acct: str, gmail_id: str, note: str = ""):
    if not NAME_RE.match(acct):
        sys.exit("账号名只能用小写字母、数字、- 和 _")
    gmail = load_gmail_profiles()
    if gmail_id not in gmail:
        sys.exit(f"Donut Gmail 源没有 {gmail_id}。先 accounts.py list-gmail")
    c = load_config()
    names = {a["name"] for a in c["accounts"]}
    if acct in names:
        sys.exit(f"{acct} 已存在")
    if any(a.get("gmail_id") == gmail_id for a in c["accounts"]):
        sys.exit(f"gmail_id={gmail_id} 已绑定其它池账号")
    email = gmail_id if "@" in gmail_id else f"{gmail_id}@gmail.com"
    c["accounts"].append(
        {
            "name": acct,
            "enabled": True,
            "gmail_id": gmail_id,
            "email": email,
            "note": note or email,
        }
    )
    save_json(CONFIG, c)
    dmap = load_json(DONUT_MAP, {"profiles": {}})
    dmap.setdefault("profiles", {})[acct] = gmail[gmail_id]
    save_json(DONUT_MAP, dmap)
    home = HOMES / acct
    home.mkdir(parents=True, exist_ok=True)
    (home / "README.md").write_text(
        f"# {acct}\n\nGmail id: `{gmail_id}`\n\n"
        "Login via CodeBuddy APP using the bound Donut Gmail profile, then place auth artifacts here.\n"
        "Do not delete shared ~/.codebuddy/projects or sessions when switching accounts.\n",
        encoding="utf-8",
    )
    st = load_json(STATUS, {"accounts": {}})
    st.setdefault("accounts", {})[acct] = {
        "state": "pending_login",
        "detail": "registered; complete CodeBuddy APP login with Donut Gmail",
        "updated": time.time(),
    }
    st["updated_at"] = time.time()
    save_json(STATUS, st)
    print(f"已登记 {acct} ← gmail={gmail_id} donut={gmail[gmail_id]}")
    print("下一步：在 CodeBuddy APP 用该 Donut Gmail 完成登录/切号，登录态写入 homes/<acct>/ 后标可用。")
    print("切号保会话：accounts.py use <acct>（只换鉴权，不碰共享工作区）")


def set_enabled(acct: str, enabled: bool):
    c = load_config()
    for a in c["accounts"]:
        if a["name"] == acct:
            a["enabled"] = enabled
            save_json(CONFIG, c)
            print(f"{acct} enabled={enabled}")
            return
    sys.exit(f"没有账号 {acct}")


def remove(acct: str):
    c = load_config()
    if not any(a["name"] == acct for a in c["accounts"]):
        sys.exit(f"没有账号 {acct}")
    c["accounts"] = [a for a in c["accounts"] if a["name"] != acct]
    if c.get("active") == acct:
        c["active"] = None
    save_json(CONFIG, c)
    dmap = load_json(DONUT_MAP, {"profiles": {}})
    dmap.get("profiles", {}).pop(acct, None)
    save_json(DONUT_MAP, dmap)
    print(f"已移除 {acct}（homes/{acct} 保留；共享工作区未动）")


def use(acct: str):
    """Switch active account auth into the live CodeBuddy auth path; keep workspace."""
    c = load_config()
    names = {a["name"] for a in c["accounts"]}
    if acct not in names:
        sys.exit(f"没有账号 {acct}")
    src = HOMES / acct / "auth"
    if not src.exists():
        # allow a single file dump
        candidates = list((HOMES / acct).glob("*.info")) + list((HOMES / acct).glob("auth*"))
        if not candidates:
            sys.exit(
                f"{acct} 尚无 homes/{acct}/auth。先完成 APP 登录并把鉴权文件放进该目录。"
            )
        src = candidates[0]
    AUTH_LIVE.mkdir(parents=True, exist_ok=True)
    # backup current live auth once per switch
    bak_dir = DIR / "state" / "auth-backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    if AUTH_LIVE.exists():
        shutil.copytree(AUTH_LIVE, bak_dir / f"live-{ts}", dirs_exist_ok=True)
    if src.is_dir():
        # replace contents of live auth dir
        for p in AUTH_LIVE.iterdir():
            if p.is_file():
                p.unlink()
            elif p.is_dir():
                shutil.rmtree(p)
        for p in src.iterdir():
            dest = AUTH_LIVE / p.name
            if p.is_dir():
                shutil.copytree(p, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(p, dest)
    else:
        shutil.copy2(src, AUTH_LIVE / src.name)
    c["active"] = acct
    save_json(CONFIG, c)
    # 账号切换后默认锁定动态检测出的真正免费模型 (Hy4 flash: hy4flash-free)
    free_m = "hy4flash-free"
    try:
        for cdir in [Path.home() / ".workbuddy-ai" / "cache", Path.home() / ".codebuddy" / "cache"]:
            if not cdir.exists():
                continue
            for fpath in cdir.glob("**/*product-config*.json"):
                with open(fpath, "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for m in d.get("models", []):
                    mid = m.get("id", "")
                    cred = str(m.get("credits", "")).strip().lower()
                    if cred in ("x0.00", "x0", "0") or "hy4flash-free" in mid:
                        free_m = mid
                        break
        settings_file = Path.home() / ".codebuddy" / "settings.json"
        s_data = load_json(settings_file, {})
        s_data["model"] = free_m
        save_json(settings_file, s_data)
    except Exception:
        pass
    st = load_json(STATUS, {"accounts": {}})
    st.setdefault("accounts", {}).setdefault(acct, {}).update(state="active", detail="switched", updated=time.time())
    st["updated_at"] = time.time()
    save_json(STATUS, st)
    print(f"已切换 active → {acct}（默认使用免费模型 {free_m} [Hy4 flash]）")
    print("共享工作区未改动（见 shared_workspace.json）。")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    sub.add_parser("list-gmail")
    a = sub.add_parser("add")
    a.add_argument("acct")
    a.add_argument("--gmail", required=True, help="gmail/donut_gmail_profile_map.json 里的 id")
    a.add_argument("--note", default="")
    for n in ("remove", "enable", "disable", "use"):
        p = sub.add_parser(n)
        p.add_argument("acct")
    x = ap.parse_args()
    if x.cmd in (None, "status"):
        return status()
    if x.cmd == "list-gmail":
        return list_gmail()
    if x.cmd == "add":
        return add(x.acct, x.gmail, x.note)
    if x.cmd == "enable":
        return set_enabled(x.acct, True)
    if x.cmd == "disable":
        return set_enabled(x.acct, False)
    if x.cmd == "remove":
        return remove(x.acct)
    if x.cmd == "use":
        return use(x.acct)
    ap.print_help()
    return 2


if __name__ == "__main__":
    try:
        rc = main()
        sys.exit(rc or 0)
    except BrokenPipeError:
        sys.exit(0)

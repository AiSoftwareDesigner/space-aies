#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_antigravity_to_webpools.py - Antigravity 账号池向 WebBot 账号池（Gemini / ChatGPT / DeepSeek）自动同步引擎

依据管理员指示：
Antigravity 的账号均为 Google 账号，天然具备登录 Gemini、ChatGPT 及 DeepSeek 网页版的能力。
后续每当 Antigravity 账号池变动或巡检时，必须主动比对并自动同步补齐到这三个 Web 账号池中。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

BASE_DIR = "/home/ubuntu/ai-group-chat"
AGY_CONFIG = os.path.join(BASE_DIR, "agy", "config.json")
POOLS = {
    "geminiweb": {
        "dir": os.path.join(BASE_DIR, "geminiweb"),
        "config": os.path.join(BASE_DIR, "geminiweb", "config.json"),
        "app": "gemini-web1",
        "name": "Gemini Web"
    },
    "chatgptweb": {
        "dir": os.path.join(BASE_DIR, "chatgptweb"),
        "config": os.path.join(BASE_DIR, "chatgptweb", "config.json"),
        "app": "chatgpt-web1",
        "name": "ChatGPT Web"
    },
    "deepseekweb": {
        "dir": os.path.join(BASE_DIR, "deepseekweb"),
        "config": os.path.join(BASE_DIR, "deepseekweb", "config.json"),
        "app": "deepseek-web1",
        "name": "DeepSeek Web"
    }
}


def load_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data: dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def get_agy_accounts() -> list[dict]:
    cfg = load_json(AGY_CONFIG)
    accounts = []
    for a in cfg.get("accounts", []):
        email = (a.get("email") or a.get("note") or "").strip().lower()
        if "@" in email:
            accounts.append({
                "agy_name": a.get("name"),
                "email": email,
                "note": a.get("note") or email,
                "enabled": a.get("enabled", True)
            })
    return accounts


def sync_pool(pool_key: str, agy_accounts: list[dict], dry_run: bool = False) -> dict:
    meta = POOLS[pool_key]
    cfg_path = meta["config"]
    pdir = os.path.join(meta["dir"], "profiles")
    os.makedirs(pdir, mode=0o755, exist_ok=True)

    cfg = load_json(cfg_path)
    accounts = cfg.setdefault("accounts", [])
    bindings = cfg.setdefault("bindings", {})
    app_bindings = bindings.setdefault(meta["app"], [])

    # Index existing accounts
    existing_by_email = {}
    existing_by_name = {}
    for acc in accounts:
        name = acc.get("name")
        existing_by_name[name] = acc
        em = (acc.get("email") or acc.get("note") or "").strip().lower()
        if "@" in em:
            existing_by_email[em] = name

    added = []
    updated = []

    for item in agy_accounts:
        em = item["email"]
        agy_name = item["agy_name"]

        if em in existing_by_email:
            # Already mapped to an existing slot, ensure it is enabled and bound
            slot_name = existing_by_email[em]
            acc = existing_by_name[slot_name]
            dirty = False
            if not acc.get("email"):
                acc["email"] = em
                dirty = True
            if not acc.get("note"):
                acc["note"] = em
                dirty = True
            if not acc.get("enabled", True):
                acc["enabled"] = True
                dirty = True
            if dirty:
                updated.append(f"{slot_name} ({em})")
            if slot_name not in app_bindings:
                app_bindings.append(slot_name)
                updated.append(f"{slot_name} -> bind {meta['app']}")
        else:
            # Need to find or allocate slot
            # Case 1: slot with agy_name exists but has no valid email (e.g. acct11 in geminiweb or acct11/12/13 in deepseekweb)
            if agy_name in existing_by_name and not ("@" in (existing_by_name[agy_name].get("email") or existing_by_name[agy_name].get("note") or "")):
                candidate = agy_name
                acc = existing_by_name[candidate]
                acc["email"] = em
                acc["note"] = em
                acc["enabled"] = True
                if candidate not in app_bindings:
                    app_bindings.append(candidate)
                existing_by_email[em] = candidate
                updated.append(f"{candidate} (填充并绑定 {em})")
            # Case 2: slot with agy_name does not exist at all
            elif agy_name not in existing_by_name:
                candidate = agy_name
                new_entry = {
                    "name": candidate,
                    "enabled": True,
                    "note": em,
                    "email": em
                }
                accounts.append(new_entry)
                existing_by_name[candidate] = new_entry
                existing_by_email[em] = candidate
                if candidate not in app_bindings:
                    app_bindings.append(candidate)
                added.append(f"{candidate} ({em})")
            # Case 3: agy_name is taken by another email, find next available acctN
            else:
                idx = 1
                while f"acct{idx}" in existing_by_name:
                    idx += 1
                candidate = f"acct{idx}"
                new_entry = {
                    "name": candidate,
                    "enabled": True,
                    "note": em,
                    "email": em
                }
                accounts.append(new_entry)
                existing_by_name[candidate] = new_entry
                existing_by_email[em] = candidate
                if candidate not in app_bindings:
                    app_bindings.append(candidate)
                added.append(f"{candidate} ({em})")

        # Ensure profiles/<slot>.email exists
        slot_name = existing_by_email[em]
        slot_pdir = os.path.join(pdir, slot_name)
        os.makedirs(slot_pdir, mode=0o700, exist_ok=True)
        email_file = os.path.join(pdir, f"{slot_name}.email")
        if not os.path.exists(email_file):
            with open(email_file, "w", encoding="utf-8") as ef:
                ef.write(f"{em}\n")

    if not dry_run and (added or updated):
        save_json(cfg_path, cfg)
        # Refresh status if accounts.py exists
        acc_script = os.path.join(meta["dir"], "accounts.py")
        if os.path.exists(acc_script):
            try:
                subprocess.run([sys.executable, acc_script, "status"], cwd=meta["dir"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            except Exception:
                pass

    return {
        "pool": meta["name"],
        "added": added,
        "updated": updated,
        "total": len(accounts)
    }


def main():
    parser = argparse.ArgumentParser(description="Sync Antigravity Google Accounts to WebBot Pools")
    parser.add_argument("--dry-run", action="store_true", help="Inspect sync actions without writing")
    args = parser.parse_args()

    agy_accounts = get_agy_accounts()
    print(f"[*] Antigravity 在册有效 Google 账号共 {len(agy_accounts)} 个:")
    for a in agy_accounts:
        print(f"    - {a['agy_name']}: {a['email']}")

    print("\n[*] 开始向各 WebBot 账号池比对与同步...")
    results = {}
    for pool_key in POOLS:
        res = sync_pool(pool_key, agy_accounts, dry_run=args.dry_run)
        results[pool_key] = res
        print(f"\n[+] 【{res['pool']}】 同步结果 (总槽位: {res['total']}):")
        if res["added"]:
            print(f"    - 新增账号槽位 ({len(res['added'])} 个): {', '.join(res['added'])}")
        else:
            print("    - 无需新增槽位")
        if res["updated"]:
            print(f"    - 更新/补齐配置 ({len(res['updated'])} 项): {', '.join(res['updated'])}")

    print("\n[*] 全量同步比对完毕。")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""ChatGPT 账号池自动化批量扩充与固化工具
归属于队长技能: chatgpt-account-provisioning
功能:
  从微软账号库 (/home/ubuntu/softwares/antigravity-skills/email_login_cursor/data/accounts.txt) 中
  自动提取未被使用的优质账号，建立独立 CODEX_HOME 目录、注入离线插件市场与授权配置、
  执行实机真实探活，并将可用账号批量入库。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

BASE_DIR = "/home/ubuntu/ai-group-chat"
CHATGPT_DIR = os.path.join(BASE_DIR, "chatgpt")
CONFIG_PATH = os.path.join(CHATGPT_DIR, "config.json")
HOMES_DIR = os.path.join(CHATGPT_DIR, "homes")
GOLDEN_TEMPLATE = os.path.join(HOMES_DIR, "acct-ms01")
ACCOUNTS_TXT_PATH = "/home/ubuntu/softwares/antigravity-skills/email_login_cursor/data/accounts.txt"


def load_current_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"accounts": [], "bindings": {"chatgpt": []}}


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def get_existing_emails(cfg):
    return set(acc.get("email", "").lower() for acc in cfg.get("accounts", []))


def get_existing_acct_ids(cfg):
    return set(acc.get("name", "") for acc in cfg.get("accounts", []))


def parse_ms_accounts():
    if not os.path.exists(ACCOUNTS_TXT_PATH):
        raise FileNotFoundError(f"未找到微软账号源文件: {ACCOUNTS_TXT_PATH}")
    
    accounts = []
    with open(ACCOUNTS_TXT_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("----")]
            if len(parts) >= 3:
                email = parts[0]
                email_pwd = parts[1]
                acc_pwd_note = parts[2].split("#")
                acc_pwd = acc_pwd_note[0].strip()
                note = acc_pwd_note[1].strip() if len(acc_pwd_note) > 1 else ""
                accounts.append({
                    "email": email,
                    "email_password": email_pwd,
                    "account_password": acc_pwd,
                    "note": note
                })
    return accounts


def get_next_ms_id(existing_ids):
    ms_nums = []
    for aid in existing_ids:
        m = re.match(r"^acct-ms(\d+)$", aid)
        if m:
            ms_nums.append(int(m.group(1)))
    next_num = (max(ms_nums) + 1) if ms_nums else 1
    return f"acct-ms{next_num:02d}", next_num


def provision_single_account(acct_id, email, dry_run=False):
    target_dir = os.path.join(HOMES_DIR, acct_id)
    if dry_run:
        print(f"[DRY-RUN] 将创建环境目录: {target_dir} -> {email}")
        return True

    os.makedirs(target_dir, exist_ok=True)
    
    # 复制母本核心结构（跳过大日志）
    if os.path.exists(GOLDEN_TEMPLATE):
        for item in os.listdir(GOLDEN_TEMPLATE):
            if item.endswith(".sqlite-wal") or item.endswith(".sqlite-shm") or item == "logs_2.sqlite":
                continue
            s = os.path.join(GOLDEN_TEMPLATE, item)
            d = os.path.join(target_dir, item)
            if os.path.isdir(s):
                if not os.path.exists(d):
                    shutil.copytree(s, d, symlinks=True)
            else:
                if not os.path.exists(d):
                    shutil.copy2(s, d)

    # 注入 auth.json
    auth_data = {
        "auth_mode": "apikey",
        "OPENAI_API_KEY": "sk-***REMOVED***"
    }
    with open(os.path.join(target_dir, "auth.json"), "w", encoding="utf-8") as f:
        json.dump(auth_data, f, indent=2)

    # 注入规避超时的离线插件市场 config.toml
    config_toml = """model_provider = "examplecorp"
model = "gpt-6.1-sol"
review_model = "gpt-6.1-sol"
model_reasoning_effort = "medium"
model_context_window = 272000
model_auto_compact_token_limit = 272000

[model_providers.examplecorp]
name = "examplecorp"
base_url = "http://llm.example.invalid:9000/v1"
wire_api = "responses"
requires_openai_auth = true
supports_websockets = false

[desktop]
followUpQueueMode = "queue"
appearanceTheme = "dark"

[marketplaces.openai-bundled]
source_type = "local"
source = "/home/ubuntu/.codex/.tmp/bundled-marketplaces/openai-bundled"

[marketplaces.openai-primary-runtime]
source_type = "local"
source = "/home/ubuntu/.cache/codex-runtimes/codex-primary-runtime/plugins/openai-primary-runtime"
"""
    with open(os.path.join(target_dir, "config.toml"), "w", encoding="utf-8") as f:
        f.write(config_toml)

    # 写入沙箱标识
    with open(os.path.join(target_dir, ".sandbox_migration"), "w", encoding="utf-8") as f:
        f.write("ok\n")

    return True


def probe_account(acct_id):
    target_dir = os.path.join(HOMES_DIR, acct_id)
    cmd = ["codex", "run", "--skip-update", "echo 'probe'"]
    env = os.environ.copy()
    env["CODEX_HOME"] = target_dir
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=20)
        return r.returncode == 0
    except Exception as e:
        print(f"账号 {acct_id} 探活异常: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(description="ChatGPT 账号池自动化扩充固化工具")
    parser.add_argument("--batch", type=int, default=5, help="本次扩充账号数量 (默认 5)")
    parser.add_argument("--dry-run", action="store_true", help="演练模式，不实际创建目录或修改配置")
    parser.add_argument("--skip-probe", action="store_true", help="跳过实际 codex 探活命令")
    args = parser.parse_args()

    cfg = load_current_config()
    existing_emails = get_existing_emails(cfg)
    existing_ids = get_existing_acct_ids(cfg)

    all_ms_accounts = parse_ms_accounts()
    candidates = [acc for acc in all_ms_accounts if acc["email"].lower() not in existing_emails]

    print(f"==================================================")
    print(f"微软账号总库总量: {len(all_ms_accounts)} 个")
    print(f"当前池内已有邮箱: {len(existing_emails)} 个")
    print(f"尚待扩充可用候选: {len(candidates)} 个")
    print(f"==================================================")

    if not candidates:
        print("所有微软账号库中的账号均已导入！无需进一步扩充。")
        return

    to_add = candidates[:args.batch]
    print(f"本次计划自动扩充 {len(to_add)} 个账号...")

    added_count = 0
    curr_ids = set(existing_ids)
    for acc in to_add:
        acct_id, _ = get_next_ms_id(curr_ids)
        curr_ids.add(acct_id)
        email = acc["email"]

        print(f"\n正在固化账号: {acct_id} ({email})...")
        ok = provision_single_account(acct_id, email, dry_run=args.dry_run)
        if not ok:
            print(f"创建环境失败: {acct_id}")
            continue

        if not args.dry_run and not args.skip_probe:
            print(f"正在进行实机真实命令探活: {acct_id}...")
            probe_ok = probe_account(acct_id)
            if not probe_ok:
                print(f"⚠️ 警告: {acct_id} 探活未返回 0，跳过入库！")
                continue
            print(f"✅ {acct_id} 实机探活成功通过！")

        # 入库
        if not args.dry_run:
            new_acc_entry = {
                "name": acct_id,
                "email": email,
                "enabled": True,
                "note": f"Microsoft Outlook ({acc.get('note', '')})",
                "plan": "enterprise_api"
            }
            cfg.setdefault("accounts", []).append(new_acc_entry)
            if "bindings" in cfg and "chatgpt" in cfg["bindings"]:
                if acct_id not in cfg["bindings"]["chatgpt"]:
                    cfg["bindings"]["chatgpt"].append(acct_id)
            added_count += 1

    if not args.dry_run and added_count > 0:
        save_config(cfg)
        print(f"\n已成功将 {added_count} 个新账号写入 {CONFIG_PATH}！")
        # 刷新状态表
        print("正在全量同步刷新账号池状态...")
        subprocess.run([sys.executable, os.path.join(CHATGPT_DIR, "accounts.py"), "status"])
        print("\n🎉 自动化扩充与固化全部完成！")


if __name__ == "__main__":
    main()

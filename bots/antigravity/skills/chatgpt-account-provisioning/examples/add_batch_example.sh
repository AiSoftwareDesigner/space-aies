#!/bin/bash
# 自动扩充 5 个微软账号进入 ChatGPT 账号池示例

SCRIPT_PATH="/home/ubuntu/ai-group-chat/agy/skills/chatgpt-account-provisioning/scripts/provision_accounts.py"

echo "=== 步骤 1: 预演检查可用候选账号 ==="
python3 "$SCRIPT_PATH" --batch 5 --dry-run

echo -e "\n=== 步骤 2: 真实执行自动化扩充与实机探活入库 ==="
python3 "$SCRIPT_PATH" --batch 5

echo -e "\n=== 步骤 3: 检查最新账号池状态 ==="
python3 /home/ubuntu/ai-group-chat/chatgpt/accounts.py status

#!/bin/bash
# 串行批量自动登录（慢代理，逐个跑避免带宽互抢）
cd /home/ubuntu/ai-group-chat/chatgptweb || exit 1
ACCTS="${*:-acct8 acct9 acct1 acct7 acct10 acct11 acct12 acct13}"
for a in $ACCTS; do
  echo "===== $(date +%H:%M:%S) START $a ====="
  timeout 900 python3 -u bin/auto_login_slow.py "$a" --timeout 300 2>&1 | grep --line-buffered -vE "^\s*$"
  rc=$?
  echo "===== $(date +%H:%M:%S) END $a rc=$rc ====="
  echo "$a rc=$rc" >> /tmp/login_batch_result.txt
done
echo "ALL DONE"

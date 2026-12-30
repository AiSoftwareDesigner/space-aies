#!/bin/bash
# HARD POLICY: local login/add/relogin needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain login). 雷神禁止。勿在 ECS 装浏览器登录。
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi
# Add one more Antigravity (agy) account to the agy bot pool. No arguments.
#   ~/ai-group-chat/agy/add-account.sh     (or: ./accounts.py login, or the desktop icon)
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
REAL_HOME="${BOTS_REAL_HOME:-$HOME}"
cd "$DIR"
echo "===== 现有 Antigravity 账号 ====="
python3 accounts.py status
ACCT="$(python3 accounts.py _new)" || { echo "创建账号失败"; exit 1; }
H="$DIR/homes/$ACCT"
export https_proxy="${https_proxy:-http://127.0.0.1:7890}" http_proxy="${http_proxy:-http://127.0.0.1:7890}" all_proxy="${all_proxy:-http://127.0.0.1:7890}"
echo
echo "===== 添加新账号 $ACCT ====="
echo "下面是 agy 的登录界面：会自动选「Google OAuth」并在浏览器打开谷歌登录页（链接也会打印出来）。"
echo "用【新的】谷歌账号登录并允许；如果网页给出授权码，复制后粘贴到这里按回车。"
echo "登录成功后会自动继续，不用手动退出。想放弃按 Ctrl+C。"
echo
trap 'true' INT    # Ctrl+C quits the login but this script still cleans up an aborted acctN
python3 "$DIR/login_pty.py" "$ACCT"
trap - INT
stty sane 2>/dev/null
python3 accounts.py _finish "$ACCT"
echo
echo "===== 更新后的账号 ====="
python3 accounts.py status
if [ -n "${AGY_ADD_PAUSE:-}" ]; then read -r -p "按回车关闭窗口…" _; fi

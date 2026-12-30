#!/bin/bash
# HARD POLICY: local login/add/relogin needs AGY_ALLOW_LOCAL_LOGIN=1 (ThinkBook captain login). 雷神禁止。勿在 ECS 装浏览器登录。
if [ "${AGY_ALLOW_LOCAL_LOGIN:-}" != "1" ]; then
  echo "FORBIDDEN: set AGY_ALLOW_LOCAL_LOGIN=1 for ThinkBook captain login; tokens seed to ECS." >&2
  echo "禁止：雷神禁止本机登录。ThinkBook 队长登录需 AGY_ALLOW_LOCAL_LOGIN=1；票种子写 ECS；勿在 ECS 装浏览器登录。" >&2
  exit 1
fi
# Remote variant: like add-account-bg.sh but waits up to 2h and accepts an auth code pasted from another
# computer: write it to homes/<acct>/.agy-login-bin/code.txt. Login URL: homes/<acct>/.agy-login-bin/login-url.txt
DIR="$(cd "$(dirname "$0")" && pwd)"; cd "$DIR"
export AGY_LOGIN_TIMEOUT="${AGY_LOGIN_TIMEOUT:-7200}"
exec "$DIR/add-account-bg.sh"

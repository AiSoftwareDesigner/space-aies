#!/usr/bin/env bash
# 启动 ChatGPT 桌面登录并在 DISPLAY=:0 上打开 Chrome
export DISPLAY=:0
export XAUTHORITY=/run/user/1000/gdm/Xauthority
export http_proxy="http://127.0.0.1:7890"
export https_proxy="http://127.0.0.1:7890"
export all_proxy="http://127.0.0.1:7890"

LOG_FILE="/tmp/codex_login_active.log"
rm -f "$LOG_FILE"

echo "[1/4] 启动 codex login 本地回调监听..."
BROWSER="echo" codex login > "$LOG_FILE" 2>&1 &
CODEX_PID=$!

# 等待 URL 出现
AUTH_URL=""
for i in {1..30}; do
    if grep -q "auth.openai.com/oauth/authorize" "$LOG_FILE" 2>/dev/null; then
        AUTH_URL=$(grep -o 'https://auth.openai.com/oauth/authorize[^ ]*' "$LOG_FILE" | head -1)
        break
    fi
    sleep 0.5
done

if [ -z "$AUTH_URL" ]; then
    echo "[-] 获取授权 URL 失败，查看日志: "
    cat "$LOG_FILE"
    kill $CODEX_PID 2>/dev/null
    exit 1
fi

echo "[2/4] 获取到官方 OAuth 授权链接:"
echo "$AUTH_URL"
echo ""
echo "[3/4] 正在您的桌面 (DISPLAY=:0) 拉起 Chrome 浏览器..."
google-chrome "$AUTH_URL" >/dev/null 2>&1 &

echo "[4/4] 浏览器已在屏幕上打开！等待登录完成回调..."
wait $CODEX_PID
STATUS=$?

echo ""
if [ $STATUS -eq 0 ]; then
    echo "[✓] 桌面 OAuth 授权成功完成！正在自动同步固化入账号池..."
    python3 /home/ubuntu/ai-group-chat/chatgpt/accounts.py sync
else
    echo "[!] codex login 退出，状态码: $STATUS"
    cat "$LOG_FILE"
fi

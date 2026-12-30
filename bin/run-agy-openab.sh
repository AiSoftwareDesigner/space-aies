#!/bin/bash
set -euo pipefail
cd /home/ubuntu/ai-group-chat
export SLACK_BOT_TOKEN="$(tr -d '\n' < /home/ubuntu/ai-group-chat/agy-bot.token)"
export SLACK_APP_TOKEN="$(tr -d '\n' < /home/ubuntu/ai-group-chat/agy-app.token)"
export https_proxy=http://127.0.0.1:7890
export http_proxy=http://127.0.0.1:7890
export all_proxy=http://127.0.0.1:7890
export RUST_LOG=info
exec /home/ubuntu/ai-group-chat/bin/openab run -c /home/ubuntu/ai-group-chat/antigravity.toml

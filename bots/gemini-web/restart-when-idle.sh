#!/bin/bash
# 等 gemini-web1 在途任务跑完再重启，加载新的图文出站整形（最多等 40 分钟）
F=/home/ubuntu/ai-group-chat/geminiweb/state/inflight-gemini-web1.json
for i in $(seq 1 120); do
  n=$(python3 -c "import json;print(len(json.load(open('$F'))))" 2>/dev/null || echo 0)
  [ "$n" = "0" ] && break
  sleep 20
done
systemctl --user restart openab-geminiweb@gemini-web1
echo "restarted $(date) after wait loop $i" >> /home/ubuntu/ai-group-chat/geminiweb/state/restart-when-idle.log

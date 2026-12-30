#!/usr/bin/env bash
set -euo pipefail
ACCT="${1:?usage: open_chatgptweb_donut.sh acctN}"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
BASE="/home/ubuntu/ai-group-chat/chatgptweb"
PORT_FILE="$BASE/ports/chatgptweb_donut_ports.env"
LAUNCH="$BASE/bin/launch_donut_chatgptweb.sh"
UD="$BASE/chatgptweb_donut_profiles/$ACCT/profile"

if [[ ! -d "$UD" ]]; then
  echo "no profile: $UD" >&2
  exit 1
fi
PORT=""
if [[ -f "$PORT_FILE" ]]; then
  PORT=$(awk -F= -v a="$ACCT" '$1==a{print $2;exit}' "$PORT_FILE")
fi
PORT="${PORT:-9600}"

# if already listening on fixed port with this profile, just navigate
already=0
if curl -sf "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
  if pgrep -af "user-data-dir=$UD" | grep -q "remote-debugging-port=${PORT}"; then
    already=1
  fi
fi

if [[ "$already" != "1" ]]; then
  bash "$LAUNCH" "$ACCT" "$PORT" || exit 1
fi

# navigate to chatgpt.com via CDP
python3 - "$PORT" << 'PY'
import json, sys, time, urllib.request, websocket
port=sys.argv[1]
tabs=json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5))
pages=[t for t in tabs if t.get("type")=="page"]
if not pages:
    # open a target
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/json/new?https://chatgpt.com/", method="PUT"), timeout=5)
    time.sleep(1)
    tabs=json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5))
    pages=[t for t in tabs if t.get("type")=="page"]
p=pages[0]
ws=websocket.create_connection(p["webSocketDebuggerUrl"], timeout=15)
mid=0
def call(method, params=None):
    global mid
    mid+=1
    msg={"id":mid,"method":method}
    if params is not None: msg["params"]=params
    ws.send(json.dumps(msg))
    while True:
        d=json.loads(ws.recv())
        if d.get("id")==mid: return d
call("Page.enable")
url=(p.get("url") or "")
if "chatgpt.com" not in url:
    call("Page.navigate", {"url":"https://chatgpt.com/"})
ws.close()
print(f"opened {port} -> chatgpt.com")
PY

echo "OK $ACCT port=$PORT"

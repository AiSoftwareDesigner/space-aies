#!/usr/bin/env bash
# Launch ChatGPT-web Donut physical profile via Wayfern CDP (isolated HOME).
set -euo pipefail
ACCT="${1:?acct name e.g. acct4}"
PORT="${2:-}"
if [[ -z "$PORT" ]]; then
  NUM=$(echo "$ACCT" | tr -cd '0-9')
  PORT=$((9500 + ${NUM:-99}))
fi
# Prefer a live X display; fall back to Xvfb :99 when gdm :0 is gone.
pick_display() {
  local d xa
  for d in "${DISPLAY:-}" :0 :99; do
    [[ -z "$d" ]] && continue
    if [[ "$d" == ":99" ]]; then
      DISPLAY=:99 xdpyinfo >/dev/null 2>&1 && { echo ":99"; return; }
    else
      xa="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
      DISPLAY="$d" XAUTHORITY="$xa" xdpyinfo >/dev/null 2>&1 && { echo "$d"; return; }
    fi
  done
  echo "${DISPLAY:-:99}"
}
DISPLAY="$(pick_display)"
export DISPLAY
if [[ "$DISPLAY" == ":99" ]]; then
  unset XAUTHORITY || true
else
  export XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
fi
echo "launch_donut_chatgptweb display=$DISPLAY" >&2
ISO_HOME="${CHATGPTWEB_DONUT_HOME:-/home/ubuntu/ai-group-chat/chatgptweb/isolation/home}"
mkdir -p "$ISO_HOME"/{.config/Wayfern,.local/share,.local/state,.cache}
export HOME="$ISO_HOME"
export XDG_CONFIG_HOME="$ISO_HOME/.config"
export XDG_DATA_HOME="$ISO_HOME/.local/share"
export XDG_STATE_HOME="$ISO_HOME/.local/state"
export XDG_CACHE_HOME="$ISO_HOME/.cache"
BASE="/home/ubuntu/ai-group-chat/chatgptweb/chatgptweb_donut_profiles"
UD="$BASE/$ACCT/profile"
mkdir -p "$UD"
WAYFERN_ROOT="/home/ubuntu/.local/share/DonutBrowser/binaries/wayfern"
# DonutBrowser replaces the versioned dir in-place; never hardcode a build number.
WAYFERN="$(ls -1d "$WAYFERN_ROOT"/*/chrome "$WAYFERN_ROOT"/*/*/chrome 2>/dev/null | sort -V | tail -n 1 || true)"
if [[ -z "$WAYFERN" || ! -x "$WAYFERN" ]]; then
  echo "wayfern chrome missing under $WAYFERN_ROOT (Donut updated?)" >&2
  exit 1
fi
echo "using wayfern chrome: $WAYFERN" >&2
if [[ ! -f "$ISO_HOME/.config/Wayfern/license-accepted" ]]; then
  "$WAYFERN" --accept-terms-and-conditions >/dev/null 2>&1 || true
fi
# Never kill/replace an existing browser for this profile or port.
python3 - "$UD" "$PORT" <<'SAFE_GUARD'
import pathlib,os,socket,sys
ud=os.path.realpath(sys.argv[1]);port=int(sys.argv[2])
for p in pathlib.Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args=p.read_bytes().split(b'\0')
    except (FileNotFoundError,ProcessLookupError):
        continue
    except PermissionError:
        raise SystemExit("busy: cannot safely inventory processes")
    for a in args:
        if a.startswith(b'--user-data-dir=') and os.path.realpath(os.fsdecode(a.split(b'=',1)[1])) == ud:
            raise SystemExit("busy: this profile already has a browser; refusing replacement")
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
try:s.bind(('127.0.0.1',port))
except OSError:raise SystemExit("busy: debugging port occupied; refusing replacement")
finally:s.close()
SAFE_GUARD
LOG="/tmp/donut_chatgpt_${ACCT}.log"
# Optional MV3 bridge (8792). Off by default — turn on with CHATGPTWEB_LOAD_BRIDGE_EXT=1
# after bridge_server.py is listening. Does not restart existing busy profiles.
EXT_ARGS=()
if [[ "${CHATGPTWEB_LOAD_BRIDGE_EXT:-0}" == "1" ]]; then
  BRIDGE_EXT="${CHATGPTWEB_BRIDGE_EXT_DIR:-/home/ubuntu/ai-group-chat/bots/web-extension-bridge}"
  EXT_ARGS+=(
    --load-extension="$BRIDGE_EXT"
    --disable-features=DisableLoadExtensionCommandLineSwitch
    --enable-unsafe-extension-debugging
  )
  echo "launch_donut_chatgptweb loading bridge ext: $BRIDGE_EXT" >&2
fi
IDENTITY="$UD/wayfern-identity.json"
PERSONA="$UD/wayfern-persona.json"
EXTRA=()
if [[ -f "$IDENTITY" ]]; then
  EXTRA+=(--wayfern-identity-file="$IDENTITY")
fi
if [[ -f "$PERSONA" ]]; then
  EXTRA+=(--wayfern-profile-persona="$PERSONA")
fi
nohup "$WAYFERN" \
  --no-sandbox --disable-dev-shm-usage --ozone-platform=x11 \
  --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 --remote-allow-origins="*" \
  --user-data-dir="$UD" --no-first-run --no-default-browser-check \
  --hide-crash-restore-bubble --password-store=basic --use-mock-keychain \
  --disable-gpu --enable-unsafe-swiftshader \
  --wayfern-profile-label="chatgptweb-${ACCT}" \
  --proxy-server="http://127.0.0.1:7890" \
  "${EXT_ARGS[@]}" \
  "${EXTRA[@]}" \
  "https://chatgpt.com/" \
  >"$LOG" 2>&1 &
BROWSER_PID=$!
START_TICKS=$(python3 - "$BROWSER_PID" <<'PID_IDENTITY'
import pathlib,sys
try:print(pathlib.Path('/proc/'+sys.argv[1]+'/stat').read_text().rsplit(')',1)[1].split()[19])
except (OSError,IndexError):raise SystemExit("new browser exited before identity capture")
PID_IDENTITY
)
echo "started pid=$BROWSER_PID start_ticks=$START_TICKS port=$PORT ud=$UD log=$LOG"
for i in $(seq 1 20); do
  if curl -sf "http://127.0.0.1:${PORT}/json/version" >/tmp/cdp_chatgpt_${ACCT}.json 2>/dev/null; then
    echo "cdp_ready"; cat /tmp/cdp_chatgpt_${ACCT}.json; exit 0
  fi
  sleep 1
done
echo "cdp_timeout"; tail -40 "$LOG"; exit 1

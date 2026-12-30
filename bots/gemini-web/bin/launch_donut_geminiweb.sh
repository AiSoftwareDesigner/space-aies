#!/usr/bin/env bash
# Launch GeminiWeb Donut physical profile via Wayfern CDP.
# Default BASE is geminiweb_donut_profiles (Donut App 一点即登录 SoT).
# Cold-start URL for Donut App metadata MUST be https://gemini.google.com/
# Login-assist (Google ServiceLogin) is opt-in via --login / GEMINIWEB_LOGIN_ASSIST=1.
set -euo pipefail
ACCT=""
PORT=""
MODE="cold"  # cold | login
ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cold) MODE="cold"; shift ;;
    --login|--login-assist) MODE="login"; shift ;;
    --port) PORT="${2:?}"; shift 2 ;;
    -*) echo "unknown flag $1" >&2; exit 2 ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
ACCT="${ARGS[0]:-}"
[[ -n "$ACCT" ]] || { echo "usage: launch_donut_geminiweb.sh <acct> [port] [--cold|--login]" >&2; exit 1; }
if [[ -z "$PORT" ]]; then
  PORT="${ARGS[1]:-}"
fi
if [[ -z "$PORT" ]]; then
  NUM=$(echo "$ACCT" | tr -cd '0-9')
  PORT=$((9600 + ${NUM:-99}))
fi
if [[ "${GEMINIWEB_LOGIN_ASSIST:-0}" == "1" ]]; then
  MODE="login"
fi
# Prefer a live X display; fall back to Xvfb :99 when gdm display is gone.
XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}"
export XAUTHORITY
_pick_display() {
  local cand sock
  # Prefer real seat :1 / Xvfb :99; avoid sunlogin :0 bridge (breaks on RD/EDID).
  for cand in :1 :99 ${DISPLAY:-} :0; do
    [[ -n "$cand" ]] || continue
    sock="/tmp/.X11-unix/X${cand#:}"
    [[ -S "$sock" ]] || continue
    if [[ "$cand" == ":99" ]]; then
      DISPLAY=:99 xdpyinfo >/dev/null 2>&1 && { echo ":99"; return 0; }
    else
      DISPLAY="$cand" XAUTHORITY="$XAUTHORITY" xdpyinfo >/dev/null 2>&1 && { echo "$cand"; return 0; }
    fi
  done
  echo "${DISPLAY:-:0}"
}
export DISPLAY="$(_pick_display)"
echo "launch_donut_geminiweb display=$DISPLAY wayfern-pick" >&2
# Isolated Wayfern HOME so Gemini's free-plan 4-browser quota is independent of ChatGPT/other products.
ISO_HOME="${GEMINIWEB_DONUT_HOME:-/home/ubuntu/ai-group-chat/geminiweb/isolation/home}"
mkdir -p "$ISO_HOME"/{.config/Wayfern,.local/share,.local/state,.cache}
export HOME="$ISO_HOME"
export XDG_CONFIG_HOME="$ISO_HOME/.config"
export XDG_DATA_HOME="$ISO_HOME/.local/share"
export XDG_STATE_HOME="$ISO_HOME/.local/state"
export XDG_CACHE_HOME="$ISO_HOME/.cache"
# Pool default path — do NOT use /data/JianJiaoJi
BASE="/home/ubuntu/ai-group-chat/geminiweb/geminiweb_donut_profiles"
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
# Accept Wayfern T&C once inside this isolated HOME (idempotent).
if [[ ! -f "$ISO_HOME/.config/Wayfern/license-accepted" ]]; then
  "$WAYFERN" --accept-terms-and-conditions >/dev/null 2>&1 || true
fi
# Never evict a browser/port owner or remove profile Singleton locks.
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
if [[ "$MODE" == "login" ]]; then
  START_URL="https://accounts.google.com/ServiceLogin?hl=zh-CN&continue=https://gemini.google.com/app"
else
  START_URL="https://gemini.google.com/app"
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
LOG="/tmp/donut_gemini_${ACCT}.log"
nohup "$WAYFERN" \
  --no-sandbox --disable-dev-shm-usage --ozone-platform=x11 \
  --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 --remote-allow-origins="*" \
  --user-data-dir="$UD" --no-first-run --no-default-browser-check \
  --hide-crash-restore-bubble --password-store=basic --use-mock-keychain \
  --disable-gpu --enable-unsafe-swiftshader \
  --wayfern-profile-label="geminiweb-${ACCT}" \
  --proxy-server="http://127.0.0.1:7890" \
  "${EXTRA[@]}" \
  "$START_URL" \
  >"$LOG" 2>&1 &
BROWSER_PID=$!
START_TICKS=$(python3 - "$BROWSER_PID" <<'PID_IDENTITY'
import pathlib,sys
try:print(pathlib.Path('/proc/'+sys.argv[1]+'/stat').read_text().rsplit(')',1)[1].split()[19])
except (OSError,IndexError):raise SystemExit("new browser exited before identity capture")
PID_IDENTITY
)
echo "started pid=$BROWSER_PID start_ticks=$START_TICKS port=$PORT ud=$UD mode=$MODE start_url=$START_URL log=$LOG"
for i in $(seq 1 20); do
  if curl -sf "http://127.0.0.1:${PORT}/json/version" >/tmp/cdp_gemini_${ACCT}.json 2>/dev/null; then
    echo "cdp_ready"; cat /tmp/cdp_gemini_${ACCT}.json; exit 0
  fi
  sleep 1
done
echo "cdp_timeout"; tail -40 "$LOG"; exit 1

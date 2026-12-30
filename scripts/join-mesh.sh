#!/usr/bin/env bash
# AI Group Chat — Multi-Arch Userspace EasyTier Worker Joiner & Client UI Proxy Installer
# Works without root/sudo on x86_64, aarch64 (ARM64), and armv7 Linux hosts.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ET_VER="${AGUI_EASYTIER_VERSION:-v2.2.4}"
NET_NAME=""
NET_SECRET=""
PEERS="tcp://public.easytier.cn:11010"
VIRTUAL_IP=""
SOCKS_PORT="15890"
RPC_ADDR="127.0.0.1:15888"
LISTEN_PORT="11010"
EXPORT_CIDRS=""
AUTO_EXPORT_LAN=1
ENABLE_UI_PROXY=0
REMOTE_HOST=""
REMOTE_PORT="8090"
TAILSCALE_HOST=""
UI_LISTEN_PORT="8090"
SSH_JUMP=""

usage() {
  cat <<'EOF'
Usage: bash scripts/join-mesh.sh --network-name <NAME> --network-secret <SECRET> [options]

Mesh Options:
  --network-name <NAME>       Virtual mesh network name (from Control Plane WebUI)
  --network-secret <SECRET>   Shared mesh secret (from Control Plane WebUI)
  --peers <CSV>               Comma-separated TCP/WS bootstrap peers (default: tcp://public.easytier.cn:11010)
  --virtual-ip <IPv4>         Static virtual IPv4 (e.g. 10.144.144.2; omit for automatic DHCP -d)
  --socks-port <PORT>         Local userspace SOCKS5 proxy port (default: 15890)
  --listen-port <PORT>        Local TCP peer listener port for LAN P2P hole-punching (default: 11010)
  --export-cidr <CIDR>        Additional subnet CIDR(s) to export via -n (comma-separated)
  --no-export-lan             Disable automatic export of this host's primary LAN IP (/32)

Client WebUI (:8090) Multi-Path Accelerator Options:
  --enable-ui-proxy           Also start local Make-Before-Break :8090 forwarder & asset cache
  --remote-host <IP>          Control plane host LAN IP or EasyTier virtual IP (required with --enable-ui-proxy)
  --remote-port <PORT>        Control plane remote WebUI port (default: 8090)
  --tailscale-host <IP>       Optional Tailscale fallback IP (e.g. 100.x.y.z)
  --ui-listen-port <PORT>     Local browser port to listen on (default: 8090)
  --ssh-jump <USER@HOST>      Optional last-resort SSH jump host for WebUI tunnel fallback
  -h, --help                  Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --network-name) NET_NAME="$2"; shift 2 ;;
    --network-secret) NET_SECRET="$2"; shift 2 ;;
    --peers) PEERS="$2"; shift 2 ;;
    --virtual-ip) VIRTUAL_IP="$2"; shift 2 ;;
    --socks-port) SOCKS_PORT="$2"; shift 2 ;;
    --listen-port) LISTEN_PORT="$2"; shift 2 ;;
    --export-cidr) EXPORT_CIDRS="$2"; shift 2 ;;
    --no-export-lan) AUTO_EXPORT_LAN=0; shift ;;
    --enable-ui-proxy) ENABLE_UI_PROXY=1; shift ;;
    --remote-host) REMOTE_HOST="$2"; shift 2 ;;
    --remote-port) REMOTE_PORT="$2"; shift 2 ;;
    --tailscale-host) TAILSCALE_HOST="$2"; shift 2 ;;
    --ui-listen-port) UI_LISTEN_PORT="$2"; shift 2 ;;
    --ssh-jump) SSH_JUMP="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[join-mesh] Unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

if [ -z "$NET_NAME" ] || [ -z "$NET_SECRET" ]; then
  echo "[join-mesh] Error: --network-name and --network-secret are required." >&2
  usage
  exit 1
fi

if [ "$ENABLE_UI_PROXY" -eq 1 ] && [ -z "$REMOTE_HOST" ]; then
  echo "[join-mesh] Error: --remote-host <MASTER_IP> is required when --enable-ui-proxy is set." >&2
  exit 1
fi

BIN_DIR="$HOME/.local/bin"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$BIN_DIR" "$UNIT_DIR"

ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64) ARCH="x86_64" ;;
  aarch64|arm64) ARCH="aarch64" ;;
  armv7*|armhf) ARCH="armv7" ;;
  *) echo "[join-mesh] Unsupported CPU architecture: $ARCH_RAW" >&2; exit 1 ;;
esac

if [ ! -x "$BIN_DIR/easytier-core" ]; then
  echo "[join-mesh] Downloading EasyTier (${ARCH} ${ET_VER}) to $BIN_DIR ..."
  TMP_ZIP="$(mktemp /tmp/easytier-XXXXXX.zip)"
  URL_MIRROR="https://ghfast.top/https://github.com/EasyTier/EasyTier/releases/download/${ET_VER}/easytier-linux-${ARCH}-${ET_VER}.zip"
  URL_GITHUB="https://github.com/EasyTier/EasyTier/releases/download/${ET_VER}/easytier-linux-${ARCH}-${ET_VER}.zip"
  curl -fL --connect-timeout 8 -m 60 -o "$TMP_ZIP" "$URL_MIRROR" || \
    curl -fL --connect-timeout 8 -m 60 -o "$TMP_ZIP" "$URL_GITHUB"
  python3 - "$TMP_ZIP" "$BIN_DIR" <<'PYUNZIP'
import os, pathlib, sys, zipfile
zf_path, out_dir = sys.argv[1], pathlib.Path(sys.argv[2])
with zipfile.ZipFile(zf_path, "r") as zf:
    for member in zf.namelist():
        name = os.path.basename(member)
        if name in ("easytier-core", "easytier-cli"):
            dst = out_dir / name
            dst.write_bytes(zf.read(member))
            os.chmod(dst, 0o755)
PYUNZIP
  rm -f "$TMP_ZIP"
fi

IP_ARGS="-d"
if [ -n "$VIRTUAL_IP" ]; then
  IP_ARGS="-i $VIRTUAL_IP"
fi

CIDR_ARGS=""
if [ "$AUTO_EXPORT_LAN" -eq 1 ]; then
  LAN_IP="$(ip -4 route get 223.5.5.5 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1 || true)"
  if [ -n "$LAN_IP" ]; then
    CIDR_ARGS="$CIDR_ARGS -n ${LAN_IP}/32"
  fi
fi
if [ -n "$EXPORT_CIDRS" ]; then
  IFS=',' read -r -a EXTRA_ARR <<< "$EXPORT_CIDRS"
  for c in "${EXTRA_ARR[@]}"; do
    c_trimmed="$(echo "$c" | xargs)"
    [ -n "$c_trimmed" ] && CIDR_ARGS="$CIDR_ARGS -n $c_trimmed"
  done
fi

PEER_ARGS=""
IFS=',' read -r -a PEER_ARR <<< "$PEERS"
for p in "${PEER_ARR[@]}"; do
  p_trimmed="$(echo "$p" | xargs)"
  [ -n "$p_trimmed" ] && PEER_ARGS="$PEER_ARGS -p $p_trimmed"
done

EXEC_CMD="$BIN_DIR/easytier-core --no-tun --use-smoltcp $IP_ARGS $CIDR_ARGS --network-name $NET_NAME --network-secret $NET_SECRET $PEER_ARGS --default-protocol tcp --disable-udp-hole-punching --latency-first --multi-thread -l tcp://0.0.0.0:${LISTEN_PORT} -r ${RPC_ADDR} --socks5 ${SOCKS_PORT}"

HAVE_SYSTEMD_USER=0
if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  HAVE_SYSTEMD_USER=1
fi

if [ "$HAVE_SYSTEMD_USER" -eq 1 ]; then
  cat > "$UNIT_DIR/easytier-mesh.service" <<EOF
[Unit]
Description=AI Group Chat EasyTier Userspace TCP Mesh
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$EXEC_CMD
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now easytier-mesh.service
  systemctl --user restart easytier-mesh.service
  if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "${USER:-$(id -un)}" 2>/dev/null || true
  fi
  echo "[join-mesh] Started systemd user service: easytier-mesh.service (SOCKS5 127.0.0.1:${SOCKS_PORT})"
else
  mkdir -p "$HOME/.cache/aigroupchat"
  pkill -f "easytier-core.*--network-name ${NET_NAME}" 2>/dev/null || true
  # shellcheck disable=SC2086
  nohup $EXEC_CMD >> "$HOME/.cache/aigroupchat/easytier-mesh.log" 2>&1 &
  echo "[join-mesh] Started background daemon PID $! (log: ~/.cache/aigroupchat/easytier-mesh.log)"
fi

if [ "$ENABLE_UI_PROXY" -eq 1 ]; then
  PROXY_PY="$SCRIPT_DIR/client_ui_proxy.py"
  if [ ! -f "$PROXY_PY" ]; then
    echo "[join-mesh] Error: $PROXY_PY not found." >&2
    exit 1
  fi
  PROXY_ARGS="--listen-port ${UI_LISTEN_PORT} --remote-host ${REMOTE_HOST} --remote-port ${REMOTE_PORT} --socks-port ${SOCKS_PORT}"
  [ -n "$TAILSCALE_HOST" ] && PROXY_ARGS="$PROXY_ARGS --tailscale-host ${TAILSCALE_HOST}"
  [ -n "$SSH_JUMP" ] && PROXY_ARGS="$PROXY_ARGS --ssh-jump ${SSH_JUMP}"

  if [ "$HAVE_SYSTEMD_USER" -eq 1 ]; then
    cat > "$UNIT_DIR/aigroupchat-ui-proxy.service" <<EOF
[Unit]
Description=AI Group Chat Multi-Path Local WebUI Forwarder & Asset Accelerator (:${UI_LISTEN_PORT})
After=network-online.target easytier-mesh.service

[Service]
Type=simple
ExecStart=$(command -v python3) $PROXY_PY $PROXY_ARGS
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now aigroupchat-ui-proxy.service
    systemctl --user restart aigroupchat-ui-proxy.service
    echo "[join-mesh] Local WebUI accelerator active at http://127.0.0.1:${UI_LISTEN_PORT}"
  else
    mkdir -p "$HOME/.cache/aigroupchat"
    pkill -f "client_ui_proxy.py" 2>/dev/null || true
    # shellcheck disable=SC2086
    nohup python3 "$PROXY_PY" $PROXY_ARGS >> "$HOME/.cache/aigroupchat/ui-proxy.log" 2>&1 &
    echo "[join-mesh] Local WebUI accelerator PID $! active at http://127.0.0.1:${UI_LISTEN_PORT}"
  fi
fi

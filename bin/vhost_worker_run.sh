#!/usr/bin/env bash
# Run a placeable bot on a worker node using synced master tree.
set -euo pipefail
BOT="${1:?bot name: cursor|claude|chatgpt|progress|broadcast}"
# Prefer the master's live tree over NFS; the rsync copy is only a fallback and
# does not see files the master writes after the last vfs-sync.
if [[ -z "${VHOST_HOME:-}" ]]; then
  if mountpoint -q /vhost/workspace; then
    VHOST_HOME=/vhost/workspace
  else
    VHOST_HOME="$HOME/vhost/workspace"
  fi
fi
export VHOST_HOME OPENAB_HOME="$VHOST_HOME"
echo "vhost worker: bot=$BOT root=$VHOST_HOME" >&2
cd "$VHOST_HOME"

case "$BOT" in
  cursor)
    exec "$VHOST_HOME/bin/run-openab.sh" cursor.toml cursor-bot.token cursor-app.token
    ;;
  claude)
    exec "$VHOST_HOME/bin/run-openab.sh" claude.toml claude-bot.token claude-app.token
    ;;
  chatgpt)
    exec "$VHOST_HOME/bin/run-openab.sh" chatgpt.toml chatgpt-bot.token chatgpt-app.token
    ;;
  progress)
    exec python3 "$VHOST_HOME/bin/progress_bar.py"
    ;;
  broadcast)
    exec python3 "$VHOST_HOME/bin/broadcast_fanout.py"
    ;;
  *)
    echo "bot '$BOT' is not placeable (browser/device-local bots stay on master)" >&2
    exit 2
    ;;
esac

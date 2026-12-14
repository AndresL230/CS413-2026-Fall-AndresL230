#!/usr/bin/env bash
# Public deployment of LAMBDA-studio at https://lambda.andresl.dev
#
# Starts, in one terminal:
#   1. the app (server.py, production WSGI server) on 127.0.0.1 only,
#      in HTTPS mode: __Host- cookies with Secure, exact allowed origin;
#   2. the Cloudflare named tunnel that forwards lambda.andresl.dev to it;
#   3. a backup loop (one backup at start, then every BACKUP_EVERY_SECONDS).
# Ctrl-C stops all three. Nothing here contains a credential: the tunnel's
# credentials file lives in ~/.cloudflared/, outside the repository.
#
# Usage (from anywhere):  assigns/10/MySolution/deploy/run-public.sh
set -euo pipefail

MYSOLUTION="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-$MYSOLUTION/.venv/bin/python}"

PUBLIC_ORIGIN="${PUBLIC_ORIGIN:-https://lambda.andresl.dev}"
DEPLOY_DIR="${LAMBDA_DEPLOY_DIR:-$HOME/lambda-studio}"      # outside the repo
TUNNEL_CONFIG="${TUNNEL_CONFIG:-$HOME/.cloudflared/lambda-studio.yml}"
BACKUP_EVERY_SECONDS="${BACKUP_EVERY_SECONDS:-21600}"       # 6 hours
BACKUP_KEEP="${BACKUP_KEEP:-28}"                            # about a week

export STUDIO_HOST=127.0.0.1
export STUDIO_PORT="${STUDIO_PORT:-8000}"
export STUDIO_DB_PATH="$DEPLOY_DIR/data/studio.sqlite3"
export STUDIO_SECURE_COOKIES=1
export STUDIO_ALLOWED_ORIGINS="$PUBLIC_ORIGIN"
# The tunnel connects from 127.0.0.1 for every visitor; Cloudflare puts the
# visitor's address in CF-Connecting-IP. Trusted only from a loopback peer.
export STUDIO_CLIENT_IP_HEADER=CF-Connecting-IP

command -v cloudflared >/dev/null || { echo "cloudflared is not installed (sudo pacman -S cloudflared)" >&2; exit 2; }
command -v curl >/dev/null || { echo "curl is not installed (sudo pacman -S curl)" >&2; exit 2; }
[ -f "$TUNNEL_CONFIG" ] || { echo "missing tunnel config $TUNNEL_CONFIG (see README, Public deployment)" >&2; exit 2; }
[ -x "$PY" ] || { echo "missing virtualenv python $PY (see README, Setup)" >&2; exit 2; }
"$PY" -c 'import waitress' 2>/dev/null || {
  echo "waitress is missing from $PY: run .venv/bin/pip install -r requirements.txt" >&2; exit 2; }
grep -q "127\.0\.0\.1:$STUDIO_PORT\b" "$TUNNEL_CONFIG" ||
  echo "warning: $TUNNEL_CONFIG does not point at http://127.0.0.1:$STUDIO_PORT" >&2
# Something already answering on the port (a dev server left running, say)
# would pass the health check below and be published through the tunnel.
if curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$STUDIO_PORT/"; then
  echo "port $STUDIO_PORT is already in use on 127.0.0.1: stop that server first" >&2; exit 2
fi

umask 077
mkdir -p "$DEPLOY_DIR/data" "$DEPLOY_DIR/backups" "$DEPLOY_DIR/logs"
chmod 700 "$DEPLOY_DIR" "$DEPLOY_DIR/data" "$DEPLOY_DIR/backups" "$DEPLOY_DIR/logs"
cd "$MYSOLUTION"

if [ ! -f "$STUDIO_DB_PATH" ]; then
  "$PY" -m studio_db.admin init --db "$STUDIO_DB_PATH"
fi
"$PY" -m studio_db.admin check --db "$STUDIO_DB_PATH" >/dev/null || {
  echo "integrity check failed for $STUDIO_DB_PATH: not starting. See README, Recovery runbook." >&2; exit 1; }

pids=()
cleanup() {
  local rc=$?
  trap - INT TERM HUP EXIT
  # Newest first: the backup loop, then the tunnel (visitors get Cloudflare's
  # error page instead of a half-stopped app), then the app.
  local i
  for ((i = ${#pids[@]} - 1; i >= 0; i--)); do kill "${pids[i]}" 2>/dev/null || true; done
  wait 2>/dev/null || true
  echo "stopped"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

stamp() { date -u +%Y%m%dT%H%M%SZ; }

"$PY" server.py >>"$DEPLOY_DIR/logs/app.log" 2>&1 &
app_pid=$!
pids+=("$app_pid")
for _ in $(seq 1 60); do
  kill -0 "$app_pid" 2>/dev/null || break
  curl -fsS "http://127.0.0.1:$STUDIO_PORT/api/v1/health" >/dev/null 2>&1 && break
  sleep 0.5
done
if ! kill -0 "$app_pid" 2>/dev/null ||
   ! curl -fsS "http://127.0.0.1:$STUDIO_PORT/api/v1/health" >/dev/null; then
  echo "app did not start; see $DEPLOY_DIR/logs/app.log" >&2; exit 1
fi
echo "$(stamp) app up on http://127.0.0.1:$STUDIO_PORT (loopback only)"

cloudflared tunnel --no-autoupdate --config "$TUNNEL_CONFIG" run >>"$DEPLOY_DIR/logs/tunnel.log" 2>&1 &
pids+=($!)
echo "$(stamp) tunnel started: $PUBLIC_ORIGIN (log: $DEPLOY_DIR/logs/tunnel.log)"

backup_loop() {
  local sleeper=""
  # Stop between backups without leaving an orphaned `sleep` behind. A TERM
  # that arrives during a backup is handled once that backup has finished.
  trap '[ -z "$sleeper" ] || kill "$sleeper" 2>/dev/null; exit 0' TERM
  while true; do
    if "$PY" -m studio_db.admin backup --db "$STUDIO_DB_PATH" --dir "$DEPLOY_DIR/backups" >/dev/null; then
      echo "$(stamp) backup ok"
    else
      echo "$(stamp) BACKUP FAILED" >&2
    fi
    # Keep the newest $BACKUP_KEEP backups. The names hold a UTC timestamp,
    # so name order is time order. `|| true`: an empty directory must not end
    # the loop (set -e and pipefail apply in here too).
    ls -1 "$DEPLOY_DIR"/backups/studio-*.sqlite3 2>/dev/null | sort -r |
      tail -n +"$((BACKUP_KEEP + 1))" | xargs -r rm -f -- || true
    sleep "$BACKUP_EVERY_SECONDS" &
    sleeper=$!
    wait "$sleeper" || true
    sleeper=""
  done
}
backup_loop >>"$DEPLOY_DIR/logs/backup.log" 2>&1 &
pids+=($!)

echo "running; Ctrl-C to stop. Logs in $DEPLOY_DIR/logs/"
wait -n "${pids[@]}" || true
echo "$(stamp) a component exited; stopping the rest (see $DEPLOY_DIR/logs/)" >&2
exit 1

#!/usr/bin/env bash
# Keep deploy/run-public.sh running: restart it whenever it exits.
#
# Used in the Daytona sandbox that serves https://lambda.andresl.dev (see
# README, "Public deployment"). Each run of run-public.sh gets its own
# process group, so when it exits for any reason (a component crashed, it was
# killed) every process it started (app, tunnel, backup loop) is stopped
# before the next run, and nothing stale is left holding port 8000.
#
# Start it detached, so it outlives the shell that started it:
#   setsid nohup assigns/10/MySolution/deploy/keep-running.sh >/dev/null 2>&1 &
# Stop it (and the deployment) with:
#   pkill -TERM -f deploy/keep-running.sh
# Restart only the deployment (the supervisor starts it again):
#   pkill -TERM -f deploy/run-public.sh
#
# Log: $LAMBDA_DEPLOY_DIR/logs/supervisor.log (default ~/lambda-studio).
set -uo pipefail

MYSOLUTION="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="${LAMBDA_DEPLOY_DIR:-$HOME/lambda-studio}"
LOG="$DEPLOY_DIR/logs/supervisor.log"
export PATH="$HOME/.local/bin:$PATH"   # cloudflared lives here in the sandbox

umask 077
mkdir -p "$DEPLOY_DIR/logs"
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { echo "$(stamp) $*" >>"$LOG"; }

child=""
stop() {
  say "supervisor stopping"
  [ -n "$child" ] && kill -TERM -- "-$child" 2>/dev/null
  [ -n "$child" ] && wait "$child" 2>/dev/null
  exit 0
}
trap stop TERM INT HUP

delay=5
while true; do
  say "starting run-public.sh"
  started=$(date +%s)
  setsid "$MYSOLUTION/deploy/run-public.sh" >>"$DEPLOY_DIR/logs/run-public.log" 2>&1 &
  child=$!
  wait "$child"
  rc=$?
  # Whatever is left of that run (if run-public.sh itself was killed hard).
  kill -TERM -- "-$child" 2>/dev/null
  sleep 2 & wait $!
  kill -KILL -- "-$child" 2>/dev/null
  child=""
  # A run that lasted 10 minutes resets the backoff; quick failures back off
  # 5, 10, 20, 40, 60, 60, ... seconds.
  if [ $(( $(date +%s) - started )) -ge 600 ]; then delay=5; fi
  say "run-public.sh exited with status $rc; restarting in ${delay}s"
  sleep "$delay" & wait $!   # interruptible, so a TERM stops us at once
  delay=$(( delay * 2 > 60 ? 60 : delay * 2 ))
done

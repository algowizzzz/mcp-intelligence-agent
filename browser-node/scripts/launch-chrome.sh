#!/usr/bin/env bash
# "Data Entry Browser" — the one thing the end user ever touches.
#
# Opens a SEPARATE Chrome profile with remote control enabled, then starts
# browser-node. The user's normal Chrome, bookmarks and open tabs are untouched.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE="${HOME}/.acme-data-entry-profile"
PORT=9222
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

if [ ! -x "$CHROME" ]; then
  echo "Google Chrome was not found. Install Chrome, then try again." >&2
  exit 1
fi

mkdir -p "$PROFILE"

if curl -s --max-time 1 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
  echo "Data Entry Browser is already open."
else
  echo "Opening the Data Entry Browser…"
  "$CHROME" \
    --remote-debugging-port=${PORT} \
    --user-data-dir="$PROFILE" \
    --no-first-run --no-default-browser-check \
    --restore-last-session \
    "${1:-http://127.0.0.1:8900/invoices}" >/dev/null 2>&1 &
  for _ in $(seq 1 30); do
    curl -s --max-time 1 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1 && break
    sleep 0.4
  done
fi

if curl -s --max-time 1 http://127.0.0.1:3003/health >/dev/null 2>&1; then
  echo "browser-node already running."
else
  echo "Starting browser-node…"
  cd "$HERE"
  nohup .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 3003 \
    > "$HERE/data/browser-node.log" 2>&1 &
  sleep 2
fi

echo
echo "Ready. Control panel:  http://127.0.0.1:3003"

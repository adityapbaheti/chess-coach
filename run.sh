#!/bin/sh
# Start Chess Coach on http://localhost:4242
cd "$(dirname "$0")"
if lsof -iTCP:4242 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Chess Coach is already running: http://localhost:4242"; open http://localhost:4242; exit 0
fi
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q chess; }
command -v stockfish >/dev/null || { echo "Install Stockfish first: brew install stockfish"; exit 1; }
(sleep 1.5 && open http://localhost:4242) &
exec .venv/bin/python server.py

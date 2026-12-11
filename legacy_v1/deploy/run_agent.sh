#!/bin/zsh
# Wrapper used by launchd. Keeps the Mac awake while the agent runs.
cd "$(dirname "$0")/.." || exit 1
source .venv/bin/activate 2>/dev/null
exec caffeinate -i python auto.py "$@"

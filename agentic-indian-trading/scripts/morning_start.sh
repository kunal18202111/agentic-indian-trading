#!/bin/bash
# Kept for compatibility: the morning start now lives in autopilot.sh (start + watchdog + end of day).
exec "$(cd "$(dirname "$0")" && pwd)/autopilot.sh" start

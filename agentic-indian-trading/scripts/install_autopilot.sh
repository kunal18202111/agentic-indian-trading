#!/bin/bash
# Installs the hands-free schedule as launchd agents (your user only, no sudo):
#   08:40 Mon-Fri  autopilot.sh start      every 5 min  autopilot.sh watchdog      15:40 Mon-Fri  autopilot.sh eod
# Run it from the project's FINAL location. macOS blocks launchd jobs from reading ~/Downloads, ~/Desktop and ~/Documents
# ("Operation not permitted" in launchd.err) - that is why the old 09:15 job never ran.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
case "$ROOT" in
  "$HOME/Downloads"*|"$HOME/Desktop"*|"$HOME/Documents"*)
    PROJ="$(cd "$ROOT/.." && pwd)"
    case "$PROJ" in "$HOME/Downloads"|"$HOME/Desktop"|"$HOME/Documents") PROJ="$ROOT";; esac   # never move the whole Downloads folder
    NEW="$HOME/$(basename "$PROJ")"; INNER="${ROOT#"$PROJ"}"
    echo "The project is in a folder macOS protects from background jobs:"; echo "  $ROOT"; echo
    echo "Move it once (nothing inside changes), then run the installer from the new place:"
    echo "  pkill -f 'uvicorn app.main:app'; pkill -f 'next start'"
    echo "  mv \"$PROJ\" \"$NEW\""
    echo "  \"$NEW$INNER/scripts/install_autopilot.sh\""
    exit 1;;
esac
LA="$HOME/Library/LaunchAgents"; mkdir -p "$LA" "$ROOT/research/reports"
chmod +x "$ROOT/scripts/autopilot.sh"
uid=$(id -u)
plist() {   # plist <label> <arg> <schedule-xml>
  cat > "$LA/$1.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$1</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$ROOT/scripts/autopilot.sh</string><string>$2</string></array>
$3
<key>AbandonProcessGroup</key><true/>
<key>StandardOutPath</key><string>$ROOT/research/reports/launchd.out</string>
<key>StandardErrorPath</key><string>$ROOT/research/reports/launchd.err</string>
</dict></plist>
P
  launchctl bootout "gui/$uid/$1" 2>/dev/null || true
  launchctl bootstrap "gui/$uid" "$LA/$1.plist"
  echo "installed $1"
}
weekdays() { local x="<key>StartCalendarInterval</key><array>"; for d in 1 2 3 4 5; do x+="<dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>$1</integer><key>Minute</key><integer>$2</integer></dict>"; done; echo "$x</array>"; }
# retire the old job that could never run
launchctl bootout "gui/$uid/com.kunal.tradingplatform" 2>/dev/null || true
rm -f "$LA/com.kunal.tradingplatform.plist"
plist com.kunal.autopilot.start start "$(weekdays 8 40)"
plist com.kunal.autopilot.watchdog watchdog "<key>StartInterval</key><integer>300</integer>"
plist com.kunal.autopilot.eod eod "$(weekdays 15 40)"
echo
echo "Done. Test now with:  $ROOT/scripts/autopilot.sh start   (log: research/reports/autopilot.log)"
echo "Optional, so a sleeping Mac wakes itself before the open (asks for your Mac password):"
echo "  sudo pmset repeat wakeorpoweron MTWRF 08:35:00"
echo "Keep the Mac on the charger with the lid open during market hours: a closed lid still sleeps it."

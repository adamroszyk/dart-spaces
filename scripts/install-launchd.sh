#!/bin/sh
# macOS: run `dart-spaces serve` in the background, also after a restart (a per-user LaunchAgent).
# Remove: launchctl bootout gui/$(id -u)/com.dartspaces.server && rm ~/Library/LaunchAgents/com.dartspaces.server.plist
set -e
BIN="$(command -v dart-spaces)" || { echo "dart-spaces is not on PATH: install it first"; exit 1; }
PL=~/Library/LaunchAgents/com.dartspaces.server.plist
mkdir -p ~/Library/LaunchAgents ~/dart-spaces
cat > "$PL" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.dartspaces.server</string>
  <key>ProgramArguments</key><array><string>$BIN</string><string>serve</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StandardOutPath</key><string>$HOME/dart-spaces/server.log</string>
  <key>StandardErrorPath</key><string>$HOME/dart-spaces/server.log</string>
</dict></plist>
PLIST
launchctl bootout gui/$(id -u)/com.dartspaces.server 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$PL"
sleep 2; curl -s http://localhost:8765/healthz && echo && echo "running; log: ~/dart-spaces/server.log"

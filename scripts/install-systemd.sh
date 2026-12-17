#!/bin/sh
# Linux: run `dart-spaces serve` as a systemd user service (starts at boot with lingering on).
# Remove: systemctl --user disable --now dart-spaces && rm ~/.config/systemd/user/dart-spaces.service
set -e
BIN="$(command -v dart-spaces)" || { echo "dart-spaces is not on PATH: install it first"; exit 1; }
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/dart-spaces.service <<UNIT
[Unit]
Description=dart spaces server
After=network-online.target
[Service]
ExecStart=$BIN serve
Restart=always
[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now dart-spaces
loginctl enable-linger "$USER" 2>/dev/null || echo "(run 'sudo loginctl enable-linger $USER' to keep it running when logged out)"
sleep 2; curl -s http://localhost:8765/healthz && echo

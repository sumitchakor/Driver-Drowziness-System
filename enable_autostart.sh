#!/bin/bash
# Make the program start automatically every time the Raspberry Pi is switched on.
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"
PYTHON="$DIR/venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="$(command -v python3)"

sudo tee /etc/systemd/system/drowsiness.service > /dev/null <<EOF
[Unit]
Description=Driver drowsiness detection system
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DIR
ExecStart=$PYTHON $DIR/drowsiness.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable drowsiness
sudo systemctl restart drowsiness
echo "Autostart is ON. The system is running now (2 short beeps = ready)."
echo "Live output:   journalctl -u drowsiness -f"
echo "Stop it:       sudo systemctl stop drowsiness"
echo "Turn off:      bash disable_autostart.sh"

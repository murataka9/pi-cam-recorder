#!/bin/bash
set -e

INSTALL_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="pi-cam-recorder"

echo "=== Installing system packages via apt ==="
sudo apt update
sudo apt install -y \
    python3-flask \
    python3-opencv \
    python3-pil \
    python3-apscheduler \
    smbclient

echo ""
echo "=== Creating venv with system site-packages ==="
python3 -m venv --system-site-packages "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/pip" install --quiet gunicorn

echo ""
echo "=== Installing systemd user service ==="
mkdir -p "$HOME/.config/systemd/user"

sed "s|%h/pi-cam-recorder|$INSTALL_DIR|g" \
    "$INSTALL_DIR/$SERVICE_NAME.service" \
    > "$HOME/.config/systemd/user/$SERVICE_NAME.service"

systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
systemctl --user start  "$SERVICE_NAME"

# Enable lingering so the service survives logout
loginctl enable-linger "$USER" 2>/dev/null || true

echo ""
echo "=== Done ==="
echo "Service status: systemctl --user status $SERVICE_NAME"
echo "Logs:           journalctl --user -u $SERVICE_NAME -f"
echo "Stop:           systemctl --user stop $SERVICE_NAME"
echo "Disable:        systemctl --user disable $SERVICE_NAME"

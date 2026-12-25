#!/bin/bash
# Reports this machine's IP address to the ipaddr repository
# (https://github.com/murataka9/ipaddr) on boot and once a day.
#
# Usage: ./install_ipaddr.sh [server-id]   (default: hostname)
set -e

REPO_URL="git@github.com:murataka9/ipaddr.git"
IPADDR_DIR="${IPADDR_DIR:-$HOME/Develop/ipaddr}"
SERVER_ID="${1:-$(hostname)}"
UNIT_DIR="$HOME/.config/systemd/user"

echo "=== Cloning ipaddr into $IPADDR_DIR ==="
if [ ! -d "$IPADDR_DIR/.git" ]; then
    mkdir -p "$(dirname "$IPADDR_DIR")"
    git clone "$REPO_URL" "$IPADDR_DIR"
fi
chmod +x "$IPADDR_DIR/scripts/update_ip.sh"

# update_ip.py commits as this user; git refuses without an identity
git -C "$IPADDR_DIR" config user.name  >/dev/null || git -C "$IPADDR_DIR" config user.name  "$SERVER_ID"
git -C "$IPADDR_DIR" config user.email >/dev/null || git -C "$IPADDR_DIR" config user.email "$SERVER_ID@localhost"

echo ""
echo "=== Installing systemd user timer (server-id: $SERVER_ID) ==="
mkdir -p "$UNIT_DIR"

cat > "$UNIT_DIR/ipaddr.service" <<UNIT
[Unit]
Description=Update local IP info
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$IPADDR_DIR
Environment=IPADDR_SERVER_ID=$SERVER_ID
ExecStart=/bin/bash $IPADDR_DIR/scripts/update_ip.sh --server-id $SERVER_ID
UNIT

cat > "$UNIT_DIR/ipaddr.timer" <<UNIT
[Unit]
Description=Run ipaddr updater daily + on boot

[Timer]
OnBootSec=2min
OnUnitActiveSec=1d
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now ipaddr.timer
loginctl enable-linger "$USER" 2>/dev/null || true

echo ""
echo "=== Reporting IP now ==="
systemctl --user start ipaddr.service || true
journalctl --user -u ipaddr.service -n 15 --no-pager || true

echo ""
echo "=== Done ==="
echo "Timer status: systemctl --user list-timers ipaddr.timer"
echo "Logs:         journalctl --user -u ipaddr.service -f"

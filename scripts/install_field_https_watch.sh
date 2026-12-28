#!/usr/bin/env bash
# Install a systemd *user* timer that runs field_https_refresh.sh at boot and
# every 30 s, so the field HTTPS cert follows the PC across networks / DHCP.
# No root needed. Remove with:  ./scripts/install_field_https_watch.sh --remove
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
NAME="decsi-field-https"

if [[ "${1:-}" == "--remove" ]]; then
  systemctl --user disable --now "${NAME}.timer" 2>/dev/null || true
  rm -f "${UNIT_DIR}/${NAME}.service" "${UNIT_DIR}/${NAME}.timer"
  systemctl --user daemon-reload
  echo "Removed ${NAME} timer."
  exit 0
fi

mkdir -p "${UNIT_DIR}"
cat > "${UNIT_DIR}/${NAME}.service" <<EOF
[Unit]
Description=DECSI field HTTPS: re-sign cert when this PC's IP changes

[Service]
Type=oneshot
ExecStart=${ROOT}/scripts/field_https_refresh.sh
EOF

cat > "${UNIT_DIR}/${NAME}.timer" <<EOF
[Unit]
Description=Check DECSI field HTTPS cert against current IPs

[Timer]
OnBootSec=15s
OnUnitActiveSec=30s
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now "${NAME}.timer"
echo "Installed ${NAME}.timer (logs: journalctl --user -u ${NAME})"

if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]]; then
  echo "Note: the timer runs only while you are logged in. To run it before login:"
  echo "  sudo loginctl enable-linger $USER"
fi

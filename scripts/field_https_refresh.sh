#!/usr/bin/env bash
# Keep the field HTTPS cert valid for whatever IP this PC has right now.
#
# A certificate cannot carry a wildcard IP, so instead this re-signs the server
# leaf with the existing Field CA whenever a host LAN address is missing from
# it, then reloads the nginx container. Tablets trust the CA, not the leaf, so
# nothing has to be reinstalled on them after a DHCP or network change.
#
# Safe to run often (the systemd timer runs it every 30 s): it does nothing
# when every current address is already covered.
#
#   ./scripts/field_https_refresh.sh            # check, regenerate if needed
#   ./scripts/field_https_refresh.sh --force    # always regenerate
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CERT_DIR="${ROOT}/deploy/https/certs"
SERVER_CRT="${CERT_DIR}/field.crt"
CA_KEY="${CERT_DIR}/decsi-field-ca.key"

# shellcheck source=field_https_lib.sh
source "${ROOT}/scripts/field_https_lib.sh"

log() { echo "[field-https] $*"; }

if [[ ! -f "${CA_KEY}" ]]; then
  log "No Field CA in ${CERT_DIR}; run scripts/gen_field_https_certs.sh first."
  exit 1
fi

missing=()
if [[ "${1:-}" == "--force" || ! -f "${SERVER_CRT}" ]]; then
  missing=("(forced)")
else
  sans="$(openssl x509 -in "${SERVER_CRT}" -noout -ext subjectAltName 2>/dev/null | tr ',' '\n' \
          | sed -n 's/^ *IP Address://p')"
  while read -r ip; do
    [[ -z "$ip" ]] && continue
    grep -qxF "$ip" <<< "$sans" || missing+=("$ip")
  done < <(collect_host_ipv4s | sort -u)
  # Re-sign a month before expiry as well.
  openssl x509 -in "${SERVER_CRT}" -noout -checkend $((30 * 86400)) >/dev/null || missing+=("(expiring)")
fi

if [[ ${#missing[@]} -eq 0 ]]; then
  exit 0
fi

log "Not covered: ${missing[*]} — re-signing server cert with the Field CA"
"${ROOT}/scripts/gen_field_https_certs.sh" >/dev/null 2>&1

# Reload nginx if it is running (any compose project name / container name).
cid="$(docker ps -q --filter "label=com.docker.compose.service=nginx" \
        --filter "label=com.docker.compose.project.working_dir=${ROOT}" 2>/dev/null | head -1 || true)"
if [[ -n "$cid" ]]; then
  docker exec "$cid" nginx -s reload >/dev/null 2>&1 && log "nginx reloaded"
else
  log "nginx container not running; new cert will load when it starts"
fi

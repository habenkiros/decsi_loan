#!/usr/bin/env bash
# Put DECSI's own TLS certificate on the production server (docker-compose.prod.yml).
#
# 1. Make a key and a certificate request (CSR) on the server. The key never leaves it:
#      sudo ./scripts/server_cert.sh request loanhub.decsi.com.et
#    Send deploy/nginx/certs/pending/server.csr to DECSI IT (or your CA).
#
# 2. When the certificate comes back, install it:
#      sudo ./scripts/server_cert.sh install /path/to/loanhub.crt [/path/to/ca-chain.crt]
#    This checks the certificate against the pending key and the hostname, keeps a
#    backup of the old one, updates ALLOWED_HOSTS / SITE_URL / CSRF_TRUSTED_ORIGINS
#    in .env, and restarts nginx and web.
#
#    status   shows what the server is serving now.
#
# Already have both key and certificate (e.g. a .pfx exported by IT)? Convert with
#   openssl pkcs12 -in cert.pfx -nocerts -nodes -out key.pem
#   openssl pkcs12 -in cert.pfx -nokeys -out cert.pem
# then:  ./scripts/server_cert.sh install cert.pem --key key.pem
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
CERTS="deploy/nginx/certs"
PENDING="$CERTS/pending"
ENV_FILE=".env"
COMPOSE=(docker compose -f docker-compose.prod.yml)

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }

env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true; }
env_set() {
  local key="$1" val="$2"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    # Replace in place; | is safe as delimiter (hostnames / URLs never contain it).
    sed -i "s|^${key}=.*|${key}=${val}|" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
  fi
}
# Add item to a comma-separated list value if missing.
env_add_item() {
  local key="$1" item="$2" cur
  cur="$(env_get "$key")"
  if [[ ",${cur}," == *",${item},"* ]]; then return 0; fi
  env_set "$key" "${cur:+${cur},}${item}"
}

cert_names() {  # DNS names and IPs in a certificate's SAN
  openssl x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | tr ',' '\n' \
    | sed -n 's/^ *DNS://p; s/^ *IP Address://p'
}

cmd_request() {
  local host="${1:-}"; shift || true
  [[ -n "$host" ]] || die "Usage: $0 request <hostname> [more names...]"
  [[ "$host" =~ ^[A-Za-z0-9.-]+$ && "$host" == *.* ]] || die "'$host' is not a full hostname (e.g. loanhub.decsi.com.et)"
  mkdir -p "$PENDING"; chmod 700 "$PENDING"
  local san="DNS:${host}" n
  for n in "$@"; do
    if [[ "$n" =~ ^[0-9.]+$ ]]; then san+=",IP:${n}"; else san+=",DNS:${n}"; fi
  done
  openssl req -new -nodes -newkey rsa:2048 \
    -keyout "$PENDING/server.key" -out "$PENDING/server.csr" \
    -subj "/CN=${host}/O=DECSI/C=ET" \
    -addext "subjectAltName=${san}" \
    -addext "extendedKeyUsage=serverAuth" >/dev/null 2>&1
  chmod 600 "$PENDING/server.key"
  echo "$host" > "$PENDING/hostname"
  say "Certificate request ready"
  ok "Request: $ROOT/$PENDING/server.csr  (send this to DECSI IT)"
  ok "Key:     $ROOT/$PENDING/server.key  (stays on this server; do not send)"
  echo
  echo "Ask DECSI IT for:"
  echo "  - a DNS record  ${host} -> this server's IP"
  echo "  - a TLS server certificate for ${host} signed from this request,"
  echo "    plus the intermediate/root CA certificates (PEM / Base-64)."
  echo
  cat "$PENDING/server.csr"
}

cmd_install() {
  local crt="${1:-}"; shift || true
  local chain="" key="$PENDING/server.key"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --key) key="$2"; shift 2 ;;
      *) chain="$1"; shift ;;
    esac
  done
  [[ -f "$crt" ]] || die "Usage: $0 install <certificate.crt> [ca-chain.crt] [--key server.key]"
  [[ -f "$key" ]] || die "No key at $key — run '$0 request <hostname>' first, or pass --key"
  [[ -f "$ENV_FILE" ]] || die "No .env here — run this in the Loan Hub install folder"

  say "Checking the certificate"
  TMP_DIR="$(mktemp -d)"; trap 'rm -rf "$TMP_DIR"' EXIT
  local tmp="$TMP_DIR"
  # Accept DER or PEM.
  openssl x509 -in "$crt" -out "$tmp/leaf.pem" 2>/dev/null \
    || openssl x509 -inform der -in "$crt" -out "$tmp/leaf.pem" 2>/dev/null \
    || die "$crt is not a certificate (PEM or DER)"
  [[ "$(openssl x509 -in "$tmp/leaf.pem" -noout -pubkey | openssl sha256)" == \
     "$(openssl pkey -in "$key" -pubout | openssl sha256)" ]] \
    || die "Certificate does not match the key $key (was it issued for a different request?)"
  ok "Matches the key"
  openssl x509 -in "$tmp/leaf.pem" -noout -checkend 0 >/dev/null || die "Certificate has expired"
  ok "Valid until $(openssl x509 -in "$tmp/leaf.pem" -noout -enddate | cut -d= -f2)"

  local host
  host="$(cat "$PENDING/hostname" 2>/dev/null || true)"
  [[ -n "$host" ]] || host="$(cert_names "$tmp/leaf.pem" | grep -v -E '^[0-9.]+$' | head -1)"
  [[ -n "$host" ]] || die "Could not tell the hostname from the certificate"
  cert_names "$tmp/leaf.pem" | grep -qxF "$host" || die "Certificate is not for $host (it covers: $(cert_names "$tmp/leaf.pem" | tr '\n' ' '))"
  ok "Covers $host"

  # Full chain: leaf + intermediates (from the chain file, or whatever else was in the cert file).
  cp "$tmp/leaf.pem" "$tmp/full.pem"
  if [[ -n "$chain" ]]; then
    [[ -f "$chain" ]] || die "No chain file $chain"
    cat "$chain" >> "$tmp/full.pem"
  else
    # Keep any extra certificates bundled after the leaf in the same file.
    awk '/-----BEGIN CERTIFICATE-----/{n++} n>1' "$crt" >> "$tmp/full.pem" || true
  fi
  if openssl verify -untrusted "$tmp/full.pem" "$tmp/leaf.pem" >/dev/null 2>&1; then
    ok "Chain verifies against this server's trusted CAs"
  else
    warn "Chain does not verify against this server's public CA list — normal for a DECSI"
    warn "internal CA. Staff PCs must trust that CA (domain PCs usually do via Group Policy)."
  fi

  say "Installing"
  local stamp; stamp="$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$CERTS/backup"
  [[ -f "$CERTS/server.crt" ]] && cp -p "$CERTS/server.crt" "$CERTS/backup/server.crt.$stamp"
  [[ -f "$CERTS/server.key" ]] && cp -p "$CERTS/server.key" "$CERTS/backup/server.key.$stamp"
  chmod 700 "$CERTS/backup"
  install -m 644 "$tmp/full.pem" "$CERTS/server.crt"
  install -m 600 "$key" "$CERTS/server.key"
  ok "Saved $CERTS/server.crt and server.key (old ones in $CERTS/backup/)"

  say "Updating .env for $host"
  cp -p "$ENV_FILE" "$ENV_FILE.bak.$stamp"
  local port url
  port="$(env_get HTTPS_PORT)"; port="${port:-443}"
  if [[ "$port" == "443" ]]; then url="https://${host}"; else url="https://${host}:${port}"; fi
  env_add_item ALLOWED_HOSTS "$host"
  env_add_item CSRF_TRUSTED_ORIGINS "$url"
  env_set SITE_URL "$url"
  ok "ALLOWED_HOSTS=$(env_get ALLOWED_HOSTS)"
  ok "CSRF_TRUSTED_ORIGINS=$(env_get CSRF_TRUSTED_ORIGINS)"
  ok "SITE_URL=$(env_get SITE_URL)   (backup: $ENV_FILE.bak.$stamp)"

  say "Restarting"
  "${COMPOSE[@]}" up -d web ops-tick >/dev/null
  "${COMPOSE[@]}" restart nginx >/dev/null
  ok "web and nginx restarted"
  rm -f "$PENDING/server.key" "$PENDING/server.csr" "$PENDING/hostname"

  echo
  say "Done. Open ${url}/hub/login/"
  echo "If the name does not open yet, DNS for ${host} is not in place (test: nslookup ${host})."
}

cmd_status() {
  local port; port="$(env_get HTTPS_PORT)"; port="${port:-443}"
  say "Certificate in $CERTS/server.crt"
  if [[ -f "$CERTS/server.crt" ]]; then
    openssl x509 -in "$CERTS/server.crt" -noout -subject -issuer -enddate | sed 's/^/  /'
    echo "  names: $(cert_names "$CERTS/server.crt" | tr '\n' ' ')"
    if [[ "$(openssl x509 -in "$CERTS/server.crt" -noout -subject)" == *"O = DECSI Loan Hub"* ]] \
       && [[ "$(openssl x509 -in "$CERTS/server.crt" -noout -subject | sed 's/subject=//')" == \
             "$(openssl x509 -in "$CERTS/server.crt" -noout -issuer | sed 's/issuer=//')" ]]; then
      warn "This is the temporary self-signed certificate from the installer (browsers show 'Not secure')."
    fi
  else
    warn "none"
  fi
  [[ -f "$PENDING/server.csr" ]] && ok "Pending request for $(cat "$PENDING/hostname"): $ROOT/$PENDING/server.csr"
  say "Served on port $port"
  echo | openssl s_client -connect "127.0.0.1:${port}" 2>/dev/null | openssl x509 -noout -subject -enddate 2>/dev/null | sed 's/^/  /' \
    || warn "nothing answering on 127.0.0.1:${port}"
}

case "${1:-}" in
  request) shift; cmd_request "$@" ;;
  install) shift; cmd_install "$@" ;;
  status)  cmd_status ;;
  *) sed -n 2,20p "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

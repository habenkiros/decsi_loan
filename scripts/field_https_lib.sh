# Shared helpers for field HTTPS scripts (sourced, not run).
# shellcheck shell=bash

is_ipv4() {
  [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
  local a b c d
  IFS=. read -r a b c d <<< "$1"
  [[ "$a" -le 255 && "$b" -le 255 && "$c" -le 255 && "$d" -le 255 ]]
}

is_skipped_iface() {
  case "$1" in
    lo|lo0|docker*|br-*|veth*|virbr*|cni*|flannel*|tun*|utun*|awdl*|llw*|anpi*|tailscale*|zt*|vnet*)
      return 0
      ;;
  esac
  return 1
}

# RFC1918 only — expanding a public /24 would over-claim names on the field CA.
is_private_ipv4() {
  local a b
  IFS=. read -r a b _ _ <<< "$1"
  [[ "$a" == "10" ]] && return 0
  [[ "$a" == "192" && "$b" == "168" ]] && return 0
  [[ "$a" == "172" && "$b" -ge 16 && "$b" -le 31 ]] && return 0
  return 1
}

collect_host_ipv4s() {
  local iface cidr ip
  if command -v ip >/dev/null 2>&1; then
    while read -r iface cidr; do
      [[ -z "${iface:-}" ]] && continue
      is_skipped_iface "$iface" && continue
      ip="${cidr%%/*}"
      is_ipv4 "$ip" && echo "$ip"
    done < <(ip -4 -o addr show scope global 2>/dev/null | awk '{print $2, $4}')
  fi
  if command -v ifconfig >/dev/null 2>&1; then
    # macOS / BSD (and Linux fallback). Skip tunnel / VM bridges by name when possible.
    while read -r iface ip; do
      [[ -z "${iface:-}" || -z "${ip:-}" ]] && continue
      is_skipped_iface "$iface" && continue
      is_ipv4 "$ip" || continue
      [[ "$ip" == "127.0.0.1" ]] && continue
      echo "$ip"
    done < <(ifconfig 2>/dev/null | awk '
      /^[a-zA-Z0-9]/ { iface=$1; sub(/:$/, "", iface) }
      /inet / { ip=$2; sub(/^addr:/, "", ip); print iface, ip }
    ')
  fi
}

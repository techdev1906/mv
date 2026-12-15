#!/usr/bin/env bash
# Vigilante del túnel: relanza cloudflared si muere y registra nuevas URLs.
# Uso: vigilante_tunel.sh <puerto> <archivo-urls>   (debe correr desde el workspace)
set -u
PUERTO_V="${1:-8000}"
URLS_V="${2:-/tmp/tunnel_urls.txt}"

while true; do
  sleep 60
  if ! pgrep -x cloudflared >/dev/null; then
    echo "[vigilante $(date -u +%H:%M:%SZ)] cloudflared murió; relanzando" >&2
    : > cloudflare.log
    cloudflared tunnel --url "http://127.0.0.1:${PUERTO_V}" --no-autoupdate \
      > cloudflare.log 2>&1 &
  fi
  url=$(grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' cloudflare.log 2>/dev/null | head -n1)
  if [ -n "${url}" ] && ! grep -qxF "${url}" "${URLS_V}"; then
    echo "${url}" >> "${URLS_V}"
    echo "[vigilante $(date -u +%H:%M:%SZ)] nueva URL: ${url}" >&2
  fi
done

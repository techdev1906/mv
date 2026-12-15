#!/usr/bin/env bash
# Levanta uvicorn + túnel Cloudflare con reintentos y deja un vigilante
# que relanza el túnel si muere a mitad de job (las URLs nuevas se anotan
# en /tmp/tunnel_urls.txt y en el resumen del job).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
source scripts/_comunes.sh

PUERTO="${PUERTO:-8000}"
ARCHIVO_URLS="/tmp/tunnel_urls.txt"
: > "${ARCHIVO_URLS}"

# ---------------- 1) uvicorn ----------------
log "▶ Arrancando uvicorn en 127.0.0.1:${PUERTO}…"
python -m uvicorn server:app --host 127.0.0.1 --port "${PUERTO}" \
  --log-level warning > uvicorn.log 2>&1 &
UVICORN_PID=$!

listo=""
for _ in $(seq 1 30); do
  if curl -sf -o /dev/null "http://127.0.0.1:${PUERTO}/salud"; then
    listo=1
    break
  fi
  if ! kill -0 "${UVICORN_PID}" 2>/dev/null; then
    break
  fi
  sleep 1
done
if [ -z "${listo}" ]; then
  log "❌ uvicorn no responde en :${PUERTO}"
  cat uvicorn.log || true
  exit 1
fi
log "✅ uvicorn OK en :${PUERTO} (pid ${UVICORN_PID})"

# ---------------- 2) cloudflared ----------------
instalar_cloudflared() {
  local intento
  for intento in 1 2 3; do
    if wget -q -O /tmp/cloudflared.deb \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb" \
      && sudo dpkg -i /tmp/cloudflared.deb >/dev/null 2>&1; then
      log "✅ cloudflared instalado: $(cloudflared --version 2>&1)"
      return 0
    fi
    log "⚠️ Intento ${intento}/3 falló instalando cloudflared"
    sleep 5
  done
  return 1
}
instalar_cloudflared || { log "❌ No se pudo instalar cloudflared"; exit 1; }

esperar_url() {
  # espera hasta 45s a que cloudflared publique la URL en cloudflare.log
  local url
  for _ in $(seq 1 45); do
    url=$(grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' cloudflare.log 2>/dev/null | head -n1)
    if [ -n "${url}" ]; then
      printf '%s' "${url}"
      return 0
    fi
    sleep 1
  done
  return 1
}

levantar_tunnel() {
  local intento url
  for intento in 1 2 3; do
    log "▶ Intento ${intento}/3 de túnel…"
    : > cloudflare.log
    cloudflared tunnel --url "http://127.0.0.1:${PUERTO}" --no-autoupdate \
      > cloudflare.log 2>&1 &
    CF_PID=$!
    if url=$(esperar_url); then
      log "✅ Túnel arriba (pid ${CF_PID}): ${url}"
      printf '%s\n' "${url}" >> "${ARCHIVO_URLS}"
      if [ -n "${GITHUB_ENV:-}" ]; then
        printf 'TUNNEL_URL=%s\n' "${url}" >> "${GITHUB_ENV}"
      fi
      return 0
    fi
    log "⚠️ Sin URL en el intento ${intento}; matando cloudflared y reintentando"
    kill "${CF_PID}" 2>/dev/null || true
    sleep 3
  done
  return 1
}
levantar_tunnel || { log "❌ No se pudo levantar el túnel tras 3 intentos"; cat cloudflare.log || true; exit 1; }

# ---------------- 3) vigilante del túnel ----------------
# Si cloudflared muere a mitad de job, lo relanza y anota la nueva URL.
nohup bash "$(dirname "$0")/vigilante_tunel.sh" "${PUERTO}" "${ARCHIVO_URLS}" \
  > /tmp/vigilante.log 2>&1 &
log "👁 Vigilante del túnel activo"

log ""
log "═══════════════════════════════════════"
log "  URL DE TU TERMINAL WEB:"
log "  $(tail -n1 "${ARCHIVO_URLS}")"
log "═══════════════════════════════════════"

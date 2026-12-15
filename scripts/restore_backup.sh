#!/usr/bin/env bash
# Restaura el último backup desde S3 (si existe) y reconcilia con el repo:
#  - la infraestructura (workflows, scripts, tests, docs) siempre viene de git;
#  - server.py y terminal.html se actualizan si el backup trae la versión
#    antigua (sin el marcador v2), respetando copias modificadas por el usuario.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
source scripts/_comunes.sh

LATEST_URL="${S3_BASE}/${S3_PREFIX}/latest.txt"
log "🔎 Buscando puntero latest: ${LATEST_URL}"

code=$(curl -sS -m 60 -o /tmp/latest.txt -w '%{http_code}' "${LATEST_URL}") || code="000"
log "latest.txt → HTTP ${code}"

if [ "${code}" = "200" ] && [ -s /tmp/latest.txt ]; then
  TAR_NAME=$(tr -d '\r\n ' </tmp/latest.txt)
  case "${TAR_NAME}" in
    *[!A-Za-z0-9._-]*)
      log "⚠️ Nombre de backup inválido (${TAR_NAME}); arrancando limpio"
      exit 0
      ;;
  esac
  log "Backup apuntado: ${TAR_NAME}"

  code2=$(curl -sS -m 600 -o /tmp/backup.tar.gz \
    -w '%{http_code}' "${S3_BASE}/${S3_PREFIX}/${TAR_NAME}") || code2="000"
  log "Descarga tar → HTTP ${code2}"

  if [ "${code2}" = "200" ] && [ -s /tmp/backup.tar.gz ]; then
    if tar -tzf /tmp/backup.tar.gz >/dev/null 2>&1; then
      tar -xzf /tmp/backup.tar.gz --no-same-owner -C "${WS}"
      log "✅ Backup restaurado: ${TAR_NAME} ($(stat -c%s /tmp/backup.tar.gz) bytes)"
    else
      log "⚠️ Backup corrupto; arrancando limpio"
    fi
  else
    log "⚠️ No se pudo descargar el tar apuntado; arrancando limpio"
  fi
else
  log "ℹ️ No hay backup previo; arrancando limpio"
fi

# La infraestructura siempre viene del repo (backups viejos pueden traer
# versiones antiguas de estos archivos).
git checkout -- \
  .github scripts tests \
  README.md requirements.txt requirements-dev.txt .gitignore 2>/dev/null || true

# Actualizar la app si el backup trae la versión antigua (sin marcador v2).
# Si el archivo tiene el marcador (aunque esté modificado), se respeta.
actualizar_si_viejo() {
  local archivo="$1" marcador="$2"
  if [ -f "${archivo}" ] && ! grep -qF "${marcador}" "${archivo}"; then
    git checkout -- "${archivo}"
    log "⬆️ ${archivo} actualizado a la versión del repo"
  fi
}
actualizar_si_viejo server.py    'MV_SERVIDOR_VERSION = "2"'
actualizar_si_viejo terminal.html 'data-mv-version="2"'

exit 0

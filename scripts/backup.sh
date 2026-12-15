#!/usr/bin/env bash
# Crea y sube el backup de estado a S3.
# Importante: latest.txt solo se actualiza si el tar se subió con éxito
# (así un fallo parcial nunca deja un puntero roto).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
source scripts/_comunes.sh

TS=$(date -u +%Y%m%dT%H%M%SZ)
TAR_NAME="estado-${TS}.tar.gz"

crear_tar "${TAR_NAME}" || { log "❌ No se pudo crear el tar"; exit 1; }

if ! subir_s3 "/tmp/${TAR_NAME}" "application/gzip"; then
  log "❌ Fallo subiendo el tar; NO se toca latest.txt"
  exit 1
fi

printf '%s' "${TAR_NAME}" > /tmp/latest.txt
if ! subir_s3 /tmp/latest.txt "text/plain"; then
  log "❌ Fallo subiendo latest.txt"
  exit 1
fi
log "🎯 Backup completo y puntero actualizado"

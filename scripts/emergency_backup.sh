#!/usr/bin/env bash
# Backup de emergencia: mejor esfuerzo, nunca rompe el job.
# latest.txt solo se toca si el tar llegó bien (corrige el bug de la v1).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 0
# shellcheck source=/dev/null
source scripts/_comunes.sh || exit 0

log "🚨 BACKUP DE EMERGENCIA"
TS=$(date -u +%Y%m%dT%H%M%SZ)
TAR_NAME="estado-emerg-${TS}.tar.gz"

if ! crear_tar "${TAR_NAME}"; then
  log "❌ No se pudo crear el tar de emergencia"
  exit 0
fi

if ! subir_s3 "/tmp/${TAR_NAME}" "application/gzip"; then
  log "❌ No se pudo subir el tar; NO se actualiza latest.txt"
  exit 0
fi

printf '%s' "${TAR_NAME}" > /tmp/latest.txt
subir_s3 /tmp/latest.txt "text/plain" || log "❌ No se pudo subir latest.txt (el tar quedó guardado)"
log "🚨 Backup de emergencia completado: ${TAR_NAME}"
exit 0

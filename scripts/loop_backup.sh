#!/usr/bin/env bash
# Mantiene vivo el job hasta INTERVAL (o cerca del timeout del job)
# y luego ejecuta el backup de relevo.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
source scripts/_comunes.sh

INTERVAL="${INTERVAL:-19800}"
JOB_DEADLINE_MIN="${JOB_DEADLINE_MIN:-340}"

START=$(date +%s)
DEADLINE=$((START + JOB_DEADLINE_MIN * 60))
log "⏳ Relé activo: intervalo ${INTERVAL}s, tope ${JOB_DEADLINE_MIN}min"

while :; do
  sleep 60
  now=$(date +%s)
  if [ "${now}" -ge "${DEADLINE}" ]; then
    log "⏰ Cerca del timeout del job; forzando backup"
    break
  fi
  if [ $((now - START)) -ge "${INTERVAL}" ]; then
    log "✅ Intervalo cumplido; preparando backup de relevo"
    break
  fi
done

exec bash "$(dirname "$0")/backup.sh"

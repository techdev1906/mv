#!/usr/bin/env bash
# Funciones comunes para backup/restauración de estado en S3.
# Uso: source "$(dirname "$0")/_comunes.sh"
# Requiere: S3_BASE y S3_PREFIX definidos en el entorno.

WS="${GITHUB_WORKSPACE:-$(pwd)}"

log() { printf '%s\n' "$*"; }

# subir_s3 <archivo-local> <content-type>
# Sube con 3 reintentos; devuelve 0 solo si el S3 responde 2xx.
subir_s3() {
  local archivo="$1" tipo="$2" intento code
  for intento in 1 2 3; do
    code=$(curl -sS -m 600 -o /dev/null -w '%{http_code}' \
      -X PUT -H "Content-Type: ${tipo}" \
      --data-binary "@${archivo}" \
      "${S3_BASE}/${S3_PREFIX}/$(basename "${archivo}")") || code="000"
    case "$code" in
      200|201|204) log "✅ S3: $(basename "${archivo}") subido (HTTP ${code})"; return 0 ;;
      *) log "⚠️  Intento ${intento}/3 falló subiendo $(basename "${archivo}") (HTTP ${code})" ;;
    esac
    sleep 5
  done
  return 1
}

# crear_tar <nombre.tar.gz>
# Comprime el workspace EXCLUYENDO infraestructura del repo (que siempre
# viene de git) y basura transitoria. El estado del usuario (incluido
# .estado/ y .bash_history) SÍ se incluye.
crear_tar() {
  local nombre="$1" ruta="/tmp/${1}"
  tar -czf "${ruta}" -C "${WS}" \
    --exclude='./.git' \
    --exclude='./.github' \
    --exclude='./scripts' \
    --exclude='./tests' \
    --exclude='./README.md' \
    --exclude='./.gitignore' \
    --exclude='./requirements.txt' \
    --exclude='./requirements-dev.txt' \
    --exclude='.venv' \
    --exclude='node_modules' \
    --exclude='__pycache__' \
    --exclude='.pytest_cache' \
    --exclude='*.log' \
    --exclude='*.deb' \
    . || return 1
  log "📦 Backup creado: ${nombre} ($(stat -c%s "${ruta}") bytes)"
  return 0
}

#!/usr/bin/env bash
# Escribe el resumen del job (URLs del túnel, estado) en $GITHUB_STEP_SUMMARY.
set -uo pipefail
RESUMEN="${GITHUB_STEP_SUMMARY:-/dev/null}"

{
  echo "## 🖥 mv-terminal"
  echo
  if [ -s /tmp/tunnel_urls.txt ]; then
    echo "**URL(s) del túnel de este run:**"
    echo
    while IFS= read -r u; do
      [ -n "${u}" ] && echo "- ${u}"
    done < /tmp/tunnel_urls.txt
    echo
    echo "> Si un túnel murió a mitad de run, el vigilante dejó aquí la URL nueva."
  else
    echo "⚠️ Sin URL de túnel en este run (revisa los logs del paso «Levantar servidor y túnel»)."
  fi
  echo
  echo "- Run iniciado: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
  echo "- Próximo relevo programado: cada 5h30m (cron \`30 */5 * * *\`)"
} >> "${RESUMEN}"

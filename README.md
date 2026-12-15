# mv — Terminal web persistente sobre GitHub Actions

[![Pruebas](https://github.com/techdev1906/mv/actions/workflows/tests.yml/badge.svg)](https://github.com/techdev1906/mv/actions/workflows/tests.yml)

Un "mini-VPS" casero: un workflow de GitHub Actions levanta un servidor
FastAPI con una **sesión bash interactiva y persistente**, la expone por un
túnel de Cloudflare y respalda el estado en S3 para que sobreviva entre runs.

## Qué hace

```
┌────────────┐   túnel    ┌──────────────────┐  workflow   ┌──────────────┐
│  tu móvil  │ ─────────▶ │ trycloudflare.com │ ──────────▶ │ runner de GH │
│  / navegador│  wss/https │  (URL pública)    │  5h30m relay│  ubuntu 20G  │
└────────────┘            └──────────────────┘             └──────┬───────┘
                                                                   │ backup
                                                              ┌────▼───────┐
                                                              │ S3 (todus) │
                                                              │ tar + latest│
                                                              └────────────┘
```

- **Terminal real**: sesión bash sobre PTY (`/ws`): `cd` y variables de entorno
  persisten entre comandos, historial con `↑/↓`, autocompletado con `TAB` y
  `Ctrl+C` envía un SIGINT de verdad.
- **Estado persistente**: al terminar cada run (cada 5h30m) se comprime el
  workspace y se sube a S3; el siguiente run lo descarga y restaura. El
  directorio de trabajo (`cwd`) también sobrevive.
- **Relevo continuo**: un cron relanza el workflow cada 5h30m (por debajo del
  límite de 6h/job), con margen para el backup.

## Inicio rápido

1. **Habilita Actions** en la pestaña *Actions* del repo (si es la primera vez).
2. Ejecuta manualmente el workflow **«Servidor Puente Python + Web Terminal»**
   (*Run workflow*) o espera el cron (`30 */5 * * *` UTC).
3. Al arrancar, abre el run en curso y mira el paso **«Levantar servidor y
   túnel»** (o el *Summary* del job): ahí aparece la URL `https://….trycloudflare.com`.
4. Abre esa URL en el navegador: ya tienes la terminal. Escribe `ayuda` para
   ver los atajos.

> La URL del túnel **cambia en cada run** (los rápidos de Cloudflare son
> efímeros). Si el túnel muere a mitad de run, un vigilante lo relanza y la
> nueva URL queda anotada en el resumen del job.

## Configuración

### Secrets (recomendado)

En *Settings → Secrets and variables → Actions*:

| Secret       | Para qué                                                 | Valor por defecto si no existe |
|--------------|----------------------------------------------------------|--------------------------------|
| `TOKEN_WEB`  | Token que la UI envía al servidor                        | `MiTokenSuperSecreto123` ⚠️    |
| `S3_PREFIX`  | Prefijo/carpeta del S3 (ofusca el path)                   | `x7k9m2p4q8w1`                |

**Cambia `TOKEN_WEB` sí o sí**: el valor por defecto es público en el repo.
Como el token se inyecta en tiempo de ejecución (no se editan archivos),
rotarlo solo exige cambiar el Secret.

### Variables de entorno (opcional, en `mv.yml`)

| Variable             | Defecto  | Descripción                                   |
|----------------------|----------|-----------------------------------------------|
| `INTERVAL`           | `19800`  | Segundos de vida por run (5h30m)              |
| `JOB_DEADLINE_MIN`   | `340`    | Margen de seguridad bajo el timeout del job    |
| `PUERTO`             | `8000`   | Puerto local de uvicorn                       |
| `S3_BASE`            | todus.cu | Base del S3 compatible                       |
| `MV_TIMEOUT_EJECUTAR`| `60`     | Timeout de `POST /ejecutar` (s)               |
| `MV_MAX_SALIDA`      | `256 KiB`| Salida máxima de `/ejecutar` antes de truncar |
| `MV_RATE_MAX`        | `60`     | Peticiones por minuto e IP                    |
| `MV_SCROLLBACK`      | `200 KiB`| Historial de scrollback que se reenvía al conectar |

## Qué se guarda y qué no

| Sí se respalda (estado de usuario)      | No se respalda (viene del repo)              |
|-----------------------------------------|-----------------------------------------------|
| Archivos que crees en el workspace      | `.github/` (workflows)                        |
| `server.py` y `terminal.html` modificados* | `scripts/`, `tests/`                      |
| `.estado/` (cwd persistente)            | `README.md`, `requirements*.txt`, `.gitignore` |
| `.bash_history` (historial de bash)     | logs, `.deb`, cachés de Python                |

\* Si el backup trae una versión **antigua sin modificar** de
`server.py`/`terminal.html`, se actualiza sola a la del repo (marcador de
versión). Si tiene el marcador v2 —aunque lo hayas modificado— se respeta tu
copia. Para cambios permanentes en workflows/scripts, haz commit al repo, no
los edites desde la terminal.

## API

| Endpoint        | Método     | Descripción                                            |
|-----------------|------------|--------------------------------------------------------|
| `/`             | GET        | Terminal web (token inyectado al vuelo)                 |
| `/ws`           | WebSocket | Sesión PTY: `auth`, `entrada`, `dimension`, `revivir`   |
| `/ejecutar`     | POST       | `{token, cmd}` → `{status, salida}` (compat v1)         |
| `/matar`        | POST       | `{token}` → termina la sesión (renace al usarla)        |
| `/salud`        | GET        | Versión, uptime, estado de la sesión                   |
| `/sistema`      | GET        | CPU/RAM/disco (requiere cabecera `x-token`)            |

Ejemplo:

```bash
curl -X POST https://TU-TUNNEL.trycloudflare.com/ejecutar \
  -H 'Content-Type: application/json' \
  -d '{"token": "TU_TOKEN", "cmd": "df -h / | tail -1"}'
```

## Pruebas

Tres niveles, todos en CI (workflow *Pruebas*, en cada push):

```bash
# 1) Suite Python: REST, WebSocket, sesión PTY, límites, seguridad
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -v

# 2) Parser ANSI de la UI (sin navegador, extrae el <script> y lo prueba)
node tests/parser_ansi.mjs

# 3) Estáticos
shellcheck scripts/*.sh      # scripts bash
actionlint .github/workflows/*.yml  # sintaxis de workflows
```

También hay un smoke test E2E (`scripts/smoke_ws.py`, fuera de la CI porque
necesita un servidor real): levanta uvicorn y verifica auth, salida en vivo,
persistencia de `cd`, `Ctrl+C` real y morir/renacer.

## Estructura del repo

```
.github/workflows/mv.yml     # workflow principal (relé + túnel + backup)
.github/workflows/tests.yml  # CI: pytest + parser + shellcheck + actionlint
scripts/                     # restore, backup, loop, túnel, vigilante, resumen
server.py                    # FastAPI: PTY + WebSocket + REST
terminal.html                # UI estilo Termux (ANSI, teclas extra, reconexión)
tests/                       # pytest + prueba del parser ANSI
requirements*.txt            # dependencias (runtime y dev)
```

## Seguridad (léelo)

- El token viaja **embebido en la página**: quien tenga la URL del túnel puede
  leer el token del código fuente. La seguridad real es la **oscuridad de la
  URL** del túnel + el token. No uses esto para nada sensible.
- El S3 se escribe y lee **sin autenticación** (solo con prefijo ofuscado):
  quien adivine `S3_PREFIX` puede leer tus backups.
- `POST /ejecutar` y la sesión PTY ejecutan **comandos arbitrarios** en el
  runner. Es una terminal; ese es su propósito.
- GitHub **desactiva los crons tras 60 días sin actividad** en el repo: haz un
  commit (o re-ejecuta el workflow) de vez en cuando.
- ⚠️ Usar Actions como servidor persistente va contra los
  [Términos de Uso de GitHub](https://docs.github.com/es/site-policy/github-terms/github-terms-of-service#5-conduct-restrictions)
  (compute no relacionado con construir/testear el software del repo). Este
  repo es un experimento; GitHub podría advertir, suspender el workflow o la
  cuenta. Úsalo bajo tu responsabilidad.

## Cambios en la v2

- **Sesión PTY persistente** por WebSocket: antes cada comando era un
  subprocess aislado (el `cd` no sobrevivía ni había `Ctrl+C` ni colores).
- **Terminal v2**: render ANSI (16 colores, negrita, `\r`, `\b`, limpiar
  pantalla), barra de estado (conexión + CPU/RAM/disco), barra de teclas
  estilo Termux (ESC/TAB/CTRL+C/flechas/símbolos), reconexión con
  re-attach al scrollback, adaptación de dimensiones.
- **Robustez**: vigilante que relanza el túnel si muere; reintentos en la
  instalación y en las subidas a S3; el backup de emergencia ya no corrompe
  `latest.txt` si el tar falló (bug de la v1).
- **Seguridad**: token con comparación en tiempo constante, límite de tasa por
  IP, cabeceras `nosniff`/`DENY`/`no-referrer`, `docs_url` deshabilitado,
  permisos del workflow reducidos a `contents: read`.
- **Infra**: lógica extraída del YAML a `scripts/` (shellcheck-able), cache
  de pip, timeouts por paso, resumen del job con la URL del túnel.
- **Pruebas**: 27 pruebas pytest + 16 comprobaciones del parser ANSI +
  actionlint + shellcheck, ejecutándose en cada push.

## Licencia

Sin licencia por ahora — el repo es un experimento personal. Si quieres
reutilizar el código, abre un issue y le añadimos una.

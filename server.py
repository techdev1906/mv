"""mv — servidor puente: terminal web persistente sobre GitHub Actions.

Novedades de la versión 2:

- Sesión PTY persistente (bash interactivo) expuesta por WebSocket en ``/ws``:
  ``cd`` y las variables de entorno sobreviven entre comandos, al igual que el
  historial (HISTFILE dentro del workspace). ``Ctrl+C`` llega como SIGINT real.
- Endpoint REST ``/ejecutar`` mantenido por compatibilidad con la versión 1.
- Autenticación por token con comparación en tiempo constante, límite de tasa
  por IP, truncado de salidas y cabeceras de seguridad.
- ``/salud`` y ``/sistema`` para la barra de estado de la interfaz.
- El token se inyecta en la página al servirla: no se editan archivos al
  desplegar (rotar el token solo exige cambiar la variable de entorno).
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import platform
import pty
import secrets
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import time
import warnings
import fcntl
import termios
from collections import deque
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------

MV_SERVIDOR_VERSION = "2"
TOKEN_SECRETO = os.environ.get("TOKEN_WEB") or "__TOKEN_WEB__"

WORKSPACE = (
    os.environ.get("MV_WORKSPACE")
    or os.environ.get("GITHUB_WORKSPACE")
    or os.path.dirname(os.path.abspath(__file__))
)
DIR_ESTADO = os.path.join(WORKSPACE, ".estado")
ARCHIVO_CWD = os.path.join(DIR_ESTADO, "cwd")

TIMEOUT_EJECUTAR = int(os.environ.get("MV_TIMEOUT_EJECUTAR", "60"))
MAX_SALIDA = int(os.environ.get("MV_MAX_SALIDA", str(256 * 1024)))
SCROLLBACK = int(os.environ.get("MV_SCROLLBACK", str(200 * 1024)))
RATE_MAX = int(os.environ.get("MV_RATE_MAX", "60"))
RATE_VENTANA = float(os.environ.get("MV_RATE_VENTANA", "60"))

INICIO = time.time()

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
_log = logging.getLogger("mv-server")


def _token_valido(token: str) -> bool:
    """Comparación en tiempo constante (evita ataques de temporización)."""
    if not TOKEN_SECRETO or TOKEN_SECRETO == "__TOKEN_WEB__":
        _log.warning("TOKEN_WEB sin configurar: usando valor por defecto del archivo")
    return bool(TOKEN_SECRETO) and secrets.compare_digest(
        str(token).encode("utf-8", "replace"), TOKEN_SECRETO.encode("utf-8", "replace")
    )


# ---------------------------------------------------------------------------
# Límite de tasa simple por IP (ventana deslizante en memoria)
# ---------------------------------------------------------------------------

_RATE: dict[str, deque[float]] = {}
_RATE_LOCK = threading.Lock()


def _limitar_tasa(ip: str) -> None:
    ahora = time.monotonic()
    with _RATE_LOCK:
        ventana = _RATE.setdefault(ip, deque())
        while ventana and ahora - ventana[0] > RATE_VENTANA:
            ventana.popleft()
        if len(ventana) >= RATE_MAX:
            raise HTTPException(status_code=429, detail="Demasiadas peticiones")
        ventana.append(ahora)


def _ip_de_peticion(request: Request) -> str:
    return (
        request.headers.get("cf-connecting-ip")
        or (request.client.host if request.client else "?")
    )


# ---------------------------------------------------------------------------
# rcfile de la sesión bash
# ---------------------------------------------------------------------------

_RUTA_RC = os.path.join(tempfile.gettempdir(), f"mv_rc_{os.getpid()}.sh")

_PLANTILLA_RC = """# rc generado por mv-server — configuración de la sesión bash
cd "${MV_CWD_INICIAL:-$HOME}" 2>/dev/null || cd "$HOME" 2>/dev/null || true
export PROMPT_COMMAND='mkdir -p "${MV_DIR_CWD%/*}" 2>/dev/null; pwd > "$MV_DIR_CWD" 2>/dev/null || true'
export PS1='\\[\\e[1;32m\\]\\u@mv\\[\\e[0m\\]:\\[\\e[1;34m\\]\\w\\[\\e[0m\\]\\$ '
export HISTFILE="$HOME/.bash_history" HISTSIZE=5000 HISTFILESIZE=20000
export HISTCONTROL=ignoreboth:erasedups EDITOR=nano
shopt -s histappend checkwinsize 2>/dev/null
alias ll='ls -alF --color=auto'
alias la='ls -A --color=auto'
alias grep='grep --color=auto'
ayuda() {
  printf '%s\\n' "mv v2 — atajos de la terminal:" \
    "  ll / la           listar archivos" \
    "  TAB               autocompletar (bash)" \
    "  Flechas arriba/abajo  historial de comandos" \
    "  Ctrl+C            cortar el comando en curso (tecla o botón)" \
    "  exit              cerrar la sesión (renace sola al teclear)" \
    "  API REST: POST /ejecutar · GET /salud · GET /sistema"
}
echo -e '\\033[1;32mmv v2\\033[0m — terminal persistente lista (escribe \\033[1mayuda\\033[0m)'
"""


def _preparar_rc() -> None:
    try:
        os.makedirs(DIR_ESTADO, exist_ok=True)
        with open(_RUTA_RC, "w", encoding="utf-8") as f:
            f.write(_PLANTILLA_RC)
    except OSError as exc:  # pragma: no cover - solo rompe si /tmp no es escribible
        _log.error("No se pudo escribir el rcfile: %s", exc)


_preparar_rc()


# ---------------------------------------------------------------------------
# Sesión PTY
# ---------------------------------------------------------------------------


class SesionMuerta(Exception):
    """La sesión bash terminó; el gestor la renacerá bajo demanda."""


class SesionPTY:
    """Una sesión bash interactiva sobre un pseudoterminal.

    - Lector en un hilo que publica la salida hacia los suscriptores (WebSockets)
      y mantiene un búfer de scrollback para reconexiones.
    - ``PROMPT_COMMAND`` persiste el directorio de trabajo en ``.estado/cwd``,
      de modo que el cwd sobrevive incluso entre relevos de runner.
    """

    def __init__(self, cols: int = 120, rows: int = 30) -> None:
        self.cols, self.rows = cols, rows
        self.buffer = ""
        self.viva = False
        self.suscriptores: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()
        self.pid = -1

        cwd_inicial = self._leer_cwd_persistido()
        bash = shutil.which("bash") or "/bin/bash"

        # El hijo solo llama a execve (async-signal-safe), así que el aviso
        # de forkpty en procesos multi-hilo no aplica: se silencia.
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*forkpty.*")
            pid, fd = pty.fork()
        if pid == 0:
            # ---- proceso hijo: bash interactivo ----
            try:
                env = dict(os.environ)
                env["TERM"] = "xterm-256color"
                env["HOME"] = WORKSPACE
                env["HISTFILE"] = os.path.join(WORKSPACE, ".bash_history")
                env["MV_DIR_CWD"] = ARCHIVO_CWD
                if cwd_inicial:
                    env["MV_CWD_INICIAL"] = cwd_inicial
                os.execve(bash, [bash, "--rcfile", _RUTA_RC, "-i"], env)
            except Exception:  # pragma: no cover
                os._exit(127)

        self.pid, self.fd = pid, fd
        self.viva = True
        self._ajustar_dimension(cols, rows)
        self._hilo = threading.Thread(
            target=self._bucle_lectura, name=f"mv-pty-{pid}", daemon=True
        )
        self._hilo.start()
        _log.info("Sesión PTY iniciada (pid %s, cwd=%s)", pid, cwd_inicial or WORKSPACE)

    # ---------------- estado persistido ----------------

    @staticmethod
    def _leer_cwd_persistido() -> str:
        try:
            with open(ARCHIVO_CWD, encoding="utf-8") as f:
                ruta = f.read().strip()
            if ruta and os.path.isdir(ruta):
                return ruta
        except OSError:
            pass
        return ""

    # ---------------- API de la sesión ----------------

    def entrada(self, texto: str) -> None:
        """Escribe en el terminal (teclas, incluidas secuencias de control)."""
        if not self.viva:
            raise SesionMuerta()
        datos = texto.encode("utf-8", "replace")
        while datos:
            escrito = os.write(self.fd, datos)
            datos = datos[escrito:]

    def dimension(self, cols: int, rows: int) -> None:
        cols = max(20, min(int(cols), 500))
        rows = max(5, min(int(rows), 300))
        self.cols, self.rows = cols, rows
        self._ajustar_dimension(cols, rows)
        if self.viva:
            try:
                os.kill(self.pid, signal.SIGWINCH)
            except OSError:
                pass

    def _ajustar_dimension(self, cols: int, rows: int) -> None:
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def matar(self) -> None:
        """Termina la sesión (SIGTERM al grupo y SIGKILL de respaldo)."""
        if not self.viva:
            return
        for enviar in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(self.pid), enviar)
            except OSError:
                try:
                    os.kill(self.pid, enviar)
                except OSError:
                    pass
            if enviar == signal.SIGTERM:
                time.sleep(0.3)
        self.viva = False

    def suscribir(self) -> asyncio.Queue:
        cola: asyncio.Queue = asyncio.Queue()
        par = (asyncio.get_running_loop(), cola)
        with self._lock:
            self.suscriptores.add(par)
        return cola

    def desuscribir(self, cola: asyncio.Queue) -> None:
        with self._lock:
            self.suscriptores = {
                par for par in self.suscriptores if par[1] is not cola
            }

    # ---------------- internos ----------------

    def _bucle_lectura(self) -> None:
        try:
            while True:
                try:
                    datos = os.read(self.fd, 65536)
                except OSError:
                    datos = b""
                if not datos:
                    break
                self._publicar(datos.decode("utf-8", "replace"))
        finally:
            self.viva = False
            try:
                os.close(self.fd)
            except OSError:
                pass
            self._difundir(None)  # centinela: sesión terminada
            _log.info("Sesión PTY terminada (pid %s)", self.pid)

    def _publicar(self, texto: str) -> None:
        with self._lock:
            self.buffer += texto
            if len(self.buffer) > SCROLLBACK:
                self.buffer = self.buffer[-SCROLLBACK:]
        self._difundir(texto)

    def _difundir(self, texto: Optional[str]) -> None:
        with self._lock:
            suscriptores = list(self.suscriptores)
        for loop, cola in suscriptores:
            try:
                loop.call_soon_threadsafe(cola.put_nowait, texto)
            except RuntimeError:
                # el loop ya no existe: limpiar suscriptor muerto
                with self._lock:
                    self.suscriptores = {
                        par for par in self.suscriptores if par[1] is not cola
                    }


class GestorSesiones:
    """Mantiene una única sesión compartida; renace bajo demanda."""

    def __init__(self) -> None:
        self.sesion: Optional[SesionPTY] = None
        self._lock = threading.Lock()

    def obtener(self) -> SesionPTY:
        with self._lock:
            if self.sesion is None or not self.sesion.viva:
                self.sesion = SesionPTY()
            return self.sesion

    def cerrar(self) -> None:
        with self._lock:
            sesion, self.sesion = self.sesion, None
        if sesion is not None:
            sesion.matar()


gestor = GestorSesiones()
atexit.register(gestor.cerrar)


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------


class Comando(BaseModel):
    token: str = Field(min_length=1, max_length=500)
    cmd: str = Field(min_length=1, max_length=10_000)


class SoloToken(BaseModel):
    token: str = Field(min_length=1, max_length=500)


# ---------------------------------------------------------------------------
# Aplicación
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _vida(app: FastAPI):
    _log.info(
        "mv-server v%s listo | workspace=%s | python=%s",
        MV_SERVIDOR_VERSION,
        WORKSPACE,
        platform.python_version(),
    )
    yield
    gestor.cerrar()


app = FastAPI(
    title="mv-terminal",
    lifespan=_vida,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def _cabeceras_seguridad(request: Request, call_next):
    respuesta = await call_next(request)
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    respuesta.headers["X-Frame-Options"] = "DENY"
    respuesta.headers["Referrer-Policy"] = "no-referrer"
    return respuesta


def _cargar_terminal_html() -> str:
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "terminal.html")
    with open(ruta, encoding="utf-8") as f:
        html = f.read()
    # Inyección del token en tiempo de ejecución (permite rotarlo sin editar archivos)
    return html.replace("__TOKEN_WEB__", TOKEN_SECRETO)


def _cwd_actual() -> str:
    try:
        with open(ARCHIVO_CWD, encoding="utf-8") as f:
            ruta = f.read().strip()
        if ruta and os.path.isdir(ruta):
            return ruta
    except OSError:
        pass
    return WORKSPACE


# ------------------------- endpoints REST -------------------------


@app.get("/", response_class=HTMLResponse)
def pagina(request: Request):
    _limitar_tasa(_ip_de_peticion(request))
    return HTMLResponse(_cargar_terminal_html())


@app.get("/salud")
def salud(request: Request):
    _limitar_tasa(_ip_de_peticion(request))
    return {
        "ok": True,
        "version": MV_SERVIDOR_VERSION,
        "uptime_s": int(time.time() - INICIO),
        "python": platform.python_version(),
        "sesion_viva": bool(gestor.sesion and gestor.sesion.viva),
        "pid": os.getpid(),
    }


@app.get("/sistema")
def sistema(request: Request):
    _limitar_tasa(_ip_de_peticion(request))
    if not _token_valido(request.headers.get("x-token", "")):
        raise HTTPException(status_code=401, detail="Token incorrecto")
    disco = shutil.disk_usage(WORKSPACE)
    ram_total = ram_libre = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for linea in f:
                if linea.startswith("MemTotal:"):
                    ram_total = int(linea.split()[1]) // 1024
                elif linea.startswith("MemAvailable:"):
                    ram_libre = int(linea.split()[1]) // 1024
    except OSError:
        pass
    try:
        carga = [round(x, 2) for x in os.getloadavg()]
    except OSError:  # pragma: no cover
        carga = []
    return {
        "cpu": os.cpu_count(),
        "carga": carga,
        "ram_total_mb": ram_total,
        "ram_libre_mb": ram_libre,
        "disco_libre_gb": round(disco.free / 2**30, 1),
        "disco_total_gb": round(disco.total / 2**30, 1),
        "host": platform.node(),
        "so": platform.platform(),
        "uptime_s": int(time.time() - INICIO),
    }


@app.post("/ejecutar")
def ejecutar(datos: Comando, request: Request):
    """Ejecuta un comando puntual (compatibilidad con la v1)."""
    _limitar_tasa(_ip_de_peticion(request))
    if not _token_valido(datos.token):
        raise HTTPException(status_code=401, detail="Token incorrecto")
    env = dict(os.environ)
    env["HOME"] = WORKSPACE
    try:
        resultado = subprocess.run(
            datos.cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_EJECUTAR,
            cwd=_cwd_actual(),
            env=env,
        )
        salida = resultado.stdout + resultado.stderr
    except subprocess.TimeoutExpired:
        return {"status": "error", "salida": f"Timeout {TIMEOUT_EJECUTAR}s"}
    except Exception as exc:  # pragma: no cover
        return {"status": "error", "salida": f"{type(exc).__name__}: {exc}"}
    if not salida.strip():
        return {"status": "ok", "salida": "OK"}
    if len(salida) > MAX_SALIDA:
        mitad = MAX_SALIDA // 2
        salida = (
            salida[:mitad]
            + f"\n… [salida truncada: {len(salida)} bytes, límite {MAX_SALIDA}] …\n"
            + salida[-mitad:]
        )
    return {"status": "ok", "salida": salida}


@app.post("/matar")
def matar(datos: SoloToken, request: Request):
    """Termina la sesión bash actual (renace sola al siguiente uso)."""
    _limitar_tasa(_ip_de_peticion(request))
    if not _token_valido(datos.token):
        raise HTTPException(status_code=401, detail="Token incorrecto")
    gestor.cerrar()
    return {"status": "ok", "salida": "sesión terminada"}


# ------------------------- WebSocket -------------------------


async def _reenviar_salida(ws: WebSocket, cola: asyncio.Queue) -> None:
    """Tarea por conexión: envía al cliente lo que publica la sesión."""
    try:
        while True:
            texto = await cola.get()
            if texto is None:
                await ws.send_text(json.dumps({"t": "fin"}))
                return
            await ws.send_text(json.dumps({"t": "salida", "d": texto}))
    except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
        return


@app.websocket("/ws")
async def terminal_socket(ws: WebSocket) -> None:
    await ws.accept()

    ip = ws.client.host if ws.client else "?"
    try:
        _limitar_tasa(f"ws:{ip}")
    except HTTPException:
        await ws.close(code=1013)
        return

    # --- autenticación: la primera página debe ser {"t":"auth", ...} ---
    try:
        primer = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
    except (asyncio.TimeoutError, WebSocketDisconnect, RuntimeError, json.JSONDecodeError):
        await ws.close(code=4001)
        return
    if primer.get("t") != "auth" or not _token_valido(str(primer.get("token", ""))):
        await ws.close(code=4001)
        return
    await ws.send_text(json.dumps({"t": "ok", "v": MV_SERVIDOR_VERSION}))

    sesion = gestor.obtener()
    cola = sesion.suscribir()
    await ws.send_text(json.dumps({"t": "historial", "d": sesion.buffer}))
    tarea = asyncio.create_task(_reenviar_salida(ws, cola))

    try:
        while True:
            try:
                mensaje = await ws.receive_text()
            except (WebSocketDisconnect, RuntimeError):
                return
            try:
                datos = json.loads(mensaje)
            except json.JSONDecodeError:
                continue
            if not isinstance(datos, dict):
                continue

            # Si la sesión murió, renacer y re-adjuntar esta conexión
            if not sesion.viva:
                tarea.cancel()
                sesion.desuscribir(cola)
                sesion = gestor.obtener()
                cola = sesion.suscribir()
                tarea = asyncio.create_task(_reenviar_salida(ws, cola))
                await ws.send_text(json.dumps({"t": "historial", "d": sesion.buffer}))

            tipo = datos.get("t")
            if tipo == "entrada":
                try:
                    sesion.entrada(str(datos.get("d", "")))
                except SesionMuerta:
                    pass  # renacerá en el próximo mensaje
            elif tipo == "dimension":
                try:
                    sesion.dimension(int(datos.get("c", 120)), int(datos.get("f", 30)))
                except (TypeError, ValueError):
                    pass
            elif tipo == "ping":
                await ws.send_text(json.dumps({"t": "pong"}))
    finally:
        tarea.cancel()
        sesion.desuscribir(cola)

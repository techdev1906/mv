"""Pruebas del servidor: REST, WebSocket y sesión PTY."""

import json
import os
import shlex
import time

import pytest
from fastapi.testclient import TestClient

import server

CLIENTE = TestClient(server.app)
TOKEN = server.TOKEN_SECRETO


def _esperar(condicion, timeout=15.0, paso=0.05):
    """Espera (hasta `timeout` s) a que `condicion()` sea verdadera."""
    fin = time.time() + timeout
    while time.time() < fin:
        if condicion():
            return True
        time.sleep(paso)
    return False


@pytest.fixture(autouse=True)
def _limpiar_rate_limit():
    """El limitador de tasa es global: se limpia entre pruebas."""
    server._RATE.clear()
    yield
    server._RATE.clear()


# ---------------------------------------------------------------------------
# Página y salud
# ---------------------------------------------------------------------------


def test_pagina_principal_sirve_terminal_con_token():
    r = CLIENTE.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    # elementos clave de la interfaz
    for marcador in ('id="pantalla"', 'id="entrada"', 'id="teclas"', "/ws"):
        assert marcador in r.text
    # el token debe quedar inyectado (sin el marcador de plantilla)
    assert "__TOKEN_WEB__" not in r.text
    assert TOKEN in r.text


def test_pagina_tiene_cabeceras_seguridad():
    r = CLIENTE.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_salud():
    r = CLIENTE.get("/salud")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["ok"] is True
    assert cuerpo["version"] == server.MV_SERVIDOR_VERSION
    assert cuerpo["uptime_s"] >= 0


# ---------------------------------------------------------------------------
# /sistema
# ---------------------------------------------------------------------------


def test_sistema_sin_token():
    r = CLIENTE.get("/sistema")
    assert r.status_code == 401


def test_sistema_con_token():
    r = CLIENTE.get("/sistema", headers={"x-token": TOKEN})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["cpu"] >= 1
    assert cuerpo["disco_libre_gb"] > 0


# ---------------------------------------------------------------------------
# /ejecutar (compatibilidad v1)
# ---------------------------------------------------------------------------


def test_ejecutar_token_malo():
    r = CLIENTE.post("/ejecutar", json={"token": "incorrecto", "cmd": "echo hola"})
    assert r.status_code == 401


def test_ejecutar_ok():
    r = CLIENTE.post("/ejecutar", json={"token": TOKEN, "cmd": "echo hola-mv"})
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["status"] == "ok"
    assert "hola-mv" in cuerpo["salida"]


def test_ejecutar_salida_vacia_devuelve_ok():
    r = CLIENTE.post("/ejecutar", json={"token": TOKEN, "cmd": "true"})
    assert r.json() == {"status": "ok", "salida": "OK"}


def test_ejecutar_stderr_se_incluye():
    r = CLIENTE.post(
        "/ejecutar", json={"token": TOKEN, "cmd": "echo error-mv >&2"}
    )
    cuerpo = r.json()
    assert cuerpo["status"] == "ok"
    assert "error-mv" in cuerpo["salida"]


def test_ejecutar_comando_largo_se_trunca():
    r = CLIENTE.post(
        "/ejecutar",
        json={"token": TOKEN, "cmd": f"python3 -c \"print('x' * {server.MAX_SALIDA * 2})\""},
    )
    cuerpo = r.json()
    assert cuerpo["status"] == "ok"
    assert "truncada" in cuerpo["salida"]
    assert len(cuerpo["salida"]) < server.MAX_SALIDA * 1.2


def test_ejecutar_timeout(monkeypatch):
    monkeypatch.setattr(server, "TIMEOUT_EJECUTAR", 1)
    r = CLIENTE.post("/ejecutar", json={"token": TOKEN, "cmd": "sleep 10"})
    cuerpo = r.json()
    assert cuerpo["status"] == "error"
    assert "Timeout" in cuerpo["salida"]


def test_ejecutar_comando_vacio_rechazado():
    r = CLIENTE.post("/ejecutar", json={"token": TOKEN, "cmd": ""})
    assert r.status_code == 422


def test_ejecutar_cwd_persistido(tmp_path):
    """El cwd guardado por la sesión PTY se respeta en /ejecutar."""
    # partir limpio y esperar al primer prompt (que dispara PROMPT_COMMAND)
    if os.path.exists(server.ARCHIVO_CWD):
        os.remove(server.ARCHIVO_CWD)
    server.SesionPTY()
    assert _esperar(lambda: os.path.isfile(server.ARCHIVO_CWD))
    time.sleep(0.3)  # margen para escrituras en vuelo del primer prompt
    with open(server.ARCHIVO_CWD, "w", encoding="utf-8") as f:
        f.write(str(tmp_path))
    r = CLIENTE.post("/ejecutar", json={"token": TOKEN, "cmd": "pwd"})
    assert str(tmp_path) in r.json()["salida"]


# ---------------------------------------------------------------------------
# Límite de tasa
# ---------------------------------------------------------------------------


def test_limite_de_tasa(monkeypatch):
    monkeypatch.setattr(server, "RATE_MAX", 2)
    codigos = [
        CLIENTE.get("/salud").status_code for _ in range(4)  # /salud sin token pero limitada
    ]
    assert codigos[0] == 200
    assert codigos[1] == 200
    assert 429 in codigos[2:]


# ---------------------------------------------------------------------------
# Sesión PTY directa
# ---------------------------------------------------------------------------


def test_sesion_pty_ejecuta_y_persiste_cwd(tmp_path):
    s = server.SesionPTY()
    try:
        assert s.viva
        s.entrada("echo MVOK42\n")
        assert _esperar(lambda: "MVOK42" in s.buffer), "no apareció la salida del echo"

        destino = tmp_path / "carpeta_mv"
        destino.mkdir()
        s.entrada(f"cd {shlex.quote(str(destino))}\n")
        assert _esperar(
            lambda: os.path.realpath(f"/proc/{s.pid}/cwd")
            == os.path.realpath(str(destino))
        ), "el cd no persistió en la sesión"

        s.entrada("echo $PWD\n")
        assert _esperar(lambda: str(destino) in s.buffer)
    finally:
        s.matar()
        _esperar(lambda: not s.viva, timeout=10)


def test_sesion_pty_dimension():
    s = server.SesionPTY()
    try:
        s.dimension(100, 40)
        assert (s.cols, s.rows) == (100, 40)
        # límites razonables
        s.dimension(10000, 1)
        assert s.cols <= 500
        assert s.rows >= 5
    finally:
        s.matar()


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------


def test_ws_token_malo_se_rechaza():
    with CLIENTE.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"t": "auth", "token": "incorrecto"}))
        with pytest.raises(Exception):
            ws.receive_text()


def _recibir_hasta(ws, texto, limite=400):
    """Acumula salida del WebSocket hasta que aparece `texto` (sin \\r)."""
    acumulado = ""
    for _ in range(limite):
        m = json.loads(ws.receive_text())
        if m.get("t") == "salida":
            acumulado += m.get("d", "")
            if texto in acumulado.replace("\r", ""):
                return True
        elif m.get("t") == "fin":
            return False
    return False


def test_ws_flujo_completo():
    with CLIENTE.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"t": "auth", "token": TOKEN}))
        m1 = json.loads(ws.receive_text())
        assert m1["t"] == "ok"
        assert m1["v"] == server.MV_SERVIDOR_VERSION

        m2 = json.loads(ws.receive_text())
        assert m2["t"] == "historial"
        assert isinstance(m2["d"], str)

        ws.send_text(json.dumps({"t": "entrada", "d": "echo MVWS9\n"}))
        assert _recibir_hasta(ws, "MVWS9"), "no llegó la salida del comando por el WebSocket"

        ws.send_text(json.dumps({"t": "ping"}))
        respuesta = None
        for _ in range(20):
            m = json.loads(ws.receive_text())
            if m.get("t") == "pong":
                respuesta = m
                break
        assert respuesta is not None


def test_ws_cwd_persiste_entre_comandos():
    """En la sesión PTY el cd sobrevive entre comandos (mejora clave de v2)."""
    with CLIENTE.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"t": "auth", "token": TOKEN}))
        json.loads(ws.receive_text())  # ok
        json.loads(ws.receive_text())  # historial

        ws.send_text(json.dumps({"t": "entrada", "d": "echo INICIOMVDIR\n"}))
        assert _recibir_hasta(ws, "INICIOMVDIR")

        ws.send_text(json.dumps({"t": "entrada", "d": "cd /tmp\n"}))
        ws.send_text(json.dumps({"t": "entrada", "d": "pwd\n"}))
        # el pwd final debe reflejar /tmp (el cd persistió)
        assert _recibir_hasta(ws, "/tmp\n"), "el cd no persistió entre comandos"


# ---------------------------------------------------------------------------
# /matar y renacer  (última prueba: toca la sesión global)
# ---------------------------------------------------------------------------


def test_matar_y_renacer():
    s1 = server.gestor.obtener()
    assert s1.viva

    r = CLIENTE.post("/matar", json={"token": TOKEN})
    assert r.status_code == 200
    assert not s1.viva

    r = CLIENTE.post("/matar", json={"token": "incorrecto"})
    assert r.status_code == 401

    # la sesión renace bajo demanda
    s2 = server.gestor.obtener()
    assert s2 is not s1
    assert s2.viva

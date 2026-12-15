"""Pruebas estáticas de la interfaz (terminal.html)."""

import re
from pathlib import Path

HTML = Path(__file__).resolve().parent.parent / "terminal.html"


def _contenido():
    return HTML.read_text(encoding="utf-8")


def test_el_archivo_existe_y_tiene_version():
    contenido = _contenido()
    assert 'data-mv-version="2"' in contenido
    assert "<!DOCTYPE html>" in contenido


def test_elementos_clave():
    contenido = _contenido()
    for marcador in (
        'id="pantalla"',
        'id="entrada"',
        'id="teclas"',
        'id="barra"',
        'id="estado_txt"',
        'id="sysinfo"',
        'id="prompt"',
    ):
        assert marcador in contenido, f"falta {marcador}"


def test_token_como_marcador_de_plantilla():
    """El token se inyecta al vuelo el servidor; aquí debe estar el marcador."""
    contenido = _contenido()
    assert '__TOKEN_WEB__' in contenido
    assert 'TOKEN  = "__TOKEN_WEB__"' in contenido or 'TOKEN = "__TOKEN_WEB__"' in contenido


def test_conexion_websocket_segura():
    contenido = _contenido()
    assert '"/ws"' in contenido
    assert "wss://" in contenido  # esquema seguro cuando la página va por https


def test_sin_recursos_externos():
    """La UI debe ser autosuficiente (sin CDNs: funciona incluso si hay cortes)."""
    contenido = _contenido()
    assert "<script src" not in contenido
    assert "<link" not in contenido
    urls = re.findall(r"https?://[^\"'\\s]+", contenido)
    assert urls == [], f"recursos externos inesperados: {urls}"


def test_teclas_importantes_disponibles():
    contenido = _contenido()
    for marcador in ('data-k="ctrlc"', 'data-k="tab"', 'data-k="esc"', 'data-k="up"', 'data-k="down"'):
        assert marcador in contenido


def test_secuencias_de_control_correctas():
    contenido = _contenido()
    script = contenido.split("<script>")[1]
    assert '"\\x1b[A"' in script  # flecha arriba
    assert '"\\x03"' in script  # Ctrl+C
    assert '"\\t"' in script  # Tab

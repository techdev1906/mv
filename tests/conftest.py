"""Configuración de pruebas: fija el entorno ANTES de importar server."""

import os

os.environ.setdefault("TOKEN_WEB", "token-de-pruebas")
# Directorio de pruebas aislado del workspace real para no ensuciar el repo
os.environ.setdefault("MV_WORKSPACE", os.path.dirname(os.path.abspath(__file__)))

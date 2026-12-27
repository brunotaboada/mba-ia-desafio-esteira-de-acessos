"""Configuração lida do ambiente e do `.env`."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

POLITICA = RAIZ / "dados" / "politica.json"
BANCO_DA_TRILHA = RAIZ / "var" / "esteira.db"
BANCO_DAS_SESSOES = RAIZ / "var" / "sessoes.db"

MODELO = os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite"
URL_SISTEMAS = os.getenv("NIMBUS_SISTEMAS_URL") or "http://localhost:8100"
URL_DIRETORIO = os.getenv("NIMBUS_DIRETORIO_URL") or "http://localhost:8765/mcp"

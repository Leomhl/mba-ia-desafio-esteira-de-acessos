"""Configuração lida do ambiente (e do `.env` na raiz do projeto)."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

RAIZ = Path(__file__).resolve().parent.parent
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
HOST = "127.0.0.1"
PORTA = 8000


def carregar_env() -> None:
    """O valor preenchido no `.env` vence o do shell; linha vazia não apaga nada."""
    for nome, valor in dotenv_values(RAIZ / ".env").items():
        if valor:
            os.environ[nome] = valor


@dataclass(frozen=True)
class Config:
    modelo: str = field(default_factory=lambda: os.environ.get("ESTEIRA_MODELO") or "gemini-3.5-flash-lite")
    url_sistemas: str = field(
        default_factory=lambda: os.environ.get("NIMBUS_SISTEMAS_URL") or "http://localhost:8100"
    )
    url_diretorio: str = field(
        default_factory=lambda: os.environ.get("NIMBUS_DIRETORIO_URL") or "http://localhost:8765/mcp"
    )
    pasta_dados: Path = field(
        default_factory=lambda: Path(os.environ.get("ESTEIRA_PASTA") or RAIZ / "var" / "esteira")
    )
    # Tentativas de cada ramo antes de desistir do pedido. Com a espera entre
    # elas, o padrão cobre cerca de um minuto de sistema fora do ar.
    tentativas: int = field(default_factory=lambda: int(os.environ.get("ESTEIRA_TENTATIVAS") or "15"))
    limite_http_s: float = field(
        default_factory=lambda: float(os.environ.get("ESTEIRA_LIMITE_HTTP_S") or "30")
    )

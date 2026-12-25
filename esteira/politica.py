"""Aplicação da política de acessos: código puro, sem modelo e sem rede."""

import json
from pathlib import Path
from typing import Any

SISTEMAS = ("email", "github", "chat", "nuvem")

# Nome do bloco da política que alimenta cada sistema.
CHAVES = {"github": "times_github", "chat": "canais", "nuvem": "papeis_nuvem"}

# Conta de e-mail não tem nome de recurso na política, só `true`.
CONTA = "conta"

Acessos = dict[str, list[str]]


def carregar_politica(caminho: Path) -> dict[str, Any]:
    with caminho.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _somar(blocos: list[dict[str, Any]]) -> Acessos:
    acessos: Acessos = {"email": [CONTA] if any(b.get("email") for b in blocos) else []}
    for sistema, chave in CHAVES.items():
        acessos[sistema] = list(dict.fromkeys(item for bloco in blocos for item in bloco.get(chave, [])))
    return acessos


def calcular_plano(politica: dict[str, Any], time: str, nivel: str) -> dict[str, Acessos]:
    """Soma os blocos `todos`, do time e do nível e separa o que é sensível."""
    previstos = _somar(
        [
            politica.get("todos", {}),
            politica.get("por_time", {}).get(time, {}),
            politica.get("por_nivel", {}).get(nivel, {}),
        ]
    )
    sensiveis = _somar([politica.get("sensiveis", {})])
    return {
        "imediatos": {s: [r for r in previstos[s] if r not in sensiveis[s]] for s in SISTEMAS},
        "sensiveis": {s: [r for r in previstos[s] if r in sensiveis[s]] for s in SISTEMAS},
    }


def recursos_da_politica(politica: dict[str, Any]) -> Acessos:
    """Todos os recursos que aparecem em qualquer bloco: o universo do desligamento."""
    return _somar(
        [
            politica.get("todos", {}),
            *politica.get("por_time", {}).values(),
            *politica.get("por_nivel", {}).values(),
            politica.get("sensiveis", {}),
        ]
    )


def em_lista(acessos: Acessos) -> list[dict[str, str]]:
    return [{"sistema": s, "recurso": r} for s in SISTEMAS for r in acessos[s]]

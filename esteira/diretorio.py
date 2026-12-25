"""Consulta ao diretório da Nimbus pelo servidor MCP."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class DiretorioIndisponivel(Exception):
    """O servidor MCP não respondeu ou respondeu erro."""


class Consultas:
    def __init__(self, sessao: ClientSession) -> None:
        self._sessao = sessao

    async def _chamar(self, ferramenta: str, **argumentos: Any) -> dict[str, Any]:
        resultado = await self._sessao.call_tool(ferramenta, argumentos)
        if resultado.isError:
            raise DiretorioIndisponivel(f"{ferramenta} respondeu erro")
        if resultado.structuredContent is not None:
            return resultado.structuredContent
        return json.loads(resultado.content[0].text)

    async def times(self) -> dict[str, str]:
        return {t["id"]: t["nome"] for t in (await self._chamar("listar_times"))["times"]}

    async def time(self, id_time: str) -> dict[str, Any] | None:
        return self._achado(await self._chamar("consultar_time", nome_ou_id=id_time))

    async def cargos_e_niveis(self) -> tuple[dict[str, str], list[str]]:
        dados = await self._chamar("listar_cargos")
        return {c["id"]: c["nome"] for c in dados["cargos"]}, dados["niveis"]

    async def colaborador(self, nome_ou_email: str) -> dict[str, Any] | None:
        return self._achado(await self._chamar("consultar_colaborador", nome_ou_email=nome_ou_email))

    @staticmethod
    def _achado(dados: dict[str, Any]) -> dict[str, Any] | None:
        return dados if dados.get("encontrado") else None


@asynccontextmanager
async def abrir_diretorio(url: str) -> AsyncIterator[Consultas]:
    """Abre uma sessão MCP e traduz qualquer falha de conexão para uma exceção só."""
    try:
        async with streamable_http_client(url) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                yield Consultas(sessao)
    except DiretorioIndisponivel:
        raise
    except Exception as erro:
        raise DiretorioIndisponivel(f"diretório em {url} não respondeu: {erro!r}") from erro

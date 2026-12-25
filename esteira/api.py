"""As quatro rotas do contrato e o comando que sobe a API."""

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from google.adk.models import BaseLlm
from pydantic import BaseModel, StringConstraints

from esteira.agente import modelo_gemini
from esteira.config import HOST, PORTA, Config, carregar_env
from esteira.servico import PedidoInexistente, PendenciaInexistente, RespostaInvalida, Servico


class NovoPedido(BaseModel):
    texto: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NovaResposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


class Acessos(BaseModel):
    criados: list[dict[str, str]]
    revogados: list[dict[str, str]]


class Pedido(BaseModel):
    pedido_id: str
    situacao: str
    pendencia: dict[str, Any] | None
    pedido: dict[str, Any] | None
    acessos: Acessos


class ItemDaTrilha(BaseModel):
    horario: str
    etapa: str
    detalhe: Any


def criar_api(config: Config, modelo: BaseLlm) -> FastAPI:
    @asynccontextmanager
    async def ciclo(app: FastAPI) -> AsyncIterator[None]:
        servico = app.state.servico = Servico(config, modelo)
        servico.retomar_interrompidos()
        yield
        await servico.fechar()

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo)

    for excecao, status, mensagem in (
        (PedidoInexistente, 404, "pedido não encontrado"),
        (PendenciaInexistente, 409, "não existe pendência aberta com esse id nesse pedido"),
        (RespostaInvalida, 422, None),
    ):
        app.add_exception_handler(excecao, _responder_erro(status, mensagem))

    @app.post("/pedidos", status_code=201)
    async def abrir_pedido(corpo: NovoPedido) -> Pedido:
        return await app.state.servico.abrir(corpo.texto)

    @app.get("/pedidos/{pedido_id}")
    async def consultar_pedido(pedido_id: str) -> Pedido:
        return await app.state.servico.consultar(pedido_id)

    @app.post("/pedidos/{pedido_id}/respostas")
    async def responder_pendencia(pedido_id: str, corpo: NovaResposta) -> Pedido:
        return await app.state.servico.responder(pedido_id, corpo.pendencia_id, corpo.resposta)

    @app.get("/pedidos/{pedido_id}/trilha")
    async def consultar_trilha(pedido_id: str) -> list[ItemDaTrilha]:
        return app.state.servico.trilha(pedido_id)

    return app


def _responder_erro(status: int, mensagem: str | None) -> Any:
    async def tratar(_: Request, erro: Exception) -> JSONResponse:
        return JSONResponse(status_code=status, content={"erro": mensagem or str(erro)})

    return tratar


def servir(modelo: BaseLlm, config: Config) -> None:
    # Cada tentativa que falha já fica na trilha; o traceback do ADK só repetiria isso.
    logging.getLogger("google_adk.google.adk.workflow._node_runner").setLevel(logging.CRITICAL)
    uvicorn.run(criar_api(config, modelo), host=HOST, port=PORTA)


def main() -> None:
    carregar_env()
    if not (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")):
        sys.exit("Falta a chave do Gemini: copie .env.example para .env e preencha GOOGLE_API_KEY.")
    config = Config()
    servir(modelo_gemini(config.modelo), config)


if __name__ == "__main__":
    main()

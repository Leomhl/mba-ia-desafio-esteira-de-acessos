"""Liga a API ao Runner do ADK: abre, responde e retoma pedidos."""

import asyncio
import logging
import uuid
from typing import Any

from google.adk.apps import App, ResumabilityConfig
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.adk.sessions.session import Session
from google.genai import types

from esteira.agente import criar_leitor
from esteira.armazem import Armazem
from esteira.auditoria import PluginDeAuditoria
from esteira.config import Config
from esteira.fluxo import criar_fluxo
from esteira.sistemas import Sistemas

logger = logging.getLogger(__name__)

APP = "esteira"
USUARIO = "rh"
# Nome da chamada de função com que o ADK representa um RequestInput pendente.
PEDIDO_DE_ENTRADA = "adk_request_input"


class PedidoInexistente(Exception):
    pass


class PendenciaInexistente(Exception):
    pass


class RespostaInvalida(Exception):
    pass


class Servico:
    def __init__(self, config: Config, modelo: BaseLlm) -> None:
        self._armazem = Armazem(config.pasta_dados / "pedidos.db")
        self._sistemas = Sistemas(config.url_sistemas, self._armazem, config.limite_http_s)
        self._sessoes = SqliteSessionService(str(config.pasta_dados / "sessoes.db"))
        leitor = criar_leitor(modelo)
        self._runner = Runner(
            app=App(
                name=APP,
                root_agent=criar_fluxo(config, leitor, self._armazem, self._sistemas),
                plugins=[PluginDeAuditoria(self._armazem, leitor.name)],
                resumability_config=ResumabilityConfig(is_resumable=True),
            ),
            session_service=self._sessoes,
        )
        self._em_execucao: dict[str, asyncio.Task[None]] = {}

    async def fechar(self) -> None:
        for tarefa in self._em_execucao.values():
            tarefa.cancel()
        await asyncio.gather(*self._em_execucao.values(), return_exceptions=True)
        await self._runner.close()
        await self._sistemas.fechar()
        self._armazem.fechar()

    # Operações da API

    async def abrir(self, texto: str) -> dict[str, Any]:
        pedido_id = uuid.uuid4().hex
        self._armazem.criar_pedido(pedido_id, texto)
        self._iniciar(pedido_id)
        return await self.consultar(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
        self._exigir_pedido(pedido_id)
        pendencia = self._armazem.pendencia_aberta(pedido_id)
        if pendencia is None or pendencia["id"] != pendencia_id:
            raise PendenciaInexistente
        aceita = _validar_resposta(pendencia["tipo"], resposta)
        if not self._armazem.consumir_pendencia(pedido_id, pendencia, aceita):
            raise PendenciaInexistente
        self._iniciar(pedido_id)
        return await self.consultar(pedido_id)

    async def consultar(self, pedido_id: str) -> dict[str, Any]:
        """Espera o processamento em curso: a API nunca mostra um pedido pela metade."""
        self._exigir_pedido(pedido_id)
        if tarefa := self._em_execucao.get(pedido_id):
            # O shield impede que um cliente que desiste da espera interrompa o pedido.
            await asyncio.shield(tarefa)
        pedido = self._exigir_pedido(pedido_id)
        return {
            "pedido_id": pedido_id,
            "situacao": pedido["situacao"],
            "pendencia": self._armazem.pendencia_aberta(pedido_id),
            "pedido": pedido["dados"],
            "acessos": {
                "criados": self._armazem.acessos(pedido_id, "criar"),
                "revogados": self._armazem.acessos(pedido_id, "revogar"),
            },
        }

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        self._exigir_pedido(pedido_id)
        return self._armazem.trilha(pedido_id)

    def retomar_interrompidos(self) -> None:
        """Na subida, continua os pedidos que o processo anterior deixou no meio."""
        for pedido_id in self._armazem.interrompidos():
            self._armazem.registrar(pedido_id, "retomado_apos_reinicio", {})
            self._iniciar(pedido_id)

    def _exigir_pedido(self, pedido_id: str) -> dict[str, Any]:
        pedido = self._armazem.pedido(pedido_id)
        if pedido is None:
            raise PedidoInexistente
        return pedido

    # Execução no Runner

    def _iniciar(self, pedido_id: str) -> None:
        tarefa = asyncio.create_task(self._executar(pedido_id))
        self._em_execucao[pedido_id] = tarefa
        tarefa.add_done_callback(lambda _: self._em_execucao.pop(pedido_id, None))

    async def _executar(self, pedido_id: str) -> None:
        try:
            sessao = await self._sessao(pedido_id)
            async for _ in self._runner.run_async(
                user_id=USUARIO, session_id=pedido_id, **self._proxima_entrada(pedido_id, sessao)
            ):
                pass
            sessao = await self._sessao(pedido_id)
            if entrada := _entrada_pendente(sessao):
                conteudo = {"id": entrada.id, **entrada.args["payload"], "mensagem": entrada.args["message"]}
                self._armazem.abrir_pendencia(pedido_id, conteudo)
            else:
                # `concluir` já encerrou o pedido; se não encerrou, o fluxo parou antes da hora.
                self._armazem.encerrar(pedido_id, "falhou", {"falhas": ["o fluxo terminou sem conclusão"]})
        except Exception as erro:
            logger.exception("pedido %s interrompido por erro", pedido_id)
            self._armazem.encerrar(pedido_id, "falhou", {"falhas": [f"{type(erro).__name__}: {erro}"]})

    def _proxima_entrada(self, pedido_id: str, sessao: Session) -> dict[str, Any]:
        """Decide como chamar o Runner só pelo que está gravado, para valer também após um reinício."""
        entrada = _entrada_pendente(sessao)
        if entrada and (resposta := self._armazem.resposta(entrada.id)):
            parte = types.Part(
                function_response=types.FunctionResponse(
                    id=entrada.id, name=PEDIDO_DE_ENTRADA, response=resposta
                )
            )
            return {"new_message": types.Content(role="user", parts=[parte])}
        if sessao.events:
            # Caiu no meio: o ADK repassa os nós concluídos e reexecuta os que faltam.
            return {"invocation_id": sessao.events[-1].invocation_id}
        texto = self._armazem.pedido(pedido_id)["texto"]
        return {"new_message": types.Content(role="user", parts=[types.Part(text=texto)])}

    async def _sessao(self, pedido_id: str) -> Session:
        chave = {"app_name": APP, "user_id": USUARIO, "session_id": pedido_id}
        return await self._sessoes.get_session(**chave) or await self._sessoes.create_session(**chave)


def _entrada_pendente(sessao: Session) -> types.FunctionCall | None:
    """O último RequestInput da sessão que ainda não recebeu resposta."""
    respondidas = {r.id for e in sessao.events for r in e.get_function_responses()}
    pendentes = [
        c
        for e in sessao.events
        for c in e.get_function_calls()
        if c.name == PEDIDO_DE_ENTRADA and c.id not in respondidas
    ]
    return pendentes[-1] if pendentes else None


def _validar_resposta(tipo: str, resposta: dict[str, Any]) -> dict[str, Any]:
    if tipo == "aprovacao":
        if not isinstance(resposta.get("aprovado"), bool):
            raise RespostaInvalida('responda com {"aprovado": true} ou {"aprovado": false}')
        return {"aprovado": resposta["aprovado"]}
    texto = resposta.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise RespostaInvalida('responda com {"texto": "..."}')
    return {"texto": texto}

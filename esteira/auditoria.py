"""Plugin do ADK que leva para a trilha o que acontece dentro do Runner.

As chamadas aos sistemas, o pedido estruturado, as pendências e as respostas são
gravados por quem as executa, junto com a mudança de estado. O plugin cobre o que
só o Runner vê: o que o modelo leu e os erros do modelo e dos nós.
"""

from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins.base_plugin import BasePlugin

from esteira.armazem import Armazem


class PluginDeAuditoria(BasePlugin):
    def __init__(self, armazem: Armazem, agente: str) -> None:
        super().__init__(name="auditoria")
        self._armazem = armazem
        self._agente = agente

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> None:
        pedido_id = invocation_context.session.id
        no = (event.node_info.path or "").split("/")[-1].split("@")[0]
        # O evento do agente chega com o caminho do nó dele, sem passar por saída de nó do grafo.
        if no == self._agente and event.content and event.content.parts and not event.partial:
            texto = "".join(p.text or "" for p in event.content.parts if not p.thought)
            self._registrar(pedido_id, "leitura_do_modelo", {"agente": no, "resposta": texto})
        if event.error_code:
            erro = {"no": no, "erro": event.error_code, "mensagem": event.error_message}
            self._registrar(pedido_id, "erro_no_fluxo", erro)

    def _registrar(self, pedido_id: str, etapa: str, detalhe: dict[str, Any]) -> None:
        self._armazem.registrar(pedido_id, etapa, detalhe)

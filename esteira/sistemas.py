"""Cliente dos quatro sistemas e a garantia de que cada acesso acontece uma vez só.

A regra é a mesma para os quatro: consultar antes de escrever e, depois de um
erro, consultar de novo antes de repetir. As consultas mostram o efeito real,
então uma chamada que gravou e respondeu erro não é repetida. No chat a chave de
idempotência cobre também a repetição que a consulta não enxergaria.
"""

import asyncio
from collections import defaultdict
from typing import Any
from urllib.parse import quote

import httpx

from esteira.armazem import Armazem, agora
from esteira.politica import CONTA, SISTEMAS, Acessos


class SistemaIndisponivel(Exception):
    """Falha passageira: vale tentar de novo."""

    def __init__(self, mensagem: str, houve_resposta: bool = True) -> None:
        super().__init__(mensagem)
        self.houve_resposta = houve_resposta


class ChamadaRecusada(Exception):
    """O sistema recusou a chamada: repetir não muda o resultado."""


class Sistemas:
    def __init__(self, url: str, armazem: Armazem, limite_s: float) -> None:
        self._http = httpx.AsyncClient(base_url=url, timeout=limite_s)
        self._armazem = armazem
        # Consultar e escrever só é seguro se ninguém escrever no meio: dois
        # pedidos para a mesma pessoa se revezam em cada sistema.
        self._travas: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def fechar(self) -> None:
        await self._http.aclose()

    # Chamadas HTTP, todas registradas na trilha

    async def _chamar(
        self,
        pedido_id: str,
        sistema: str,
        metodo: str,
        caminho: str,
        aceitos: tuple[int, ...],
        **opcoes: Any,
    ) -> httpx.Response:
        detalhe: dict[str, Any] = {
            "sistema": sistema,
            "chamada": f"{metodo} {caminho}",
            "corpo": opcoes.get("json"),
            "inicio": agora(),
        }
        try:
            resposta = await self._http.request(metodo, caminho, **opcoes)
        except httpx.TransportError as erro:
            detalhe |= {"fim": agora(), "status": None, "resultado": f"sem resposta: {erro!r}"}
            self._armazem.registrar(pedido_id, "chamada_sistema", detalhe)
            raise SistemaIndisponivel(f"{sistema} não respondeu", houve_resposta=False) from erro
        detalhe |= {
            "fim": agora(),
            "status": resposta.status_code,
            "resultado": resposta.json() if resposta.content else None,
        }
        self._armazem.registrar(pedido_id, "chamada_sistema", detalhe)
        if resposta.status_code >= 500 or resposta.status_code == 429:
            raise SistemaIndisponivel(f"{sistema} respondeu {resposta.status_code}")
        if resposta.status_code not in aceitos:
            raise ChamadaRecusada(f"{sistema} respondeu {resposta.status_code} em {metodo} {caminho}")
        return resposta

    # O que muda de um sistema para outro

    async def consultar(
        self, pedido_id: str, sistema: str, email: str, recursos: list[str]
    ) -> dict[str, list[str]]:
        """Devolve os recursos que a pessoa tem, com os ids de cada registro.

        Na nuvem a consulta é por pessoa e traz todos os papéis, inclusive os que
        não estão em `recursos`.
        """

        async def ler(caminho: str, **opcoes: Any) -> Any:
            return (await self._chamar(pedido_id, sistema, "GET", caminho, (200,), **opcoes)).json()

        achados: dict[str, list[str]] = {}
        if sistema == "email":
            if email in (await ler("/email/contas"))["contas"]:
                achados[CONTA] = [email]
        elif sistema == "github":
            for time in recursos:
                if email in (await ler(f"/github/times/{quote(time, safe='')}/membros"))["membros"]:
                    achados[time] = [email]
        elif sistema == "chat":
            for canal in recursos:
                registros = (await ler(f"/chat/canais/{quote(canal, safe='')}/membros"))["registros"]
                if ids := [r["id"] for r in registros if r["email"] == email]:
                    achados[canal] = ids
        else:
            for atribuicao in (await ler("/nuvem/papeis", params={"email": email}))["atribuicoes"]:
                achados.setdefault(atribuicao["papel"], []).append(atribuicao["id"])
        return achados

    async def _criar(self, pedido_id: str, sistema: str, email: str, recurso: str) -> None:
        if sistema == "email":
            await self._chamar(pedido_id, sistema, "POST", "/email/contas", (201, 409), json={"email": email})
        elif sistema == "github":
            caminho = f"/github/times/{quote(recurso, safe='')}/membros/{quote(email, safe='@')}"
            await self._chamar(pedido_id, sistema, "PUT", caminho, (200,))
        elif sistema == "chat":
            await self._chamar(
                pedido_id,
                sistema,
                "POST",
                f"/chat/canais/{quote(recurso, safe='')}/membros",
                (200, 201),
                json={"email": email},
                headers={"Idempotency-Key": f"{email}:{recurso}"},
            )
        else:
            corpo = {"email": email, "papel": recurso}
            await self._chamar(pedido_id, sistema, "POST", "/nuvem/papeis", (201,), json=corpo)

    async def _remover(self, pedido_id: str, sistema: str, email: str, recurso: str, ids: list[str]) -> None:
        pessoa = quote(email, safe="@")
        if sistema == "email":
            caminhos = [f"/email/contas/{pessoa}"]
        elif sistema == "github":
            caminhos = [f"/github/times/{quote(recurso, safe='')}/membros/{pessoa}"]
        elif sistema == "chat":
            caminhos = [f"/chat/canais/{quote(recurso, safe='')}/membros/{pessoa}"]
        else:
            caminhos = [f"/nuvem/papeis/{quote(i, safe='')}" for i in ids]
        for caminho in caminhos:
            await self._chamar(pedido_id, sistema, "DELETE", caminho, (204, 404))

    # As duas garantias

    async def garantir_presentes(self, pedido_id: str, sistema: str, email: str, recursos: list[str]) -> None:
        """Deixa a pessoa com os recursos, criando só os que faltam."""
        async with self._travas[(sistema, email)]:
            for recurso in recursos:
                if recurso not in await self.consultar(pedido_id, sistema, email, [recurso]):
                    self._armazem.iniciar_escrita(pedido_id, "criar", sistema, recurso)
                    try:
                        await self._criar(pedido_id, sistema, email, recurso)
                    except SistemaIndisponivel as erro:
                        if recurso not in await self.consultar(pedido_id, sistema, email, [recurso]):
                            if erro.houve_resposta:
                                self._armazem.descartar_escrita(pedido_id, "criar", sistema, recurso)
                            raise
                self._armazem.confirmar_escrita(pedido_id, "criar", sistema, recurso)

    async def garantir_ausentes(self, pedido_id: str, sistema: str, email: str, recursos: list[str]) -> None:
        """Tira da pessoa tudo o que ela tem no sistema e confere que nada sobrou."""
        async with self._travas[(sistema, email)]:
            atuais = await self.consultar(pedido_id, sistema, email, recursos)
            for recurso in self._armazem.escritas_em_aberto(pedido_id, "revogar", sistema):
                if recurso not in atuais:  # removido por uma tentativa anterior deste pedido
                    self._armazem.confirmar_escrita(pedido_id, "revogar", sistema, recurso)
            for recurso, ids in atuais.items():
                self._armazem.iniciar_escrita(pedido_id, "revogar", sistema, recurso)
                try:
                    await self._remover(pedido_id, sistema, email, recurso, ids)
                except SistemaIndisponivel as erro:
                    if recurso in await self.consultar(pedido_id, sistema, email, [recurso]):
                        if erro.houve_resposta:
                            self._armazem.descartar_escrita(pedido_id, "revogar", sistema, recurso)
                        raise
                self._armazem.confirmar_escrita(pedido_id, "revogar", sistema, recurso)
            if atuais and (sobra := await self.consultar(pedido_id, sistema, email, recursos)):
                raise SistemaIndisponivel(f"{sistema} ainda mostra {', '.join(sobra)}")

    async def endereco_em_uso(self, pedido_id: str, email: str, recursos: Acessos) -> bool:
        """Diz se o endereço já tem algum acesso em qualquer um dos sistemas."""
        achados = await asyncio.gather(
            *(self.consultar(pedido_id, s, email, recursos[s]) for s in SISTEMAS)
        )
        return any(achados)

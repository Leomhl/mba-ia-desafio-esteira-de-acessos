"""O grafo da esteira.

    START -> interpretar -> conferir -+- perguntar ---> perguntar_ao_rh -> interpretar
                                      +- admissao ----> planejar -> 4 sistemas + aprovação -> juntar_admissao
                                      |                   juntar_admissao -> avaliar -+- aprovado -> 4 sistemas
                                      |                                               +- encerrar -> concluir
                                      +- desligamento -> 4 sistemas -> juntar_desligamento -> concluir
"""

import json
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.events import Event, RequestInput
from google.adk.workflow import START, BaseNode, JoinNode, RetryConfig, Workflow, node

from esteira import textos
from esteira.armazem import Armazem
from esteira.config import CAMINHO_POLITICA, Config
from esteira.diretorio import DiretorioIndisponivel, abrir_diretorio
from esteira.politica import SISTEMAS, calcular_plano, carregar_politica, em_lista, recursos_da_politica
from esteira.sistemas import ChamadaRecusada, SistemaIndisponivel, Sistemas

LEITURAS_POR_MENSAGEM = 3


class ModeloSemResposta(Exception):
    """O modelo não devolveu uma leitura válida em nenhuma das tentativas."""


def _texto(entrada: Any) -> str:
    """A mensagem do RH chega como Content no pedido e como dict na resposta."""
    if isinstance(entrada, dict):
        return entrada["texto"]
    return "".join(parte.text or "" for parte in entrada.parts)


def criar_fluxo(config: Config, leitor: LlmAgent, armazem: Armazem, sistemas: Sistemas) -> Workflow:
    politica = carregar_politica(CAMINHO_POLITICA)
    universo = recursos_da_politica(politica)
    repeticao = RetryConfig(
        max_attempts=config.tentativas,
        initial_delay=0.5,
        max_delay=5.0,
        jitter=0.2,
        exceptions=[SistemaIndisponivel, DiretorioIndisponivel],
    )

    # Leitura e conferência

    @node(rerun_on_resume=True)
    async def interpretar(ctx: Context, node_input: Any) -> dict[str, Any]:
        """Chama o agente. Resposta vazia ou fora do schema é pedida de novo."""
        mensagem = _texto(node_input)
        entrada = json.dumps(
            {
                "mensagem": mensagem,
                "pergunta": ctx.state.get("pergunta"),
                "ja_sabemos": ctx.state.get("dados"),
            },
            ensure_ascii=False,
        )
        for _ in range(LEITURAS_POR_MENSAGEM):
            try:
                leitura = await ctx.run_node(leitor, node_input=entrada)
            except Exception as erro:
                # O ADK embrulha o erro do agente; ValueError é resposta fora do schema.
                if not isinstance(getattr(erro, "error", erro), ValueError):
                    raise
                leitura = None
            if leitura:
                return {"mensagem": mensagem, "leitura": leitura}
        raise ModeloSemResposta("o modelo não devolveu uma leitura válida do pedido")

    @node(retry_config=repeticao)
    async def conferir(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
        """Confere cada campo no texto e no diretório e escolhe o caminho do pedido."""
        pedido_id = ctx.session.id
        mensagem, leitura = node_input["mensagem"], node_input["leitura"]
        mensagens = [*ctx.state.get("mensagens", []), mensagem]
        dados = dict(ctx.state.get("dados") or dict.fromkeys(("tipo", "pessoa", "time", "cargo", "nivel")))
        dados["tipo"] = dados["tipo"] or leitura.get("tipo")

        pessoa, cargo = leitura.get("pessoa"), leitura.get("cargo")
        if textos.esta_no_texto(pessoa, "\n".join(mensagens)):
            dados["pessoa"] = pessoa.strip()
        # Só vale o que está escrito na mensagem: campo inventado pelo modelo é ignorado.
        citados = {
            campo: leitura.get(campo)
            for campo, ignorar in (
                ("cargo", (pessoa,)),
                ("time", (pessoa, cargo)),
                ("nivel", (pessoa,)),
            )
            if textos.esta_no_texto(leitura.get(campo), mensagem, ignorar)
        }

        perguntas: list[str] = []
        email = None
        if dados["tipo"] is None:
            perguntas.append("O pedido é de admissão ou de desligamento?")
        async with abrir_diretorio(config.url_diretorio) as diretorio:
            if dados["tipo"] == "desligamento":
                dados |= dict.fromkeys(("time", "cargo", "nivel"))
                achado = await diretorio.colaborador(dados["pessoa"]) if dados["pessoa"] else None
                if achado:
                    dados["pessoa"], email = achado["nome"], achado["email"]
                elif dados["pessoa"]:
                    perguntas.append(
                        f"Não encontrei {dados['pessoa']} no diretório."
                        " Qual é o nome completo ou o e-mail de quem está saindo?"
                    )
                    dados["pessoa"] = None
                else:
                    perguntas.append("Quem está saindo da empresa?")
            else:
                times = await diretorio.times()
                cargos, niveis = await diretorio.cargos_e_niveis()
                opcoes = {"time": times, "cargo": cargos, "nivel": {n: n for n in niveis}}
                for campo, citado in citados.items():
                    if campo == "time":
                        dados[campo] = textos.casar_time(citado, times)
                    elif campo == "cargo":
                        dados[campo] = textos.casar_cargo(citado, cargos, niveis)
                    else:
                        dados[campo] = textos.casar_nivel(citado, niveis)

                quem = dados["pessoa"] or "quem está entrando"
                if dados["tipo"] is None:
                    pass  # sem saber se é entrada ou saída, só essa pergunta faz sentido
                elif not dados["pessoa"]:
                    perguntas.append("Qual é o nome completo de quem está entrando?")
                elif not (email := textos.montar_email(dados["pessoa"])):
                    perguntas.append(f"Qual é o nome completo de {quem}? Preciso de nome e sobrenome.")
                elif existente := (
                    await diretorio.colaborador(dados["pessoa"]) or await diretorio.colaborador(email)
                ):
                    perguntas.append(_pergunta_endereco(dados["pessoa"], email, existente["nome"]))
                    dados["pessoa"] = None
                for campo, artigo in (("time", "o time"), ("cargo", "o cargo"), ("nivel", "o nível")):
                    if dados["tipo"] and dados[campo] is None:
                        nao_existe = f"'{citados[campo]}' não existe no diretório. " if campo in citados else ""
                        lista = ", ".join(opcoes[campo].values())
                        perguntas.append(f"{nao_existe}Qual é {artigo} de {quem}? Opções: {lista}.")
                if dados["time"]:
                    ctx.state["gestor"] = (await diretorio.time(dados["time"]))["gestor"]

        if dados["tipo"] == "admissao" and not perguntas:
            em_uso = await sistemas.endereco_em_uso(pedido_id, email, universo)
            perfil = {campo: dados[campo] for campo in ("pessoa", "time", "cargo", "nivel")}
            perfil["pessoa"] = textos.sem_acentos(perfil["pessoa"])
            impedimento = armazem.reservar_endereco(email, pedido_id, perfil, em_uso)
            if impedimento is not None:
                perguntas.append(_pergunta_endereco(dados["pessoa"], email, impedimento.get("pessoa")))
                dados["pessoa"] = None

        armazem.salvar_dados(pedido_id, dados)
        ctx.state["dados"] = dados
        ctx.state["mensagens"] = mensagens
        ctx.state["email"] = email
        ctx.state["pergunta"] = " ".join(perguntas) or None
        ctx.route = "perguntar" if perguntas else dados["tipo"]
        return dados

    @node
    async def perguntar_ao_rh(ctx: Context) -> AsyncGenerator[Any, None]:
        """Pausa o pedido. A resposta do RH vira a entrada do próximo `interpretar`."""
        yield RequestInput(message=ctx.state["pergunta"], payload={"tipo": "dado_faltante"})

    # Admissão

    @node
    async def planejar(ctx: Context) -> dict[str, Any]:
        """Calcula os acessos a partir da política. O modelo não participa."""
        dados = ctx.state["dados"]
        plano = calcular_plano(politica, dados["time"], dados["nivel"])
        armazem.registrar(ctx.session.id, "acessos_calculados", plano)
        ctx.state["plano"] = plano
        return plano

    @node
    async def aprovacao_do_gestor(ctx: Context) -> AsyncGenerator[Any, None]:
        """Pausa só este ramo; os quatro sistemas seguem com o que não é sensível."""
        sensiveis = em_lista(ctx.state["plano"]["sensiveis"])
        if not sensiveis:
            yield Event(output={"aprovado": None})
            return
        gestor, dados = ctx.state["gestor"], ctx.state["dados"]
        nomes = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in sensiveis)
        yield RequestInput(
            message=f"{gestor['nome']}, {dados['pessoa']} pode receber os acessos sensíveis {nomes}?",
            payload={"tipo": "aprovacao", "gestor": gestor, "acessos_sensiveis": sensiveis},
        )

    @node
    async def avaliar(ctx: Context, node_input: dict[str, Any]) -> None:
        """Depois da junção: libera os sensíveis só com a aprovação registrada do gestor."""
        ctx.state["falhas"] = _falhas(node_input)
        aprovado = node_input["aprovacao_do_gestor"].get("aprovado") is True
        ctx.route = "aprovado" if aprovado else "encerrar"

    # Ramos dos sistemas

    def ramo(nome: str, sistema: str, bloco: str | None) -> BaseNode:
        """Um nó por sistema. `bloco` é a parte do plano a criar; sem ele, o nó revoga."""

        @node(name=f"{nome}_{sistema}", retry_config=repeticao)
        async def executar(ctx: Context) -> dict[str, Any]:
            pedido_id, email = ctx.session.id, ctx.state["email"]
            try:
                if bloco:
                    recursos = ctx.state["plano"][bloco][sistema]
                    await sistemas.garantir_presentes(pedido_id, sistema, email, recursos)
                else:
                    await sistemas.garantir_ausentes(pedido_id, sistema, email, universo[sistema])
            except SistemaIndisponivel as erro:
                # Na última tentativa a falha vira saída: um erro solto derrubaria o
                # fluxo e cancelaria os ramos dos outros sistemas no meio.
                if ctx.attempt_count < config.tentativas:
                    raise
                return {"falha": f"{erro} em {ctx.attempt_count} tentativas"}
            except ChamadaRecusada as erro:
                return {"falha": str(erro)}
            return {"falha": None}

        return executar

    criar = tuple(ramo("criar", s, "imediatos") for s in SISTEMAS)
    criar_sensiveis = tuple(ramo("criar_sensiveis", s, "sensiveis") for s in SISTEMAS)
    revogar = tuple(ramo("revogar", s, None) for s in SISTEMAS)
    juntar_admissao = JoinNode(name="juntar_admissao")
    juntar_sensiveis = JoinNode(name="juntar_sensiveis")
    juntar_desligamento = JoinNode(name="juntar_desligamento")

    @node
    async def concluir(ctx: Context, node_input: Any) -> dict[str, Any]:
        """Encerra o pedido: concluído, ou falhou se algum sistema não voltou a tempo."""
        falhas = [*ctx.state.get("falhas", []), *_falhas(node_input)]
        situacao = "falhou" if falhas else "concluido"
        armazem.encerrar(ctx.session.id, situacao, {"falhas": falhas})
        return {"situacao": situacao}

    return Workflow(
        name="esteira_de_acessos",
        edges=[
            (START, interpretar, conferir),
            (
                conferir,
                {"perguntar": perguntar_ao_rh, "admissao": planejar, "desligamento": revogar},
            ),
            (perguntar_ao_rh, interpretar),
            (planejar, (*criar, aprovacao_do_gestor), juntar_admissao, avaliar),
            (avaliar, {"aprovado": criar_sensiveis, "encerrar": concluir}),
            (criar_sensiveis, juntar_sensiveis, concluir),
            (revogar, juntar_desligamento, concluir),
        ],
    )


def _falhas(saidas: Any) -> list[dict[str, str]]:
    if not isinstance(saidas, dict):
        return []
    return [
        {"etapa": nome, "falha": saida["falha"]}
        for nome, saida in saidas.items()
        if isinstance(saida, dict) and saida.get("falha")
    ]


def _pergunta_endereco(pessoa: str, email: str, dono: str | None) -> str:
    """O endereço já é de alguém: seguir daria os acessos novos à conta dessa pessoa."""
    ocupante = f"já é de {dono}" if dono else "já tem acessos nos sistemas"
    return (
        f"O endereço {email}, que seria de {pessoa}, {ocupante}. Se é outra pessoa,"
        " com que nome e sobrenome ela deve ser cadastrada?"
    )

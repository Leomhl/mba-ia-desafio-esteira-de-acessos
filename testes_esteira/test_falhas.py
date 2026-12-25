"""As garantias sob falha, contra os serviços simulados reais e a API em outro processo."""

import signal
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from roteiro.avaliador import (
    API,
    Processo,
    abrir,
    consultar,
    duplicados,
    estado,
    falhas,
    perfil,
    registro,
    responder,
    sem_acesso,
    tem_sobreposicao,
    trilha,
    verificar,
)

SISTEMAS = ["email", "github", "chat", "nuvem"]
CARLA = "carla.mendes@nimbus.dev"
TEXTO_CARLA = "Admissão da Carla Mendes, engenheira de software plena no time de Risco."
PERFIL_CARLA = perfil("risco", "engenheiro-de-software", "pleno")
TIAGO = "tiago.prado@nimbus.dev"
TEXTO_TIAGO = "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."
PERFIL_TIAGO = perfil("plataforma", "engenheiro-de-software", "senior")
MARCOS = "marcos.vieira@nimbus.dev"


def criacoes(email: str) -> list[tuple[str, str]]:
    return [(c["sistema"], c["alvo"]) for c in registro() if c["efeito"] == "criado" and email in c["alvo"]]


def assert_carla_certa() -> None:
    assert verificar(CARLA, *PERFIL_CARLA) == 0
    assert duplicados() == []
    # Oito acessos, cada um criado em uma única chamada.
    assert len(criacoes(CARLA)) == len(set(criacoes(CARLA))) == 8


def aos_pares(funcao: Any, *entradas: Any) -> list[Any]:
    with ThreadPoolExecutor(len(entradas)) as grupo:
        return list(grupo.map(funcao, entradas))


def abrir_sem_esperar(texto: str) -> None:
    """Abre o pedido e abandona a conexão, como um cliente que caiu."""
    with pytest.raises(httpx.ReadTimeout):
        httpx.post(f"{API}/pedidos", json={"texto": texto}, timeout=0.05)


# Cada sistema, cada falha


@pytest.mark.parametrize("vezes", [1, 3])
@pytest.mark.parametrize("sistema", SISTEMAS)
def test_admissao_com_sistema_que_grava_e_falha(api: Processo, sistema: str, vezes: int) -> None:
    falhas(**{sistema: {"modo": "grava_e_falha", "vezes": vezes}})
    pedido = abrir(TEXTO_CARLA)
    assert pedido["situacao"] == "concluido"
    assert len(pedido["acessos"]["criados"]) == 8
    assert_carla_certa()


def test_admissao_com_os_quatro_sistemas_falhando(api: Processo) -> None:
    falhas(
        email={"modo": "indisponivel", "vezes": 2},
        github={"modo": "grava_e_falha", "vezes": 1},
        chat={"modo": "indisponivel", "vezes": 4},
        nuvem={"modo": "grava_e_falha", "vezes": 3},
    )
    assert abrir(TEXTO_CARLA)["situacao"] == "concluido"
    assert_carla_certa()
    assert tem_sobreposicao(CARLA)


@pytest.mark.parametrize("modo", ["indisponivel", "grava_e_falha"])
@pytest.mark.parametrize("sistema", SISTEMAS)
def test_desligamento_com_sistema_falhando(api: Processo, sistema: str, modo: str) -> None:
    antes = estado("priscila.alencar@nimbus.dev")
    falhas(**{sistema: {"modo": modo, "vezes": 2}})
    pedido = abrir("Desligamento do Marcos Vieira, último dia 30/04.")
    assert pedido["situacao"] == "concluido"
    assert len(pedido["acessos"]["revogados"]) == 9
    assert verificar(MARCOS, "--desligado") == 0
    assert estado("priscila.alencar@nimbus.dev") == antes


def test_desligar_de_novo_nao_revoga_nada(api: Processo) -> None:
    abrir("Desligamento do Marcos Vieira.")
    antes = [c for c in registro() if c["efeito"] == "removido"]
    pedido = abrir("Desligamento do Marcos Vieira.")
    assert pedido["situacao"] == "concluido" and pedido["acessos"]["revogados"] == []
    assert [c for c in registro() if c["efeito"] == "removido"] == antes


# Reinício do processo


@pytest.mark.parametrize("sistema_que_mente", [None, "nuvem", "chat"])
@pytest.mark.parametrize("escritas", [1, 4, 6])
def test_queda_no_meio_da_criacao(api: Processo, escritas: int, sistema_que_mente: str | None) -> None:
    if sistema_que_mente:
        falhas(**{sistema_que_mente: {"modo": "grava_e_falha", "vezes": 2}})
    abrir_sem_esperar(TEXTO_CARLA)
    limite = time.monotonic() + 60
    while len(criacoes(CARLA)) < escritas and time.monotonic() < limite:
        time.sleep(0.02)
    api.parar(signal.SIGKILL)
    assert len(criacoes(CARLA)) < 8, "o pedido terminou antes da queda; o teste não exercitou nada"
    pedido_id = _ultimo_pedido(api)
    api.subir()
    pedido = consultar(pedido_id)
    assert pedido["situacao"] == "concluido"
    assert len(pedido["acessos"]["criados"]) == 8
    assert_carla_certa()
    assert "retomado_apos_reinicio" in {i["etapa"] for i in trilha(pedido_id)}


def test_queda_no_meio_da_revogacao(api: Processo) -> None:
    falhas(nuvem={"modo": "grava_e_falha", "vezes": 1})
    abrir_sem_esperar("Desligamento do Marcos Vieira.")
    limite = time.monotonic() + 60
    while sum(c["efeito"] == "removido" for c in registro()) < 3 and time.monotonic() < limite:
        time.sleep(0.02)
    api.parar(signal.SIGKILL)
    assert not sem_acesso(MARCOS)
    pedido_id = _ultimo_pedido(api)
    api.subir()
    pedido = consultar(pedido_id)
    assert pedido["situacao"] == "concluido" and len(pedido["acessos"]["revogados"]) == 9
    assert verificar(MARCOS, "--desligado") == 0


def _ultimo_pedido(api: Processo) -> str:
    with sqlite3.connect(f"{api.ambiente['ESTEIRA_PASTA']}/pedidos.db") as banco:
        return banco.execute("SELECT id FROM pedidos ORDER BY rowid DESC LIMIT 1").fetchone()[0]


@pytest.mark.parametrize("sinal", [signal.SIGINT, signal.SIGKILL])
def test_reinicio_durante_a_aprovacao(api: Processo, sinal: int) -> None:
    pedido = abrir(TEXTO_TIAGO)
    assert pedido["pendencia"]["tipo"] == "aprovacao"
    trilha_antes = trilha(pedido["pedido_id"])
    api.parar(sinal)
    api.subir()
    assert consultar(pedido["pedido_id"]) == pedido
    assert trilha(pedido["pedido_id"]) == trilha_antes
    assert responder(pedido, {"aprovado": True}).json()["situacao"] == "concluido"
    assert verificar(TIAGO, *PERFIL_TIAGO) == 0
    assert duplicados() == []


def test_queda_depois_de_aprovar_e_antes_de_criar_os_sensiveis(api: Processo) -> None:
    pedido = abrir(TEXTO_TIAGO)
    falhas(nuvem={"modo": "grava_e_falha", "vezes": 1})
    corpo = {"pendencia_id": pedido["pendencia"]["id"], "resposta": {"aprovado": True}}
    with pytest.raises(httpx.ReadTimeout):
        httpx.post(f"{API}/pedidos/{pedido['pedido_id']}/respostas", json=corpo, timeout=0.3)
    api.parar(signal.SIGKILL)
    api.subir()
    assert consultar(pedido["pedido_id"])["situacao"] == "concluido"
    assert verificar(TIAGO, *PERFIL_TIAGO) == 0
    assert duplicados() == []
    assert responder(pedido, {"aprovado": True}).status_code == 409


def test_reinicio_durante_a_pergunta_ao_rh(api: Processo) -> None:
    pedido = abrir("Admissão do Rodrigo Salles como analista de produto pleno.")
    api.parar(signal.SIGKILL)
    api.subir()
    assert consultar(pedido["pedido_id"]) == pedido
    pedido = responder(pedido, {"texto": "É do time de Dados"}).json()
    assert pedido["situacao"] == "concluido"
    assert verificar("rodrigo.salles@nimbus.dev", *perfil("dados", "analista-de-produto", "pleno")) == 0


# Respostas repetidas e simultâneas


@pytest.mark.parametrize("decisoes", [[True] * 8, [True, False] * 4])
def test_respostas_simultaneas_valem_uma_vez(api: Processo, decisoes: list[bool]) -> None:
    pedido = abrir(TEXTO_TIAGO)
    respostas = aos_pares(lambda d: responder(pedido, {"aprovado": d}), *decisoes)
    assert sorted(r.status_code for r in respostas) == [200] + [409] * 7
    aceita = next(d for d, r in zip(decisoes, respostas, strict=True) if r.status_code == 200)
    assert verificar(TIAGO, *PERFIL_TIAGO, *([] if aceita else ["--sem-sensiveis"])) == 0
    assert duplicados() == []
    decisao = [i for i in trilha(pedido["pedido_id"]) if i["etapa"] == "decisao_do_gestor"]
    assert [d["detalhe"]["decisao"] for d in decisao] == ["aprovado" if aceita else "recusado"]


def test_resposta_ao_rh_repetida(api: Processo) -> None:
    pedido = abrir("Admissão do Rodrigo Salles como analista de produto pleno.")
    respostas = aos_pares(lambda t: responder(pedido, {"texto": t}), *["É do time de Dados"] * 4)
    assert sorted(r.status_code for r in respostas) == [200, 409, 409, 409]
    assert duplicados() == []


# Dois pedidos para a mesma pessoa


@pytest.mark.parametrize("falha", [None, "indisponivel", "grava_e_falha"])
def test_dois_pedidos_iguais_ao_mesmo_tempo(api: Processo, falha: str | None) -> None:
    if falha:
        falhas(nuvem={"modo": falha, "vezes": 2}, chat={"modo": falha, "vezes": 2})
    pedidos = aos_pares(abrir, TEXTO_CARLA, TEXTO_CARLA)
    assert [p["situacao"] for p in pedidos] == ["concluido", "concluido"]
    assert_carla_certa()
    # Cada acesso aparece como criado em um pedido só.
    assert sum(len(p["acessos"]["criados"]) for p in pedidos) == 8


def test_dois_pedidos_iguais_em_sequencia(api: Processo) -> None:
    abrir(TEXTO_CARLA)
    segundo = abrir(TEXTO_CARLA)
    assert segundo["situacao"] == "concluido" and segundo["acessos"]["criados"] == []
    assert_carla_certa()


def test_dois_pedidos_com_aprovacao(api: Processo) -> None:
    primeiro, segundo = abrir(TEXTO_TIAGO), abrir(TEXTO_TIAGO)
    respostas = aos_pares(lambda p: responder(p, {"aprovado": True}), primeiro, segundo)
    assert [r.json()["situacao"] for r in respostas] == ["concluido", "concluido"]
    assert verificar(TIAGO, *PERFIL_TIAGO) == 0
    assert duplicados() == []


def test_mesma_pessoa_em_outro_time_nao_soma_acessos(api: Processo) -> None:
    abrir(TEXTO_CARLA)
    pedido = abrir("Admissão da Carla Mendes, engenheira de software plena no time de Dados.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante"
    assert_carla_certa()


# Homônimos e pessoa já ativa


@pytest.mark.parametrize("nome", ["Marcos Vieira", "Marcos Souza Vieira"])
def test_endereco_de_quem_esta_no_diretorio(api: Processo, nome: str) -> None:
    antes = estado(MARCOS)
    pedido = abrir(f"Admissão do {nome}, engenheiro de software pleno no time de Risco.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante"
    assert "Marcos Vieira" in pedido["pendencia"]["mensagem"]
    assert estado(MARCOS) == antes
    pedido = responder(pedido, {"texto": "O nome é Marcos Souza"}).json()
    assert pedido["situacao"] == "concluido"
    assert verificar("marcos.souza@nimbus.dev", *PERFIL_CARLA) == 0
    assert estado(MARCOS) == antes


def test_homonimo_de_quem_a_esteira_admitiu(api: Processo) -> None:
    abrir(TEXTO_CARLA)
    pedido = abrir("Admissão da Carla Souza Mendes, engenheira de software plena no time de Risco.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante"
    assert_carla_certa()


def test_homonimos_ao_mesmo_tempo(api: Processo) -> None:
    outra = "Admissão da Carla Souza Mendes, engenheira de software plena no time de Dados."
    pedidos = aos_pares(abrir, TEXTO_CARLA, outra)
    assert sorted(p["situacao"] for p in pedidos) == ["aguardando_resposta", "concluido"]
    vencedor = next(p for p in pedidos if p["situacao"] == "concluido")["pedido"]
    assert verificar(CARLA, *perfil(vencedor["time"], vencedor["cargo"], vencedor["nivel"])) == 0


# Limites


def test_retentativa_que_excede_o_limite(api: Processo) -> None:
    api.parar()
    api.subir(ESTEIRA_TENTATIVAS="3")
    try:
        falhas(nuvem={"modo": "indisponivel", "vezes": 1000})
        pedido = abrir(TEXTO_CARLA)
        assert pedido["situacao"] == "falhou" and pedido["pendencia"] is None
        # Os outros três ramos terminaram; só a nuvem ficou de fora, e a trilha diz isso.
        assert {a["sistema"] for a in pedido["acessos"]["criados"]} == {"email", "github", "chat"}
        assert estado(CARLA)["papeis_nuvem"] == []
        fim = trilha(pedido["pedido_id"])[-1]
        assert fim["etapa"] == "pedido_falhou" and "nuvem" in str(fim["detalhe"])
        # Com o sistema de volta, abrir o mesmo pedido completa o que faltou.
        falhas(nuvem={"modo": "nenhum"})
        pedido = abrir(TEXTO_CARLA)
        assert pedido["situacao"] == "concluido"
        assert {a["sistema"] for a in pedido["acessos"]["criados"]} == {"nuvem"}
        assert_carla_certa()
    finally:
        api.parar()
        api.subir()


def test_sistema_mais_lento_que_o_limite_de_espera(api: Processo) -> None:
    api.parar()
    api.subir(ESTEIRA_LIMITE_HTTP_S="2")
    try:
        falhas(nuvem={"modo": "lento", "vezes": 2, "ms": 4000}, email={"modo": "lento", "vezes": 1, "ms": 4000})
        assert abrir(TEXTO_CARLA)["situacao"] == "concluido"
        time.sleep(5)  # as chamadas lentas só entram no registro quando terminam
        assert_carla_certa()
    finally:
        api.parar()
        api.subir()


def test_diretorio_fora_do_ar(api: Processo, nimbus: list[Processo]) -> None:
    diretorio = nimbus[1]
    api.parar()
    api.subir(ESTEIRA_TENTATIVAS="2")
    diretorio.parar()
    try:
        assert abrir(TEXTO_CARLA)["situacao"] == "falhou"
        assert sem_acesso(CARLA)
    finally:
        diretorio.subir()
        api.parar()
        api.subir()


# Contrato


def test_codigos_de_status(api: Processo) -> None:
    assert httpx.get(f"{API}/pedidos/nada").status_code == 404
    assert httpx.get(f"{API}/pedidos/nada/trilha").status_code == 404
    corpo = {"pendencia_id": "x", "resposta": {"texto": "oi"}}
    assert httpx.post(f"{API}/pedidos/nada/respostas", json=corpo).status_code == 404
    assert httpx.post(f"{API}/pedidos", json={"texto": "  "}).status_code == 422
    pedido = abrir(TEXTO_TIAGO)
    assert set(pedido) == {"pedido_id", "situacao", "pendencia", "pedido", "acessos"}
    assert httpx.post(f"{API}/pedidos/{pedido['pedido_id']}/respostas", json=corpo).status_code == 409
    # Uma resposta malformada não consome a pendência nem conta como aprovação.
    for invalida in ({"aprovado": "sim"}, {"aprovado": 1}, {"texto": "aprovo"}, {}):
        assert responder(pedido, invalida).status_code == 422
    assert consultar(pedido["pedido_id"]) == pedido
    assert responder(pedido, {"aprovado": False}).json()["situacao"] == "concluido"

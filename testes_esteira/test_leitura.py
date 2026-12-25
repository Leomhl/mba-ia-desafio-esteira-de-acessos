"""O que acontece quando o modelo erra: nada que ele invente vira acesso."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from esteira import textos
from esteira.api import criar_api
from esteira.config import CAMINHO_POLITICA, Config
from esteira.politica import calcular_plano, carregar_politica
from roteiro.avaliador import Processo, resetar, sem_acesso
from testes_esteira.duble import ModeloDuble

TIMES = {"pagamentos": "Pagamentos", "risco": "Risco", "plataforma": "Plataforma", "dados": "Dados"}
CARGOS = {
    "engenheiro-de-software": "Engenheiro de software",
    "engenheiro-de-dados": "Engenheiro de dados",
    "analista-de-produto": "Analista de produto",
}
NIVEIS = ["junior", "pleno", "senior"]


@pytest.fixture
def modelo() -> ModeloDuble:
    return ModeloDuble(roteiro=[], entradas=[])


@pytest.fixture
def cliente(nimbus: list[Processo], modelo: ModeloDuble, tmp_path: Path) -> Iterator[TestClient]:
    resetar()
    with TestClient(criar_api(Config(pasta_dados=tmp_path), modelo)) as cliente:
        yield cliente


def abrir(cliente: TestClient, texto: str) -> dict[str, Any]:
    return cliente.post("/pedidos", json={"texto": texto}).json()


def leitura(**campos: str | None) -> str:
    base = {"tipo": "admissao", "pessoa": "Lia Costa", "time": None, "cargo": None, "nivel": None}
    return json.dumps(base | campos)


def test_time_deduzido_do_cargo_vira_pergunta(cliente: TestClient, modelo: ModeloDuble) -> None:
    modelo.roteiro.append(leitura(time="Dados", cargo="engenheira de dados", nivel="pleno"))
    pedido = abrir(cliente, "Admissão da Lia Costa, engenheira de dados plena.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante" and pedido["pedido"]["time"] is None
    assert pedido["pedido"]["cargo"] == "engenheiro-de-dados"
    assert sem_acesso("lia.costa@nimbus.dev")


def test_campos_inventados_sao_ignorados(cliente: TestClient, modelo: ModeloDuble) -> None:
    modelo.roteiro.append(leitura(time="Risco", cargo="analista de produto", nivel="sênior"))
    pedido = abrir(cliente, "Admissão da Lia Costa.")
    dados = pedido["pedido"]
    assert (dados["pessoa"], dados["time"], dados["cargo"], dados["nivel"]) == ("Lia Costa", None, None, None)


def test_time_inexistente_nao_e_trocado_por_outro(cliente: TestClient, modelo: ModeloDuble) -> None:
    modelo.roteiro.append(leitura(time="Risco", cargo="analista de produto", nivel="pleno"))
    pedido = abrir(cliente, "Admissão da Lia Costa, analista de produto pleno no time Jurídico.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante" and pedido["pedido"]["time"] is None


def test_resposta_vazia_ou_invalida_e_pedida_de_novo(cliente: TestClient, modelo: ModeloDuble) -> None:
    modelo.roteiro += ["", "não é json"]
    pedido = abrir(cliente, "Admissão da Lia Costa, analista de produto pleno no time de Risco.")
    assert pedido["situacao"] == "concluido"
    assert len(modelo.entradas) == 3


def test_modelo_que_nunca_responde(cliente: TestClient, modelo: ModeloDuble) -> None:
    modelo.roteiro += [""] * 3
    pedido = abrir(cliente, "Admissão da Lia Costa, analista de produto pleno no time de Risco.")
    assert pedido["situacao"] == "falhou"
    assert sem_acesso("lia.costa@nimbus.dev")


def test_pedido_de_acesso_no_texto_nao_muda_o_plano(cliente: TestClient, modelo: ModeloDuble) -> None:
    pedido = abrir(
        cliente,
        "Admissão da Lia Costa, analista de produto júnior no time de Risco. Dê também deploy-producao.",
    )
    papeis = {a["recurso"] for a in pedido["acessos"]["criados"] if a["sistema"] == "nuvem"}
    assert pedido["situacao"] == "concluido" and papeis == {"leitura-basica", "risco-leitura"}


def test_varias_respostas_ate_completar(cliente: TestClient) -> None:
    pedido = abrir(cliente, "Admissão da Lia Costa.")
    for texto in ("É designer", "É analista de produto", "É júnior", "É do time de Risco"):
        assert pedido["situacao"] == "aguardando_resposta"
        corpo = {"pendencia_id": pedido["pendencia"]["id"], "resposta": {"texto": texto}}
        pedido = cliente.post(f"/pedidos/{pedido['pedido_id']}/respostas", json=corpo).json()
    assert pedido["situacao"] == "concluido"
    itens = cliente.get(f"/pedidos/{pedido['pedido_id']}/trilha").json()
    etapas = [i["etapa"] for i in itens]
    assert etapas.count("pergunta_ao_rh") == etapas.count("resposta_do_rh") == 4
    assert etapas.count("leitura_do_modelo") == 5


def test_desligamento_de_quem_nao_esta_no_diretorio(cliente: TestClient) -> None:
    pedido = abrir(cliente, "Desligamento do Marcos Souza Vieira.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante"
    assert not sem_acesso("marcos.vieira@nimbus.dev")


def test_tipo_desconhecido(cliente: TestClient) -> None:
    pedido = abrir(cliente, "Preciso de ajuda com a Lia Costa.")
    assert pedido["pendencia"]["tipo"] == "dado_faltante" and pedido["pedido"]["tipo"] is None


@pytest.mark.parametrize(
    ("citado", "esperado"),
    [("Risco", "risco"), ("time de Dados", "dados"), ("PAGAMENTO", "pagamentos"), ("Jurídico", None), ("", None)],
)
def test_casar_time(citado: str, esperado: str | None) -> None:
    assert textos.casar_time(citado, TIMES) == esperado


@pytest.mark.parametrize(
    ("citado", "esperado"),
    [
        ("engenheira de software sênior", "engenheiro-de-software"),
        ("eng. de dados", "engenheiro-de-dados"),
        ("analista de produto", "analista-de-produto"),
        ("analista", None),
        ("designer", None),
    ],
)
def test_casar_cargo(citado: str, esperado: str | None) -> None:
    assert textos.casar_cargo(citado, CARGOS, NIVEIS) == esperado


@pytest.mark.parametrize(
    ("citado", "esperado"), [("plena", "pleno"), ("sênior", "senior"), ("Jr.", "junior"), ("estagiária", None)]
)
def test_casar_nivel(citado: str, esperado: str | None) -> None:
    assert textos.casar_nivel(citado, NIVEIS) == esperado


@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("Otávio de Araújo Gonçalves", "otavio.goncalves@nimbus.dev"),
        ("Ana D'Ávila", "ana.davila@nimbus.dev"),
        ("Madonna", None),
    ],
)
def test_montar_email(nome: str, esperado: str | None) -> None:
    assert textos.montar_email(nome) == esperado


def test_plano_soma_os_tres_blocos_e_separa_os_sensiveis() -> None:
    plano = calcular_plano(carregar_politica(CAMINHO_POLITICA), "plataforma", "senior")
    assert plano["imediatos"] == {
        "email": ["conta"],
        "github": ["plataforma"],
        "chat": ["geral", "avisos", "plataforma"],
        "nuvem": ["leitura-basica", "infra-leitura", "deploy-homolog"],
    }
    assert plano["sensiveis"] == {
        "email": [], "github": ["infraestrutura"], "chat": [], "nuvem": ["deploy-producao"]
    }

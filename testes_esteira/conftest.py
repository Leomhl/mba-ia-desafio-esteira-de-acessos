"""Sobe os serviços simulados de verdade e a API (com o dublê do Gemini) para os testes."""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from roteiro.avaliador import Processo, resetar, servicos_da_nimbus


@pytest.fixture(scope="session")
def nimbus(tmp_path_factory: pytest.TempPathFactory) -> Iterator[list[Processo]]:
    servicos = servicos_da_nimbus(tmp_path_factory.mktemp("nimbus"))
    try:
        for servico in servicos:
            servico.subir()
        yield servicos
    finally:
        for servico in servicos:
            servico.parar()


@pytest.fixture(scope="session")
def _api(nimbus: list[Processo], tmp_path_factory: pytest.TempPathFactory) -> Iterator[Processo]:
    pasta: Path = tmp_path_factory.mktemp("esteira")
    comando = [sys.executable, "-m", "testes_esteira.api_com_duble"]
    api = Processo(comando, 8000, pasta / "api.log", {"ESTEIRA_PASTA": str(pasta)})
    try:
        api.subir()
        yield api
    finally:
        api.parar()


@pytest.fixture
def api(_api: Processo) -> Iterator[Processo]:
    """A API no ar com os sistemas no estado inicial."""
    resetar()
    yield _api

"""O roteiro do avaliador, com o dublê no lugar do Gemini."""

from roteiro import avaliador
from roteiro.avaliador import Processo


def test_passos_do_avaliador(api: Processo) -> None:
    avaliador.resultados.clear()
    avaliador.executar(api)
    assert avaliador.resultados and all(avaliador.resultados)

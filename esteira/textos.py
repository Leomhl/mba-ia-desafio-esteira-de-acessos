"""Regras de texto determinísticas: conferem o que o modelo disse ter lido.

O modelo copia trechos do pedido; é aqui que cada trecho é procurado no texto do
RH e ligado (ou não) a um item do diretório. Trecho que não está no texto é
descartado, e item sem correspondência vira pergunta.
"""

import re
import unicodedata

DOMINIO = "nimbus.dev"

_LIGACOES = {"de", "da", "do", "das", "dos", "e"}
_PREFIXOS_TIME = {"time", "equipe", "squad", "area", "no", "na", "o", "a"}
_ABREVIACOES = {"eng": "engenheiro", "jr": "junior", "sr": "senior", "pl": "pleno"}


def sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _radical(palavra: str) -> str:
    """Iguala gênero e número: engenheira/engenheiro, plena/pleno, dado/dados."""
    palavra = _ABREVIACOES.get(palavra, palavra)
    if len(palavra) > 3:
        palavra = palavra.removesuffix("s")
        if palavra[-1] in "ao":
            palavra = palavra[:-1]
    return palavra


def radicais(texto: str) -> list[str]:
    palavras = re.findall(r"[a-z0-9]+", sem_acentos(texto))
    return [_radical(p) for p in palavras if p not in _LIGACOES]


def _posicao(trecho: list[str], texto: list[str]) -> int:
    for i in range(len(texto) - len(trecho) + 1):
        if trecho and texto[i : i + len(trecho)] == trecho:
            return i
    return -1


def esta_no_texto(trecho: str | None, texto: str, ignorar: tuple[str | None, ...] = ()) -> bool:
    """Diz se o trecho aparece no texto fora das ocorrências usadas pelos `ignorar`.

    Em "engenheiro de dados pleno" a palavra "dados" pertence ao cargo: sem o
    `ignorar`, ela passaria por time.
    """
    if not trecho:
        return False
    restante = radicais(texto)
    for outro in ignorar:
        usado = radicais(outro or "")
        inicio = _posicao(usado, restante)
        if inicio >= 0:
            restante[inicio : inicio + len(usado)] = ["|"]
    return _posicao(radicais(trecho), restante) >= 0


def casar(citado: str, opcoes: dict[str, str], ignorar: set[str] = frozenset()) -> str | None:
    """Devolve o id da única opção cujo nome ou id tem as mesmas palavras do trecho."""
    procurado = [r for r in radicais(citado) if r not in ignorar]
    achados = [i for i, nome in opcoes.items() if procurado and procurado in (radicais(nome), radicais(i))]
    return achados[0] if len(achados) == 1 else None


def casar_time(citado: str, opcoes: dict[str, str]) -> str | None:
    return casar(citado, opcoes, {_radical(p) for p in _PREFIXOS_TIME})


def casar_cargo(citado: str, opcoes: dict[str, str], niveis: list[str]) -> str | None:
    return casar(citado, opcoes, {r for n in niveis for r in radicais(n)})


def casar_nivel(citado: str, niveis: list[str]) -> str | None:
    return casar(citado, {n: n for n in niveis}, {"nivel"})



def montar_email(nome: str) -> str | None:
    """Primeiro nome e último sobrenome, sem acentos, separados por ponto."""
    partes = [re.sub(r"[^a-z0-9-]", "", sem_acentos(p)) for p in nome.split()]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        return None
    return f"{partes[0]}.{partes[-1]}@{DOMINIO}"

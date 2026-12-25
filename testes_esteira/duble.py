"""Dublê do Gemini para os testes: implementa `BaseLlm` e lê os pedidos por regras.

Não existe caminho da API que chegue aqui: `esteira/` não importa este pacote e
`uv run esteira-api` sempre usa o Gemini.
"""

import json
import re
from collections.abc import AsyncGenerator

from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

CARGO = r"(engenheir[oa] de software|engenheir[oa] de dados|analista de produto|designer)"
NIVEL = r"\b(j[úu]nior|plen[oa]|s[êe]nior|estagi[áa]ri[oa])\b"
TIME = r"time (?:de |do |da )?([A-ZÀ-Ú][\wÀ-ú]+)"
OUTRAS_MAIUSCULAS = r"\b(Admissão|Desligamento|Entra|É|O nome|Quem)\b"
PESSOA = r"\b([A-ZÀ-Ú][a-zà-ú]+(?: (?:d[aeo]s? )?[A-ZÀ-Ú][a-zà-ú]+)+)"


def _achar(padrao: str, texto: str, opcoes: int = 0) -> str | None:
    achado = re.search(padrao, texto, opcoes)
    return achado.group(1) if achado else None


def ler(mensagem: str) -> dict[str, str | None]:
    tipo = None
    if re.search(r"admiss|entra\b", mensagem, re.I):
        tipo = "admissao"
    elif re.search(r"desligamento|saindo", mensagem, re.I):
        tipo = "desligamento"
    return {
        "tipo": tipo,
        "pessoa": _achar(PESSOA, re.sub(f"{TIME}|{OUTRAS_MAIUSCULAS}", "", mensagem)),
        "time": _achar(TIME, mensagem),
        "cargo": _achar(CARGO, mensagem, re.I),
        "nivel": _achar(NIVEL, mensagem, re.I),
    }


class ModeloDuble(BaseLlm):
    model: str = "duble"
    # Respostas cruas a devolver antes de voltar às regras: simulam o modelo errando.
    roteiro: list[str] = []
    entradas: list[str] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        entrada = llm_request.contents[-1].parts[-1].text
        self.entradas.append(entrada)
        texto = self.roteiro.pop(0) if self.roteiro else json.dumps(ler(json.loads(entrada)["mensagem"]))
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))

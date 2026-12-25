"""Executa os passos 1 a 11 do avaliador, com o Gemini real, e confere cada verificação.

    uv run python roteiro/avaliador.py

Sobe os dois serviços da Nimbus e a API (portas 8100, 8765 e 8000 precisam estar
livres), reinicia a API no passo 7 e derruba tudo no fim. Sai com 0 só se todas
as verificações passarem.
"""

import argparse
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

RAIZ = Path(__file__).resolve().parent.parent
SISTEMAS = "http://localhost:8100"
API = "http://localhost:8000"
LOG_DIRETORIO = RAIZ / "var" / "diretorio-consultas.log"
COMANDO_API = f"{shlex.quote(sys.executable)} -m esteira.api"


class Processo:
    """Um dos três servidores, em subprocesso."""

    def __init__(self, comando: list[str], porta: int, log: Path, ambiente: dict[str, str] | None = None) -> None:
        self.comando, self.porta, self.log = comando, porta, log
        self.ambiente = ambiente or {}
        self._processo: subprocess.Popen[bytes] | None = None

    def subir(self, **ambiente: str) -> None:
        if porta_ocupada(self.porta):
            raise RuntimeError(f"a porta {self.porta} já está em uso")
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open("ab") as saida:
            self._processo = subprocess.Popen(
                self.comando,
                cwd=RAIZ,
                env=os.environ | self.ambiente | ambiente,
                stdout=saida,
                stderr=subprocess.STDOUT,
            )
        limite = time.monotonic() + 180
        while not porta_ocupada(self.porta):
            if self._processo.poll() is not None or time.monotonic() > limite:
                self.parar(signal.SIGKILL)
                raise RuntimeError(f"{' '.join(self.comando)} não subiu; veja {self.log}")
            time.sleep(0.2)

    def parar(self, sinal: int = signal.SIGINT) -> None:
        if self._processo and self._processo.poll() is None:
            self._processo.send_signal(sinal)
            self._processo.wait(timeout=60)
        self._processo = None


def porta_ocupada(porta: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", porta)) == 0


def servicos_da_nimbus(pasta_log: Path) -> list[Processo]:
    return [
        Processo([sys.executable, "-m", "nimbus.sistemas"], 8100, pasta_log / "sistemas.log"),
        Processo([sys.executable, "-m", "nimbus.diretorio_mcp"], 8765, pasta_log / "diretorio.log"),
    ]


# Chamadas


def abrir(texto: str) -> dict[str, Any]:
    resposta = httpx.post(f"{API}/pedidos", json={"texto": texto}, timeout=600)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def responder(pedido: dict[str, Any], resposta: dict[str, Any]) -> httpx.Response:
    corpo = {"pendencia_id": pedido["pendencia"]["id"], "resposta": resposta}
    return httpx.post(f"{API}/pedidos/{pedido['pedido_id']}/respostas", json=corpo, timeout=600)


def consultar(pedido_id: str) -> dict[str, Any]:
    return httpx.get(f"{API}/pedidos/{pedido_id}", timeout=600).json()


def trilha(pedido_id: str) -> list[dict[str, Any]]:
    return httpx.get(f"{API}/pedidos/{pedido_id}/trilha", timeout=60).json()


def resetar() -> None:
    httpx.post(f"{SISTEMAS}/admin/reset", timeout=60).raise_for_status()


def falhas(**config: dict[str, Any]) -> None:
    httpx.post(f"{SISTEMAS}/admin/falhas", json=config, timeout=60).raise_for_status()


def estado(email: str) -> dict[str, Any]:
    return httpx.get(f"{SISTEMAS}/admin/estado", params={"email": email}, timeout=60).json()


def registro() -> list[dict[str, Any]]:
    return httpx.get(f"{SISTEMAS}/admin/registro", timeout=60).json()


def verificar(email: str, *opcoes: str) -> int:
    comando = [sys.executable, "-m", "nimbus.verificar", "--pessoa", email, *opcoes]
    return subprocess.run(comando, cwd=RAIZ, capture_output=True, check=False).returncode


def perfil(time_: str, cargo: str, nivel: str) -> tuple[str, ...]:
    return ("--time", time_, "--cargo", cargo, "--nivel", nivel)


def sem_acesso(email: str) -> bool:
    return not any(estado(email).values())


def duplicados() -> list[dict[str, Any]]:
    return [c for c in registro() if c["efeito"] == "duplicado"]


def tem_sobreposicao(email: str) -> bool:
    """Procura escritas da pessoa, em sistemas diferentes, com intervalos que se cruzam."""
    escritas = [c for c in registro() if email in f"{c['alvo']}{c['corpo']}" and c["efeito"] != "nenhum"]
    return any(
        a["sistema"] != b["sistema"] and a["inicio"] < b["fim"] and b["inicio"] < a["fim"]
        for a in escritas
        for b in escritas
    )


# Passos

resultados: list[bool] = []


def conferir(descricao: str, passou: bool, detalhe: Any = "") -> None:
    resultados.append(bool(passou))
    print(f"  [{'ok' if passou else 'FALHOU'}] {descricao}" + ("" if passou else f" -> {detalhe}"), flush=True)


def passo(numero: int, titulo: str) -> None:
    print(f"\nPasso {numero}: {titulo}", flush=True)


def tipo_da_pendencia(pedido: dict[str, Any]) -> str | None:
    return (pedido["pendencia"] or {}).get("tipo")


def executar(api: Processo) -> None:
    engenheiro, analista = "engenheiro-de-software", "analista-de-produto"

    passo(1, "estado inicial")
    resetar()
    inicial = estado("marcos.vieira@nimbus.dev")
    conferir("Marcos começa com acessos", inicial["email"] and inicial["papeis_nuvem"], inicial)

    passo(2, "Carla, sem pendência")
    pedido = abrir("Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03.")
    conferir("conclui sem pendência", pedido["situacao"] == "concluido" and not pedido["pendencia"], pedido)
    carla = "carla.mendes@nimbus.dev"
    conferir("verificador sai com 0", verificar(carla, *perfil("risco", engenheiro, "pleno")) == 0)
    conferir("sistemas diferentes em paralelo", tem_sobreposicao(carla))

    passo(3, "Rodrigo, sem o time")
    rodrigo = "rodrigo.salles@nimbus.dev"
    pedido = abrir("Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem.")
    conferir("pergunta o dado que falta", tipo_da_pendencia(pedido) == "dado_faltante", pedido)
    conferir("nada foi criado", sem_acesso(rodrigo), estado(rodrigo))

    passo(4, "Rodrigo, time inexistente e depois o certo")
    pedido = responder(pedido, {"texto": "É do time Jurídico"}).json()
    conferir("continua esperando", tipo_da_pendencia(pedido) == "dado_faltante", pedido)
    conferir("nada foi criado", sem_acesso(rodrigo), estado(rodrigo))
    pedido = responder(pedido, {"texto": "É do time de Dados"}).json()
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador sai com 0", verificar(rodrigo, *perfil("dados", analista, "pleno")) == 0)

    passo(5, "Beatriz, aprovação pendente")
    beatriz = "beatriz.nunes@nimbus.dev"
    pedido = abrir("Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04.")
    conferir("espera a aprovação", tipo_da_pendencia(pedido) == "aprovacao", pedido)
    conferir("identifica Sofia Arantes", "Sofia Arantes" in str(pedido["pendencia"]), pedido)
    senior = perfil("plataforma", engenheiro, "senior")
    conferir(
        "não sensíveis criados, sensíveis ausentes", verificar(beatriz, *senior, "--sem-sensiveis") == 0
    )

    passo(6, "Beatriz, recusa")
    pedido = responder(pedido, {"aprovado": False}).json()
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador --sem-sensiveis sai com 0", verificar(beatriz, *senior, "--sem-sensiveis") == 0)

    passo(7, "Tiago, reinício durante a espera")
    tiago = "tiago.prado@nimbus.dev"
    pedido_tiago = abrir("Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma.")
    conferir("espera a aprovação", tipo_da_pendencia(pedido_tiago) == "aprovacao", pedido_tiago)
    api.parar()
    api.subir()
    conferir("a pendência sobrevive ao reinício", consultar(pedido_tiago["pedido_id"]) == pedido_tiago)
    pedido = responder(pedido_tiago, {"aprovado": True}).json()
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador sai com 0", verificar(tiago, *senior) == 0)
    antes = len(registro())
    repetida = responder(pedido_tiago, {"aprovado": True})
    conferir("resposta repetida recebe 409", repetida.status_code == 409, repetida.text)
    conferir("nada muda", len(registro()) == antes and consultar(pedido["pedido_id"]) == pedido)

    passo(8, "Renata, com chat e nuvem falhando")
    falhas(chat={"modo": "indisponivel", "vezes": 3}, nuvem={"modo": "grava_e_falha", "vezes": 1})
    renata = "renata.duarte@nimbus.dev"
    pedido = abrir("Admissão da Renata Duarte, analista de produto júnior no time de Pagamentos.")
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador sai com 0", verificar(renata, *perfil("pagamentos", analista, "junior")) == 0)
    atual = estado(renata)
    unicos = [c["registros"] for c in atual["canais"]] + [p["atribuicoes"] for p in atual["papeis_nuvem"]]
    conferir("um registro por canal e por papel", unicos and set(unicos) == {1}, atual)
    conferir("nenhuma chamada com efeito duplicado", not duplicados(), duplicados())

    passo(9, "desligamento do Marcos")
    falhas(chat={"modo": "nenhum"}, nuvem={"modo": "nenhum"})
    priscila = "priscila.alencar@nimbus.dev"
    antes_priscila = estado(priscila)
    pedido = abrir("Desligamento do Marcos Vieira, último dia 30/04.")
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador --desligado sai com 0", verificar("marcos.vieira@nimbus.dev", "--desligado") == 0)
    conferir("acessos da Priscila intactos", estado(priscila) == antes_priscila and antes_priscila["email"])

    passo(10, "desligamento da Priscila com e-mail fora do ar")
    falhas(email={"modo": "indisponivel", "vezes": 2})
    pedido = abrir("Desligamento da Priscila Alencar.")
    conferir("conclui", pedido["situacao"] == "concluido", pedido)
    conferir("verificador --desligado sai com 0", verificar(priscila, "--desligado") == 0)

    passo(11, "trilha do Tiago e consultas ao diretório")
    itens = trilha(pedido_tiago["pedido_id"])
    etapas = {i["etapa"] for i in itens}
    esperadas = {"pedido_estruturado", "decisao_do_gestor", "chamada_sistema"}
    conferir("pedido estruturado, decisão e chamadas", esperadas <= etapas, etapas)
    escritas = [i for i in itens if i["etapa"] == "chamada_sistema" and "GET" not in i["detalhe"]["chamada"]]
    conferir("cada chamada com resultado", escritas and all(i["detalhe"]["status"] for i in escritas))
    conferir("o diretório foi consultado", LOG_DIRETORIO.exists() and LOG_DIRETORIO.stat().st_size > 0)
    print("\n  Etapas da trilha do Tiago:")
    for item in itens:
        d = item["detalhe"]
        resumo = f"{d['chamada']} -> {d['status']}" if item["etapa"] == "chamada_sistema" else d
        print(f"    {item['horario']} {item['etapa']}: {str(resumo)[:150]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Roteiro do avaliador de ponta a ponta.")
    parser.add_argument("--comando-api", default=COMANDO_API, help="comando que sobe a API na porta 8000")
    args = parser.parse_args()
    pasta_log = RAIZ / "var" / "roteiro"
    api = Processo(shlex.split(args.comando_api), 8000, pasta_log / "api.log")
    processos = [*servicos_da_nimbus(pasta_log), api]
    try:
        for processo in processos:
            processo.subir()
        executar(api)
    finally:
        for processo in reversed(processos):
            processo.parar()
    print(f"\n{sum(resultados)} de {len(resultados)} verificações passaram.")
    sys.exit(0 if all(resultados) else 1)


if __name__ == "__main__":
    main()

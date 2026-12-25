"""Persistência dos pedidos em SQLite: situação, pendências, acessos e trilha.

As sessões do ADK ficam em outro arquivo. Este guarda o que a API responde e o
que precisa ser atômico, como consumir uma pendência uma única vez.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    texto TEXT NOT NULL,
    situacao TEXT NOT NULL,          -- processando, aguardando_resposta, concluido, falhou
    dados TEXT
);
CREATE TABLE IF NOT EXISTS pendencias (
    id TEXT PRIMARY KEY,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    conteudo TEXT NOT NULL,
    resposta TEXT                    -- nula enquanto ninguém respondeu
);
CREATE TABLE IF NOT EXISTS acessos (
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    operacao TEXT NOT NULL,          -- criar ou revogar
    sistema TEXT NOT NULL,
    recurso TEXT NOT NULL,
    confirmado INTEGER NOT NULL,     -- 0: escrita iniciada, efeito ainda não conferido
    PRIMARY KEY (pedido_id, operacao, sistema, recurso)
);
CREATE TABLE IF NOT EXISTS enderecos (
    email TEXT PRIMARY KEY,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    perfil TEXT NOT NULL             -- quem ocupa o endereço: nome, time, cargo e nível
);
CREATE TABLE IF NOT EXISTS trilha (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    horario TEXT NOT NULL,
    etapa TEXT NOT NULL,
    detalhe TEXT NOT NULL
);
"""


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False)


class Armazem:
    def __init__(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(caminho, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(ESQUEMA)

    def fechar(self) -> None:
        self._db.close()

    @contextmanager
    def _transacao(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # Trilha

    def registrar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        self._db.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, _json(detalhe)),
        )

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        linhas = self._db.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        )
        return [{**linha, "detalhe": json.loads(linha["detalhe"])} for linha in map(dict, linhas)]

    # Pedidos

    def criar_pedido(self, pedido_id: str, texto: str) -> None:
        with self._transacao():
            self._db.execute(
                "INSERT INTO pedidos (id, texto, situacao) VALUES (?, ?, 'processando')", (pedido_id, texto)
            )
            self.registrar(pedido_id, "pedido_recebido", {"texto": texto})

    def pedido(self, pedido_id: str) -> dict[str, Any] | None:
        linha = self._db.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        return {**dict(linha), "dados": json.loads(linha["dados"]) if linha["dados"] else None}

    def interrompidos(self) -> list[str]:
        linhas = self._db.execute("SELECT id FROM pedidos WHERE situacao = 'processando' ORDER BY rowid")
        return [linha["id"] for linha in linhas]

    def salvar_dados(self, pedido_id: str, dados: dict[str, Any]) -> None:
        with self._transacao():
            self._db.execute("UPDATE pedidos SET dados = ? WHERE id = ?", (_json(dados), pedido_id))
            self.registrar(pedido_id, "pedido_estruturado", dados)

    def encerrar(self, pedido_id: str, situacao: str, detalhe: dict[str, Any]) -> None:
        with self._transacao():
            mudou = self._db.execute(
                "UPDATE pedidos SET situacao = ? WHERE id = ? AND situacao = 'processando'",
                (situacao, pedido_id),
            ).rowcount
            if mudou:
                self.registrar(pedido_id, f"pedido_{situacao}", detalhe)

    # Pendências

    def abrir_pendencia(self, pedido_id: str, conteudo: dict[str, Any]) -> None:
        with self._transacao():
            self._db.execute(
                "INSERT OR IGNORE INTO pendencias (id, pedido_id, conteudo) VALUES (?, ?, ?)",
                (conteudo["id"], pedido_id, _json(conteudo)),
            )
            self._db.execute("UPDATE pedidos SET situacao = 'aguardando_resposta' WHERE id = ?", (pedido_id,))
            etapa = "aprovacao_solicitada" if conteudo["tipo"] == "aprovacao" else "pergunta_ao_rh"
            self.registrar(pedido_id, etapa, conteudo)

    def pendencia_aberta(self, pedido_id: str) -> dict[str, Any] | None:
        linha = self._db.execute(
            "SELECT conteudo FROM pendencias WHERE pedido_id = ? AND resposta IS NULL", (pedido_id,)
        ).fetchone()
        return json.loads(linha["conteudo"]) if linha else None

    def resposta(self, pendencia_id: str) -> dict[str, Any] | None:
        linha = self._db.execute("SELECT resposta FROM pendencias WHERE id = ?", (pendencia_id,)).fetchone()
        return json.loads(linha["resposta"]) if linha and linha["resposta"] else None

    def consumir_pendencia(self, pedido_id: str, pendencia: dict[str, Any], resposta: dict[str, Any]) -> bool:
        """Aceita a primeira resposta e recusa as seguintes, mesmo simultâneas."""
        with self._transacao():
            mudou = self._db.execute(
                "UPDATE pendencias SET resposta = ? WHERE id = ? AND pedido_id = ? AND resposta IS NULL",
                (_json(resposta), pendencia["id"], pedido_id),
            ).rowcount
            if not mudou:
                return False
            self._db.execute("UPDATE pedidos SET situacao = 'processando' WHERE id = ?", (pedido_id,))
            if pendencia["tipo"] == "aprovacao":
                detalhe = {
                    "decisao": "aprovado" if resposta["aprovado"] else "recusado",
                    "gestor": pendencia["gestor"],
                    "acessos_sensiveis": pendencia["acessos_sensiveis"],
                }
                self.registrar(pedido_id, "decisao_do_gestor", {"pendencia_id": pendencia["id"], **detalhe})
            else:
                self.registrar(pedido_id, "resposta_do_rh", {"pendencia_id": pendencia["id"], **resposta})
            return True

    # Acessos

    def iniciar_escrita(self, pedido_id: str, operacao: str, sistema: str, recurso: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO acessos VALUES (?, ?, ?, ?, 0)", (pedido_id, operacao, sistema, recurso)
        )

    def confirmar_escrita(self, pedido_id: str, operacao: str, sistema: str, recurso: str) -> None:
        """Só confirma o que este pedido iniciou: o que já existia não entra na conta dele."""
        self._db.execute(
            "UPDATE acessos SET confirmado = 1"
            " WHERE pedido_id = ? AND operacao = ? AND sistema = ? AND recurso = ?",
            (pedido_id, operacao, sistema, recurso),
        )

    def descartar_escrita(self, pedido_id: str, operacao: str, sistema: str, recurso: str) -> None:
        self._db.execute(
            "DELETE FROM acessos WHERE confirmado = 0"
            " AND pedido_id = ? AND operacao = ? AND sistema = ? AND recurso = ?",
            (pedido_id, operacao, sistema, recurso),
        )

    def escritas_em_aberto(self, pedido_id: str, operacao: str, sistema: str) -> list[str]:
        linhas = self._db.execute(
            "SELECT recurso FROM acessos"
            " WHERE pedido_id = ? AND operacao = ? AND sistema = ? AND confirmado = 0",
            (pedido_id, operacao, sistema),
        )
        return [linha["recurso"] for linha in linhas]

    def acessos(self, pedido_id: str, operacao: str) -> list[dict[str, str]]:
        linhas = self._db.execute(
            "SELECT sistema, recurso FROM acessos"
            " WHERE pedido_id = ? AND operacao = ? AND confirmado = 1 ORDER BY rowid",
            (pedido_id, operacao),
        )
        return [dict(linha) for linha in linhas]

    # Endereços de e-mail

    def reservar_endereco(
        self, email: str, pedido_id: str, perfil: dict[str, str], em_uso: bool
    ) -> dict[str, str] | None:
        """Reserva o endereço para este perfil ou devolve o perfil que o impede.

        `em_uso` diz se o endereço tem algum acesso nos sistemas. Sem acesso e sem
        pedido em andamento, a reserva antiga não vale mais.
        """
        with self._transacao():
            dono = self._db.execute(
                "SELECT e.pedido_id, e.perfil, p.situacao FROM enderecos e"
                " JOIN pedidos p ON p.id = e.pedido_id WHERE e.email = ?",
                (email,),
            ).fetchone()
            if dono is None and em_uso:
                return {}
            if dono is not None and dono["pedido_id"] != pedido_id:
                vale = em_uso or dono["situacao"] == "processando"
                if vale and json.loads(dono["perfil"]) != perfil:
                    return json.loads(dono["perfil"])
            self._db.execute(
                "INSERT INTO enderecos VALUES (?, ?, ?) ON CONFLICT (email)"
                " DO UPDATE SET pedido_id = excluded.pedido_id, perfil = excluded.perfil",
                (email, pedido_id, _json(perfil)),
            )
            return None

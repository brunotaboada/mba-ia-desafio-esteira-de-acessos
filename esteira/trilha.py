"""A trilha de auditoria: um SQLite próprio, gravado na hora em que cada coisa acontece."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id           TEXT PRIMARY KEY,
    situacao     TEXT NOT NULL,
    pendencia_id TEXT,
    pendencia    TEXT,
    pedido       TEXT
);
CREATE TABLE IF NOT EXISTS trilha (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL REFERENCES pedidos (id),
    horario   TEXT NOT NULL,
    etapa     TEXT NOT NULL,
    detalhe   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trilha_do_pedido ON trilha (pedido_id, seq);
"""

EM_ANDAMENTO = "em_andamento"


class Trilha:
    def __init__(self, caminho: Path) -> None:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        # Uma transação por comando: o que foi anotado não se perde se a API cair em seguida.
        self._banco = sqlite3.connect(caminho, isolation_level=None)
        self._banco.row_factory = sqlite3.Row
        self._banco.executescript(ESQUEMA)

    # Trilha

    def anotar(self, pedido_id: str, etapa: str, **detalhe: Any) -> None:
        horario = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self._banco.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, horario, etapa, json.dumps(detalhe, ensure_ascii=False)),
        )

    def itens(self, pedido_id: str) -> list[dict[str, Any]]:
        linhas = self._banco.execute("SELECT * FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,))
        return [{"horario": x["horario"], "etapa": x["etapa"], "detalhe": json.loads(x["detalhe"])} for x in linhas]

    def detalhes(self, pedido_id: str, etapa: str) -> list[dict[str, Any]]:
        return [item["detalhe"] for item in self.itens(pedido_id) if item["etapa"] == etapa]

    # Pedidos

    def abrir(self, pedido_id: str) -> None:
        self._banco.execute("INSERT INTO pedidos (id, situacao) VALUES (?, ?)", (pedido_id, EM_ANDAMENTO))

    def consultar(self, pedido_id: str) -> dict[str, Any] | None:
        linha = self._banco.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if linha is None:
            return None
        campos = {campo: json.loads(linha[campo]) if linha[campo] else None for campo in ("pendencia", "pedido")}
        return {"situacao": linha["situacao"], **campos}

    def guardar_pedido(self, pedido_id: str, pedido: dict[str, Any]) -> None:
        self._banco.execute("UPDATE pedidos SET pedido = ? WHERE id = ?", (json.dumps(pedido, ensure_ascii=False), pedido_id))

    def abrir_pendencia(self, pedido_id: str, pendencia: dict[str, Any]) -> None:
        self._banco.execute(
            "UPDATE pedidos SET pendencia_id = ?, pendencia = ? WHERE id = ?",
            (pendencia["id"], json.dumps(pendencia, ensure_ascii=False), pedido_id),
        )

    def baixar_pendencia(self, pedido_id: str, pendencia_id: str) -> bool:
        """Consome a pendência. Só a primeira resposta consegue; as outras recebem False."""
        baixa = self._banco.execute(
            "UPDATE pedidos SET pendencia_id = NULL, pendencia = NULL, situacao = ? WHERE id = ? AND pendencia_id = ?",
            (EM_ANDAMENTO, pedido_id, pendencia_id),
        )
        return baixa.rowcount == 1

    def encerrar_rodada(self, pedido_id: str, situacao: str) -> None:
        self._banco.execute("UPDATE pedidos SET situacao = ? WHERE id = ?", (situacao, pedido_id))

    def interrompidos(self) -> list[str]:
        """Pedidos que estavam rodando quando a API caiu."""
        linhas = self._banco.execute("SELECT id FROM pedidos WHERE situacao = ?", (EM_ANDAMENTO,))
        return [linha["id"] for linha in linhas]

    def fechar(self) -> None:
        self._banco.close()

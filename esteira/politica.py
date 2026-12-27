"""Garantia 1: quem decide acesso é a política, aplicada em código."""

import json
from typing import Any

from esteira.config import POLITICA
from esteira.modelos import Acesso, Sistema

CHAVES: dict[str, Sistema] = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}
CONTA_DE_EMAIL = "conta"


def _politica() -> dict[str, Any]:
    return json.loads(POLITICA.read_text(encoding="utf-8"))


def _somar(politica: dict[str, Any], blocos: list[dict[str, Any]]) -> list[Acesso]:
    """Soma os blocos, sem repetir o que aparece em mais de um."""
    acessos = [Acesso(sistema="email", recurso=CONTA_DE_EMAIL)] if any(b.get("email") for b in blocos) else []
    for chave, sistema in CHAVES.items():
        sensiveis = politica["sensiveis"].get(chave, [])
        recursos = dict.fromkeys(recurso for bloco in blocos for recurso in bloco.get(chave, []))
        acessos += [Acesso(sistema=sistema, recurso=r, sensivel=r in sensiveis) for r in recursos]
    return acessos


def acessos_da_admissao(time: str, nivel: str) -> list[Acesso]:
    """`todos` + bloco do time + bloco do nível. Time ou nível fora da política é erro, e não acesso a menos."""
    politica = _politica()
    return _somar(politica, [politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel]])


def acessos_da_politica() -> list[Acesso]:
    """Tudo que a política conhece: é onde o desligamento procura."""
    politica = _politica()
    blocos = [politica["todos"], *politica["por_time"].values(), *politica["por_nivel"].values(), politica["sensiveis"]]
    return _somar(politica, blocos)

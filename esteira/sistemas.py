"""Garantias 3 e 5: os quatro sistemas da Nimbus, com cada acesso criado ou revogado uma vez só.

Nenhuma escrita é repetida às cegas. Toda tentativa começa por uma consulta, e só escreve o que
ela mostra que falta. É isso que resolve a chamada que gravou e respondeu erro: na tentativa
seguinte, a consulta já encontra o acesso.
"""

import asyncio
from typing import Any

import httpx

from esteira.config import URL_SISTEMAS
from esteira.modelos import Sistema
from esteira.trilha import Trilha

TEMPO_LIMITE = 60.0


class SistemaIndisponivel(Exception):
    """O sistema não respondeu ou respondeu 5xx. Não dá para saber se gravou: vale consultar e tentar de novo."""


class Sistemas:
    """Os acessos de uma pessoa, em nome de um pedido. Cada chamada vai para a trilha na hora."""

    def __init__(self, pedido_id: str, email: str, trilha: Trilha) -> None:
        self._pedido_id = pedido_id
        self._email = email
        self._trilha = trilha
        self._http = httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=TEMPO_LIMITE)

    async def __aenter__(self) -> "Sistemas":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.aclose()

    async def criar(self, sistema: Sistema, recursos: list[str]) -> list[str]:
        """Garante os recursos. Pode ser chamado quantas vezes for: só escreve o que falta."""
        for recurso in recursos:
            if not await self._atribuicoes(sistema, recurso):
                await self._escrever_criacao(sistema, recurso)
            self._confirmar("acesso_criado", sistema, recurso)
        return recursos

    async def revogar(self, sistema: Sistema, recursos: list[str]) -> list[str]:
        """Remove o que a pessoa tiver nos recursos e termina só quando a consulta não encontra mais nada."""
        for recurso in recursos:
            while atribuicoes := await self._atribuicoes(sistema, recurso):
                for atribuicao in atribuicoes:
                    await self._chamar(sistema, "DELETE", self._caminho(sistema, recurso, atribuicao), recurso, aceitar=(404,))
            self._confirmar("acesso_revogado", sistema, recurso)
        return recursos

    def _confirmar(self, etapa: str, sistema: Sistema, recurso: str) -> None:
        """Anota o acesso uma vez só, e só se foi este pedido que escreveu nele."""
        alvo = {"sistema": sistema, "recurso": recurso}
        escreveu = any(
            c["metodo"] != "GET" and alvo.items() <= c.items() for c in self._trilha.detalhes(self._pedido_id, "chamada_sistema")
        )
        if escreveu and alvo not in self._trilha.detalhes(self._pedido_id, etapa):
            self._trilha.anotar(self._pedido_id, etapa, **alvo)

    async def _atribuicoes(self, sistema: Sistema, recurso: str) -> list[str]:
        """Os registros da pessoa no recurso, um por atribuição. Vazio quando ela não tem o acesso."""
        if sistema == "nuvem":
            corpo = await self._chamar(sistema, "GET", "/nuvem/papeis", recurso, params={"email": self._email})
            return [a["id"] for a in corpo["atribuicoes"] if a["papel"] == recurso]
        if sistema == "email":
            presente = self._email in (await self._chamar(sistema, "GET", "/email/contas", recurso))["contas"]
        elif sistema == "github":
            presente = self._email in (await self._chamar(sistema, "GET", f"/github/times/{recurso}/membros", recurso))["membros"]
        else:
            registros = (await self._chamar(sistema, "GET", f"/chat/canais/{recurso}/membros", recurso))["registros"]
            presente = any(r["email"] == self._email for r in registros)
        return [self._email] if presente else []

    async def _escrever_criacao(self, sistema: Sistema, recurso: str) -> None:
        corpo = {"email": self._email}
        if sistema == "email":
            await self._chamar(sistema, "POST", "/email/contas", recurso, json=corpo, aceitar=(409,))
        elif sistema == "github":
            await self._chamar(sistema, "PUT", self._caminho(sistema, recurso, self._email), recurso)
        elif sistema == "chat":
            # Segunda proteção: se a primeira chamada ainda estiver em trânsito, a chave junta as duas.
            chave = {"Idempotency-Key": f"{self._pedido_id}:{recurso}:{self._email}"}
            await self._chamar(sistema, "POST", f"/chat/canais/{recurso}/membros", recurso, json=corpo, headers=chave)
        else:
            await self._chamar(sistema, "POST", "/nuvem/papeis", recurso, json={**corpo, "papel": recurso})

    @staticmethod
    def _caminho(sistema: Sistema, recurso: str, atribuicao: str) -> str:
        return {
            "email": f"/email/contas/{atribuicao}",
            "github": f"/github/times/{recurso}/membros/{atribuicao}",
            "chat": f"/chat/canais/{recurso}/membros/{atribuicao}",
            "nuvem": f"/nuvem/papeis/{atribuicao}",
        }[sistema]

    async def _chamar(
        self, sistema: Sistema, metodo: str, caminho: str, recurso: str, aceitar: tuple[int, ...] = (), **opcoes: Any
    ) -> Any:
        chamada = {"sistema": sistema, "metodo": metodo, "caminho": caminho, "recurso": recurso}
        try:
            resposta = await self._http.request(metodo, caminho, **opcoes)
        except httpx.TransportError as erro:
            self._trilha.anotar(self._pedido_id, "chamada_sistema", **chamada, status=None, resultado=type(erro).__name__)
            raise SistemaIndisponivel(f"{sistema} não respondeu a {metodo} {caminho}") from erro
        except asyncio.CancelledError:
            # Outro ramo falhou e o ADK cancelou este. A chamada saiu, e a trilha precisa saber.
            self._trilha.anotar(self._pedido_id, "chamada_sistema", **chamada, status=None, resultado="cancelada")
            raise
        resultado = "ok" if resposta.is_success else "aceito" if resposta.status_code in aceitar else "erro"
        self._trilha.anotar(self._pedido_id, "chamada_sistema", **chamada, status=resposta.status_code, resultado=resultado)
        if resposta.is_server_error or resposta.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise SistemaIndisponivel(f"{sistema} respondeu {resposta.status_code} a {metodo} {caminho}")
        if resultado == "erro":
            resposta.raise_for_status()
        return resposta.json() if resposta.content else None

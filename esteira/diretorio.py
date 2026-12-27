"""O diretório da empresa, consultado somente pelo servidor MCP."""

import json
from contextlib import asynccontextmanager
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from esteira.config import URL_DIRETORIO


class DiretorioIndisponivel(Exception):
    """O servidor MCP não respondeu. Vale tentar de novo."""


class Diretorio:
    def __init__(self, sessao: ClientSession) -> None:
        self._sessao = sessao

    async def _consultar(self, ferramenta: str, **argumentos: str) -> dict[str, Any]:
        resultado = await self._sessao.call_tool(ferramenta, argumentos)
        if resultado.isError:
            raise DiretorioIndisponivel(f"{ferramenta} respondeu erro")
        return resultado.structuredContent or json.loads(resultado.content[0].text)

    async def times(self) -> list[dict[str, Any]]:
        return (await self._consultar("listar_times"))["times"]

    async def time(self, id_do_time: str) -> dict[str, Any]:
        return await self._consultar("consultar_time", nome_ou_id=id_do_time)

    async def cargos_e_niveis(self) -> tuple[list[dict[str, Any]], list[str]]:
        resposta = await self._consultar("listar_cargos")
        return resposta["cargos"], resposta["niveis"]

    async def colaborador(self, nome_ou_email: str) -> dict[str, Any] | None:
        resposta = await self._consultar("consultar_colaborador", nome_ou_email=nome_ou_email)
        return resposta if resposta["encontrado"] else None


@asynccontextmanager
async def abrir_diretorio():
    falha: BaseException | None = None
    try:
        async with streamable_http_client(URL_DIRETORIO) as (leitura, escrita, _), ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            try:
                yield Diretorio(sessao)
            except Exception as erro:  # do código que usa o diretório, e não da conexão
                falha = erro
    except Exception as erro:
        # O cliente MCP embrulha a falha de rede num grupo de exceções.
        raise DiretorioIndisponivel(f"diretório fora do ar em {URL_DIRETORIO}") from erro
    if falha:
        raise falha

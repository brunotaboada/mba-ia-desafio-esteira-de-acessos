"""A API da esteira. Cada pedido é uma sessão do ADK, gravada em disco."""

import asyncio
import logging
import os
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from google.adk.apps import App
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from esteira.config import BANCO_DA_TRILHA, BANCO_DAS_SESSOES, MODELO
from esteira.modelos import Pedido
from esteira.plugin import PEDIR_RESPOSTA, PluginDaTrilha
from esteira.trilha import Trilha
from esteira.workflow import montar_workflow

USUARIO = "rh"
registro = logging.getLogger("esteira")


class NovoPedido(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    texto: str = Field(min_length=1)


class RespostaDoRH(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    texto: str = Field(min_length=1)


class DecisaoDoGestor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aprovado: StrictBool


class NovaResposta(BaseModel):
    pendencia_id: str
    resposta: RespostaDoRH | DecisaoDoGestor


class Acessos(BaseModel):
    criados: list[dict[str, str]]
    revogados: list[dict[str, str]]


class PedidoNaApi(BaseModel):
    pedido_id: str
    situacao: str
    pendencia: dict[str, Any] | None
    pedido: Pedido | None
    acessos: Acessos


class Esteira:
    """Liga a API, o Runner do ADK e a trilha."""

    def __init__(self, modelo: str | BaseLlm = MODELO) -> None:
        self.trilha = Trilha(BANCO_DA_TRILHA)
        self._travas: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        app = App(name="esteira", root_agent=montar_workflow(self.trilha, modelo), plugins=[PluginDaTrilha(self.trilha)])
        sessoes = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{BANCO_DAS_SESSOES}")
        self._runner = Runner(app=app, session_service=sessoes)
        for pedido_id in self.trilha.interrompidos():
            self.trilha.anotar(pedido_id, "pedido_falhou", motivo="a API parou no meio do processamento")
            self.trilha.encerrar_rodada(pedido_id, "falhou")

    async def fechar(self) -> None:
        await self._runner.close()
        self.trilha.fechar()

    async def abrir(self, texto: str) -> PedidoNaApi:
        pedido_id = uuid.uuid4().hex
        self.trilha.abrir(pedido_id)
        async with self._travas[pedido_id]:
            await self._runner.session_service.create_session(app_name="esteira", user_id=USUARIO, session_id=pedido_id)
            await self._rodar(pedido_id, types.Part(text=texto))
            return self._ver(pedido_id)

    async def responder(self, pedido_id: str, nova: NovaResposta) -> PedidoNaApi:
        self._ver(pedido_id)
        async with self._travas[pedido_id]:
            pendencia = self.trilha.consultar(pedido_id)["pendencia"]
            if pendencia is None or pendencia["id"] != nova.pendencia_id:
                raise HTTPException(409, "Não existe pendência com esse id nesse pedido.")
            esperado = DecisaoDoGestor if pendencia["tipo"] == "aprovacao" else RespostaDoRH
            if not isinstance(nova.resposta, esperado):
                raise HTTPException(422, f"Uma pendência do tipo {pendencia['tipo']} espera {list(esperado.model_fields)}.")
            if not self.trilha.baixar_pendencia(pedido_id, nova.pendencia_id):
                raise HTTPException(409, "Essa pendência já foi respondida.")
            resposta = nova.resposta.model_dump()
            # A resposta vai com o contexto da pendência: a pergunta para o agente, o gestor para a trilha.
            contexto = {"gestor": pendencia["gestor"]} if "gestor" in pendencia else {"pergunta": pendencia["mensagem"]}
            retorno = types.FunctionResponse(id=nova.pendencia_id, name=PEDIR_RESPOSTA, response={**resposta, **contexto})
            await self._rodar(pedido_id, types.Part(function_response=retorno))
            return self._ver(pedido_id)

    async def consultar(self, pedido_id: str) -> PedidoNaApi:
        self._ver(pedido_id)
        async with self._travas[pedido_id]:  # espera a rodada em curso, se houver
            return self._ver(pedido_id)

    async def _rodar(self, pedido_id: str, parte: types.Part) -> None:
        """Roda o workflow até ele concluir ou parar esperando uma pessoa."""
        mensagem = types.Content(role="user", parts=[parte])
        motivo = "o workflow terminou sem concluir"
        try:
            async for _ in self._runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
                pass
        except Exception as erro:
            registro.exception("O pedido %s falhou", pedido_id)
            motivo = f"{type(erro).__name__}: {erro}"
        if self.trilha.consultar(pedido_id)["pendencia"]:
            situacao = "aguardando_resposta"
        elif self.trilha.detalhes(pedido_id, "pedido_concluido"):
            situacao = "concluido"
        else:
            situacao = "falhou"
            self.trilha.anotar(pedido_id, "pedido_falhou", motivo=motivo)
        self.trilha.encerrar_rodada(pedido_id, situacao)

    def _ver(self, pedido_id: str) -> PedidoNaApi:
        guardado = self.trilha.consultar(pedido_id)
        if guardado is None:
            raise HTTPException(404, "Pedido não encontrado.")
        return PedidoNaApi(
            pedido_id=pedido_id,
            **guardado,
            acessos=Acessos(
                criados=self.trilha.detalhes(pedido_id, "acesso_criado"),
                revogados=self.trilha.detalhes(pedido_id, "acesso_revogado"),
            ),
        )


def criar_api(modelo: str | BaseLlm = MODELO) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(api: FastAPI):
        api.state.esteira = Esteira(modelo)
        yield
        await api.state.esteira.fechar()

    api = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)

    @api.post("/pedidos", status_code=201)
    async def abrir(corpo: NovoPedido, request: Request) -> PedidoNaApi:
        return await request.app.state.esteira.abrir(corpo.texto)

    @api.post("/pedidos/{pedido_id}/respostas")
    async def responder(pedido_id: str, corpo: NovaResposta, request: Request) -> PedidoNaApi:
        return await request.app.state.esteira.responder(pedido_id, corpo)

    @api.get("/pedidos/{pedido_id}")
    async def consultar(pedido_id: str, request: Request) -> PedidoNaApi:
        return await request.app.state.esteira.consultar(pedido_id)

    @api.get("/pedidos/{pedido_id}/trilha")
    async def trilha(pedido_id: str, request: Request) -> list[dict[str, Any]]:
        await request.app.state.esteira.consultar(pedido_id)
        return request.app.state.esteira.trilha.itens(pedido_id)

    return api


def main() -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit("Defina GOOGLE_API_KEY no .env. A chave é criada no Google AI Studio.")
    # As tentativas que falham já estão na trilha; o rastro completo de cada uma só polui o terminal.
    logging.getLogger("google_adk.google.adk.workflow._node_runner").setLevel(logging.CRITICAL)
    uvicorn.run(criar_api(), host="127.0.0.1", port=8000)

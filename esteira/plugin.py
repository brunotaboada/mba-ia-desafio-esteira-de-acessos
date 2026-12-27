"""Plugin do ADK que leva para a trilha o que passa pelo Runner: perguntas, respostas e falhas."""

from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins import BasePlugin
from google.genai import types

from esteira.trilha import Trilha

PEDIR_RESPOSTA = "adk_request_input"
ETAPA_DA_PERGUNTA = {"dado_faltante": "pergunta_ao_rh", "aprovacao": "aprovacao_pedida"}


class PluginDaTrilha(BasePlugin):
    def __init__(self, trilha: Trilha) -> None:
        super().__init__(name="trilha")
        self._trilha = trilha

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.text:
                self._trilha.anotar(pedido_id, "pedido_recebido", texto=parte.text)
            elif resposta := parte.function_response:
                dados: dict[str, Any] = resposta.response or {}
                if "aprovado" in dados:
                    self._trilha.anotar(pedido_id, "decisao_do_gestor", **dados)
                else:
                    self._trilha.anotar(pedido_id, "resposta_do_rh", texto=dados["texto"])
        return None

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        pedido_id = invocation_context.session.id
        for chamada in event.get_function_calls():
            if chamada.name == PEDIR_RESPOSTA:
                dados = chamada.args["payload"]
                pendencia = {"id": chamada.id, "tipo": dados["tipo"], "mensagem": chamada.args["message"]}
                pendencia |= {campo: dados[campo] for campo in ("gestor", "acessos") if campo in dados}
                self._trilha.abrir_pendencia(pedido_id, pendencia)
                self._trilha.anotar(pedido_id, ETAPA_DA_PERGUNTA[dados["tipo"]], **pendencia)
        if event.error_code:
            no = event.node_info.path.split("/")[-1].split("@")[0]
            self._trilha.anotar(pedido_id, "tentativa_falhou", no=no, erro=event.error_code, mensagem=event.error_message)
        return None

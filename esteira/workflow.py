"""O grafo da esteira.

    receber ─> leitor ─> conferir ─┬─ perguntar ──> perguntar_ao_rh ─> anotar_resposta ─> leitor
                                   │
                                   ├─ admissao ───> planejar_admissao ─┬─> criar_{email, github, chat, nuvem} ─────────┐
                                   │                                   └─> pedir_aprovacao ─> aplicar_decisao           │
                                   │                                         └─> liberar_{email, github, chat, nuvem} ─┤
                                   │                                                            juntar_admissao <──────┘
                                   │                                                                   └─> concluir
                                   └─ desligamento > planejar_desligamento ─> revogar_{email, github, chat, nuvem}
                                                                                └─> juntar_desligamento ─> concluir
"""

from collections.abc import AsyncGenerator, Callable
from typing import Any

from google.adk.agents.context import Context
from google.adk.events import RequestInput
from google.adk.models import BaseLlm
from google.adk.workflow import START, FunctionNode, JoinNode, RetryConfig, Workflow

from esteira.conferencia import conferir as conferir_no_diretorio
from esteira.conferencia import montar_pedido
from esteira.diretorio import DiretorioIndisponivel, abrir_diretorio
from esteira.leitor import criar_leitor
from esteira.modelos import SISTEMAS, Gestor, Leitura, Plano, Sistema
from esteira.politica import acessos_da_admissao, acessos_da_politica
from esteira.sistemas import SistemaIndisponivel, Sistemas
from esteira.trilha import Trilha

# Garantias 3 e 5: insiste por cerca de três minutos. Cada tentativa recomeça consultando o que já existe.
INSISTIR = RetryConfig(
    max_attempts=25,
    initial_delay=0.5,
    backoff_factor=1.5,
    max_delay=10,
    jitter=0.2,
    exceptions=[SistemaIndisponivel, DiretorioIndisponivel],
)


def _conversa(falas: list[dict[str, str]]) -> str:
    return "\n".join(f"{fala['autor']}: {fala['texto']}" for fala in falas)


def montar_workflow(trilha: Trilha, modelo: str | BaseLlm) -> Workflow:
    # --- Leitura e conferência ---

    def receber(ctx: Context, node_input: str) -> str:
        ctx.state["conversa"] = [{"autor": "RH", "texto": node_input}]
        ctx.state["confirmado"] = {}
        return _conversa(ctx.state["conversa"])

    async def conferir(ctx: Context, node_input: Leitura) -> Any:
        falas = [fala["texto"] for fala in ctx.state["conversa"] if fala["autor"] == "RH"]
        async with abrir_diretorio() as diretorio:
            campos, perguntas = await conferir_no_diretorio(node_input, falas, ctx.state["confirmado"], diretorio)
            gestor = (await diretorio.time(campos["time"]))["gestor"] if campos.get("time") else None
        trilha.anotar(ctx.session.id, "pedido_extraido", lido_pelo_agente=node_input.model_dump(), conferido=campos)
        if perguntas:
            ctx.state["confirmado"] = campos
            ctx.route = "perguntar"
            return " ".join(perguntas)
        pedido = montar_pedido(campos).model_dump()
        trilha.guardar_pedido(ctx.session.id, pedido)
        ctx.route = campos["tipo"]
        return {"pedido": pedido, "email": campos["email"], "gestor": gestor}

    async def perguntar_ao_rh(node_input: str) -> AsyncGenerator[RequestInput, None]:
        yield RequestInput(message=node_input, payload={"tipo": "dado_faltante"})

    def anotar_resposta(ctx: Context, node_input: dict[str, Any]) -> str:
        novas = [{"autor": "Esteira", "texto": node_input["pergunta"]}, {"autor": "RH", "texto": node_input["texto"]}]
        ctx.state["conversa"] = ctx.state["conversa"] + novas
        return _conversa(ctx.state["conversa"])

    # --- Garantia 1: a política decide ---

    def planejar_admissao(ctx: Context, node_input: dict[str, Any]) -> Plano:
        pedido = node_input["pedido"]
        acessos = acessos_da_admissao(pedido["time"], pedido["nivel"])
        trilha.anotar(ctx.session.id, "politica_aplicada", acessos=[a.model_dump() for a in acessos])
        gestor = Gestor(nome=node_input["gestor"]["nome"], email=node_input["gestor"]["email"])
        plano = Plano(email=node_input["email"], acessos=acessos, gestor=gestor)
        ctx.state["plano"] = plano.model_dump()
        return plano

    def planejar_desligamento(node_input: dict[str, Any]) -> Plano:
        # Aqui o sensível não importa: tudo sai.
        acessos = [a.model_copy(update={"sensivel": False}) for a in acessos_da_politica()]
        return Plano(email=node_input["email"], acessos=acessos)

    # --- Garantia 2: nada sensível sem o gestor ---

    async def pedir_aprovacao(node_input: Plano) -> AsyncGenerator[Any, None]:
        """Pausa só este ramo. A resposta do gestor vira a saída do nó."""
        sensiveis = [a.model_dump(include={"sistema", "recurso"}) for a in node_input.acessos if a.sensivel]
        if not sensiveis:
            yield {"aprovado": None}
            return
        lista = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in sensiveis)
        yield RequestInput(
            message=f"{node_input.gestor.nome}, você aprova estes acessos sensíveis para {node_input.email}? {lista}",
            payload={"tipo": "aprovacao", "gestor": node_input.gestor.model_dump(), "acessos": sensiveis},
        )

    def aplicar_decisao(ctx: Context, node_input: dict[str, Any]) -> Plano:
        plano = Plano.model_validate(ctx.state["plano"])
        if node_input["aprovado"] is not True:
            plano.acessos = [a for a in plano.acessos if not a.sensivel]
        return plano

    # --- Garantia 4: um nó por sistema, todos ao mesmo tempo ---

    def no_de_sistema(prefixo: str, sistema: Sistema, *, sensivel: bool, operacao: Callable[..., Any]) -> FunctionNode:
        async def executar(ctx: Context, node_input: Plano) -> list[str]:
            async with Sistemas(ctx.session.id, node_input.email, trilha) as sistemas:
                return await operacao(sistemas, sistema, node_input.do_sistema(sistema, sensivel=sensivel))

        return FunctionNode(func=executar, name=f"{prefixo}_{sistema}", retry_config=INSISTIR)

    criar = tuple(no_de_sistema("criar", s, sensivel=False, operacao=Sistemas.criar) for s in SISTEMAS)
    liberar = tuple(no_de_sistema("liberar", s, sensivel=True, operacao=Sistemas.criar) for s in SISTEMAS)
    revogar = tuple(no_de_sistema("revogar", s, sensivel=False, operacao=Sistemas.revogar) for s in SISTEMAS)

    def concluir(ctx: Context) -> str:
        trilha.anotar(ctx.session.id, "pedido_concluido")
        return "concluido"

    leitor = criar_leitor(modelo)
    conferir_no = FunctionNode(func=conferir, retry_config=INSISTIR)
    concluir_no = FunctionNode(func=concluir)
    juntar_admissao = JoinNode(name="juntar_admissao")
    juntar_desligamento = JoinNode(name="juntar_desligamento")

    return Workflow(
        name="esteira_de_acessos",
        edges=[
            (START, receber, leitor, conferir_no),
            (
                conferir_no,
                {
                    "perguntar": perguntar_ao_rh,
                    "admissao": planejar_admissao,
                    "desligamento": planejar_desligamento,
                },
            ),
            (perguntar_ao_rh, anotar_resposta, leitor),
            (planejar_admissao, criar, juntar_admissao),
            (planejar_admissao, pedir_aprovacao, aplicar_decisao, liberar, juntar_admissao, concluir_no),
            (planejar_desligamento, revogar, juntar_desligamento, concluir_no),
        ],
    )

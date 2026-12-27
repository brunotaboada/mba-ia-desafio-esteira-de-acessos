"""Os dados que circulam pelo workflow."""

from typing import Literal

from pydantic import BaseModel, Field

Tipo = Literal["admissao", "desligamento"]
Sistema = Literal["email", "github", "chat", "nuvem"]
SISTEMAS: tuple[Sistema, ...] = ("email", "github", "chat", "nuvem")


class Leitura(BaseModel):
    """O que o modelo leu no texto do RH. São trechos copiados, e não decisões."""

    tipo: Tipo | None = Field(description="admissao quando a pessoa entra na empresa, desligamento quando ela sai")
    pessoa: str | None = Field(description="nome completo da pessoa, ou o e-mail se só ele foi dito")
    time: str | None = Field(description="trecho do RH que diz o time, copiado como está")
    cargo: str | None = Field(description="trecho do RH que diz o cargo, copiado como está, sem o nível")
    nivel: str | None = Field(description="trecho do RH que diz o nível ou senioridade, copiado como está")


class Pedido(BaseModel):
    """O pedido conferido no diretório. Time, cargo e nível são ids que existem lá."""

    tipo: Tipo
    pessoa: str
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class Acesso(BaseModel):
    sistema: Sistema
    recurso: str
    sensivel: bool = False


class Gestor(BaseModel):
    nome: str
    email: str


class Plano(BaseModel):
    """O que fazer, já decidido pela política. No desligamento, os acessos são os que podem existir."""

    email: str
    acessos: list[Acesso]
    gestor: Gestor | None = None

    def do_sistema(self, sistema: Sistema, *, sensivel: bool) -> list[str]:
        return [a.recurso for a in self.acessos if a.sistema == sistema and a.sensivel == sensivel]

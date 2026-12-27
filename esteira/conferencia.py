"""Confere no diretório o que o modelo leu. Aqui não há modelo: é comparação de texto."""

import re
import unicodedata

from esteira.diretorio import Diretorio
from esteira.modelos import Leitura, Pedido

# Palavras que podem acompanhar um nome sem mudar o que ele diz: "é do time de Dados".
GENERICAS = set("a o e do da de no na em como nivel cargo time equipe squad area setor".split())
ABREVIACOES = {"jr": "junior", "pl": "pleno", "sr": "senior", "eng": "engenheiro"}


def normalizar(texto: str) -> str:
    """Minúsculas, sem acento e só com letras e números, separados por um espaço."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    sem_acento = "".join(c for c in decomposto if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", sem_acento))


def _radicais(texto: str) -> set[str]:
    """As palavras sem gênero nem número: engenheira e engenheiro são iguais."""
    palavras = {ABREVIACOES.get(p, p) for p in normalizar(texto).split()} - GENERICAS
    return {re.sub(r"(as|os|es|a|o|e|s)$", "", p) if len(p) > 3 else p for p in palavras}


def encontrar(trecho: str, opcoes: dict[str, str], tolerar: set[str] | None = None) -> str | None:
    """O id da única opção que o trecho diz, ou None. Sobra de palavra desconhecida também é None.

    Assim, "Dados Mestres" não vira o time Dados.
    """
    ditos = _radicais(trecho)
    achadas = [
        id_ for id_, nome in opcoes.items() if (partes := _radicais(nome)) <= ditos and ditos - partes <= (tolerar or set())
    ]
    return achadas[0] if len(achadas) == 1 else None


def foi_dito(trecho: str | None, falas: list[str], *, junto: bool = False) -> bool:
    """O trecho está mesmo no que o RH escreveu. É o que impede o modelo de completar um dado.

    Com `junto`, as palavras precisam estar lado a lado. Sem ele, basta estarem na mesma fala:
    em "engenheira plena de software", o cargo tem uma palavra no meio.
    """
    dito = normalizar(trecho or "")
    if not dito:
        return False
    if junto:
        return any(f" {dito} " in f" {normalizar(fala)} " for fala in falas)
    return any(set(dito.split()) <= set(normalizar(fala).split()) for fala in falas)


def _sem_o_cargo(fala: str, cargo: str) -> str:
    """A fala sem uma ocorrência das palavras do cargo. Em "engenheira de dados", "dados" não é o time."""
    palavras, do_cargo = normalizar(fala).split(), normalizar(cargo).split()
    if set(do_cargo) <= set(palavras):
        for palavra in do_cargo:
            if palavra in palavras:
                palavras.remove(palavra)
    return " ".join(palavras)


def email_da_pessoa(nome: str) -> str:
    partes = nome.split()
    primeiro, ultimo = (normalizar(p).replace(" ", "") for p in (partes[0], partes[-1]))
    return f"{primeiro}.{ultimo}@nimbus.dev"


async def conferir(leitura: Leitura, falas: list[str], confirmado: dict, diretorio: Diretorio) -> tuple[dict, list[str]]:
    """Devolve os campos confirmados até aqui e as perguntas que faltam responder.

    `confirmado` traz o que as rodadas anteriores já resolveram: um campo que o modelo deixou
    de citar não se perde, e um valor novo que não existe no diretório derruba o antigo.
    """
    citado = {campo: valor for campo, valor in leitura if campo != "tipo" and foi_dito(valor, falas, junto=campo == "pessoa")}
    if {"time", "cargo"} <= citado.keys() and not foi_dito(citado["time"], [_sem_o_cargo(f, citado["cargo"]) for f in falas]):
        del citado["time"]
    campos = {**confirmado, **({"tipo": leitura.tipo} if leitura.tipo else {})}
    perguntas: list[str] = []

    if "pessoa" in citado:
        campos["pessoa"] = citado["pessoa"].strip()
    colaborador = await diretorio.colaborador(campos["pessoa"]) if campos.get("pessoa") else None

    if not campos.get("tipo"):
        perguntas.append("O pedido é de admissão ou de desligamento?")
    if not campos.get("pessoa"):
        perguntas.append("Qual é o nome completo da pessoa?")
    elif campos.get("tipo") == "desligamento":
        if colaborador:
            campos["pessoa"], campos["email"] = colaborador["nome"], colaborador["email"]
        else:
            perguntas.append(f"Não encontrei {campos['pessoa']} no diretório. Qual é o nome completo ou o e-mail de quem sai?")
    elif campos.get("tipo") == "admissao":
        if colaborador:
            perguntas.append(f"{campos['pessoa']} já está no diretório. É mesmo uma admissão? Se for, qual é o nome completo?")
        elif len(campos["pessoa"].split()) < 2 or "@" in campos["pessoa"]:
            perguntas.append(f"Qual é o nome completo de {campos['pessoa']}?")
        else:
            campos["email"] = email_da_pessoa(campos["pessoa"])

    if campos.get("tipo") == "desligamento":
        return {k: v for k, v in campos.items() if k in ("tipo", "pessoa", "email")}, perguntas

    pessoa = campos.get("pessoa") or "quem entra"
    times = {t["id"]: t["nome"] for t in await diretorio.times()}
    cargos, ids_dos_niveis = await diretorio.cargos_e_niveis()
    niveis = {n: n for n in ids_dos_niveis}
    radicais_dos_niveis = {r for n in niveis for r in _radicais(n)}
    opcoes = {
        "time": ("time", times, set()),
        "cargo": ("cargo", {c["id"]: c["nome"] for c in cargos}, radicais_dos_niveis),
        "nivel": ("nível", niveis, _radicais(citado.get("cargo", ""))),
    }
    for campo, (rotulo, validos, tolerar) in opcoes.items():
        if campo in citado:
            campos[campo] = encontrar(citado[campo], validos, tolerar)
        if not campos.get(campo):
            problema = f"Não existe o {rotulo} “{citado[campo]}” no diretório. " if campo in citado else ""
            perguntas.append(f"{problema}Qual é o {rotulo} de {pessoa}? Opções: {', '.join(validos.values())}.")
    return campos, perguntas


def montar_pedido(campos: dict) -> Pedido:
    return Pedido(**{k: v for k, v in campos.items() if k in Pedido.model_fields})

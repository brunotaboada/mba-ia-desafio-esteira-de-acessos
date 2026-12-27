# Acesso na medida: a esteira de acessos da Nimbus

O RH escreve um pedido em texto livre, e a esteira cria exatamente os acessos que a política prevê, uma vez só, com aprovação do gestor para o que é sensível. No desligamento, tira tudo.

O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

## Arquitetura

Uma API em FastAPI recebe os pedidos. Cada pedido é uma sessão do Google ADK 2.17.1, e um único `Workflow` atende admissão e desligamento.

```mermaid
flowchart TD
    receber --> leitor["leitor (agente)"] --> conferir
    conferir -- perguntar --> perguntar_ao_rh{{"perguntar_ao_rh (pausa)"}} --> anotar_resposta --> leitor
    conferir -- admissao --> planejar_admissao
    planejar_admissao --> criar["criar_email · criar_github · criar_chat · criar_nuvem"] --> juntar_admissao
    planejar_admissao --> pedir_aprovacao{{"pedir_aprovacao (pausa)"}} --> aplicar_decisao
    aplicar_decisao --> liberar["liberar_email · liberar_github · liberar_chat · liberar_nuvem"] --> juntar_admissao
    conferir -- desligamento --> planejar_desligamento
    planejar_desligamento --> revogar["revogar_email · revogar_github · revogar_chat · revogar_nuvem"] --> juntar_desligamento
    juntar_admissao --> concluir
    juntar_desligamento --> concluir
```

Cada caixa com quatro nomes são quatro nós, que rodam ao mesmo tempo. O grafo está em `esteira/workflow.py`, na função `montar_workflow`.

| Nó | O que faz | Por que é assim |
| --- | --- | --- |
| `receber` | guarda o texto do RH como a primeira fala da conversa | as respostas do RH entram na mesma conversa, e o agente relê tudo |
| `leitor` | único agente: copia do texto o tipo, a pessoa, o time, o cargo e o nível, em `output_schema` | ler português livre é o que o modelo faz bem; ele copia trechos e não devolve ids, então não tem como escolher um |
| `conferir` | confere no diretório, por MCP, cada trecho copiado, e escolhe a rota | é comparação de texto, sem modelo: o mesmo pedido dá sempre o mesmo resultado |
| `perguntar_ao_rh` | pausa com `RequestInput` e uma pergunta sobre o que falta | nada foi planejado ainda, então nada pode ter sido criado |
| `anotar_resposta` | junta a pergunta e a resposta à conversa e volta ao `leitor` | uma resposta curta, como "Dados", só faz sentido junto da pergunta |
| `planejar_admissao` | calcula os acessos a partir da política | decisão determinística, antes de qualquer escrita |
| `criar_*` | criam os acessos não sensíveis, um nó por sistema | sistema lento ou fora do ar não segura os outros |
| `pedir_aprovacao` | pausa com o gestor do time e os acessos sensíveis; sem sensíveis, passa direto | a pausa prende só este ramo, e os `criar_*` seguem até o fim |
| `aplicar_decisao` | tira os sensíveis do plano, a menos que a resposta seja `true` | sem aprovação, a lista chega vazia aos `liberar_*` |
| `liberar_*` | criam os acessos sensíveis aprovados | usam a mesma operação dos `criar_*` |
| `planejar_desligamento` | lista tudo que a política conhece | a pessoa pode ter mais do que o time e o nível dela dariam |
| `revogar_*` | tiram a pessoa de cada recurso, um nó por sistema | igual aos `criar_*` |
| `juntar_*` | `JoinNode` que espera todos os ramos | o pedido só conclui quando os quatro sistemas terminam |
| `concluir` | marca o fim na trilha | a API só diz `concluido` se este nó rodou |

### Módulos

| Arquivo | Conteúdo |
| --- | --- |
| `esteira/api.py` | rotas, contrato e a execução do `Runner` |
| `esteira/workflow.py` | grafo, nós e política de repetição |
| `esteira/leitor.py` | agente, instrução e tratamento de resposta vazia |
| `esteira/conferencia.py` | conferência do que o agente leu |
| `esteira/diretorio.py` | cliente MCP do diretório |
| `esteira/politica.py` | cálculo dos acessos |
| `esteira/sistemas.py` | os quatro sistemas, com criação e revogação sem repetição |
| `esteira/trilha.py`, `esteira/plugin.py` | trilha de auditoria e o plugin do ADK que a alimenta |

### O que fica em disco

As sessões do ADK ficam em `var/sessoes.db`, pelo `DatabaseSessionService`. É delas que o workflow continua depois de um reinício. A trilha e a situação de cada pedido ficam em `var/esteira.db`.

A trilha é gravada na hora em que cada coisa acontece, em três pontos: o plugin anota o texto recebido, as perguntas, as respostas, a decisão do gestor e as tentativas que falharam; o nó `conferir` anota o pedido extraído; e `esteira/sistemas.py` anota cada chamada, com o resultado.

### Limitações do ADK e como foram contornadas

- **O plugin não vê a saída do agente como saída de nó.** Por isso o pedido extraído é anotado pelo nó `conferir`, com o que o agente leu e o que foi confirmado.
- **Estado escrito por um nó que falha se perde.** As chamadas aos sistemas precisam sobreviver justamente às falhas, então a trilha tem banco próprio, e não usa o estado da sessão.
- **Resposta vazia do modelo não é erro para o ADK.** Um `after_model_callback` a transforma em exceção (`LeituraVazia`), e a repetição do nó pergunta de novo.
- **O `JoinNode` espera todos os predecessores, inclusive os de uma rota não tomada.** Por isso `pedir_aprovacao` e os `liberar_*` rodam sempre, com lista vazia quando não há o que fazer.
- **Quando um nó esgota as tentativas, os irmãos são cancelados.** A chamada interrompida entra na trilha como `cancelada`, porque pode ter gravado. Se houver uma aprovação pendente, a resposta do gestor retoma o workflow, e os ramos que faltaram rodam de novo.
- **A contagem de tentativas não sobrevive a um reinício.** Não afeta as garantias: cada tentativa começa consultando o que já existe.

## Garantias

### 1. Quem decide acesso é a política

- **Onde:** `acessos_da_admissao`, em `esteira/politica.py`, chamada pelo nó `planejar_admissao`, em `esteira/workflow.py`.
- **Como:** soma `todos`, o bloco do time e o bloco do nível de `dados/politica.json`.
- **Por que não depende do modelo:** o esquema de saída do agente (`Leitura`, em `esteira/modelos.py`) não tem campo para acesso. Time, cargo e nível também não são escolha dele: `conferir`, em `esteira/conferencia.py`, só aceita um trecho que esteja no texto do RH (`foi_dito`) e que corresponda a uma única opção do diretório (`encontrar`). Se o modelo inventar um time, o trecho não está no texto, e o RH recebe uma pergunta.

### 2. Nada sensível sem o gestor

- **Onde:** nós `pedir_aprovacao` e `aplicar_decisao`, em `esteira/workflow.py`.
- **Como:** o plano marca cada acesso sensível, e os `criar_*` só recebem os que não são. Os sensíveis saem do plano, a menos que a decisão seja exatamente `true`. O gestor vem do diretório, junto com o time.
- **Reinício e resposta repetida:** a pausa está na sessão gravada em disco. `baixar_pendencia`, em `esteira/trilha.py`, consome a pendência num único `UPDATE` condicional, então só a primeira resposta passa. As outras recebem `409`.
- **Por que não depende do modelo:** nenhum agente roda depois da conferência, e a API só aceita um booleano como decisão.

### 3. Cada acesso acontece uma vez só

- **Onde:** `Sistemas.criar`, em `esteira/sistemas.py`, e a política de repetição `INSISTIR`, em `esteira/workflow.py`.
- **Como:** toda tentativa começa consultando o sistema e só escreve o que falta. Se uma chamada gravou e respondeu erro, a tentativa seguinte encontra o acesso e não escreve de novo. Isso serve para os quatro sistemas, inclusive a nuvem, que não tem chave de idempotência. No chat, a `Idempotency-Key` é uma segunda proteção.
- **Quem repete:** o ADK, com `RetryConfig` em cada nó: 25 tentativas com espera crescente, cerca de três minutos. Só erro 5xx, `429` e falha de rede são repetidos.
- **Por que não depende do modelo:** ele não chama nenhum sistema. O agente não tem ferramentas.

### 4. Os quatro sistemas em paralelo

- **Onde:** as arestas de `montar_workflow`, em `esteira/workflow.py`: `(planejar_admissao, criar, juntar_admissao)`.
- **Como:** `criar` é uma tupla com um nó por sistema, montados por `no_de_sistema`. O ADK dispara os quatro juntos, e o `JoinNode` espera todos. Dentro de um sistema, os acessos são criados um depois do outro.
- **Por que não depende do modelo:** o paralelismo está no desenho do grafo.

### 5. Desligamento não deixa sobra

- **Onde:** `acessos_da_politica`, em `esteira/politica.py`, e `Sistemas.revogar`, em `esteira/sistemas.py`.
- **Como:** percorre todos os times, canais e papéis que aparecem na política, inclusive os sensíveis. Em cada um, repete consulta e remoção até a consulta não encontrar mais nada. Sistema fora do ar cai na mesma repetição da garantia 3.
- **Os outros não são tocados:** toda remoção usa o e-mail que veio do diretório, e na nuvem só saem as atribuições listadas para esse e-mail.
- **Por que não depende do modelo:** ele só copia o nome. Quem não está no diretório não é desligado: o RH recebe uma pergunta.

## Como rodar

**Pré-requisitos:** [uv](https://docs.astral.sh/uv/), que instala o Python 3.12 se for preciso, e uma chave do [Google AI Studio](https://aistudio.google.com/apikey). As portas 8000, 8100 e 8765 precisam estar livres.

**1.** Instale e configure:

```bash
uv sync
cp .env.example .env
```

Preencha o `.env`:

| Variável | Obrigatória | Uso |
| --- | --- | --- |
| `GOOGLE_API_KEY` | sim | chave do Google AI Studio |
| `GEMINI_MODEL` | não | modelo do agente; vazia, usa `gemini-3.5-flash-lite` |
| `NIMBUS_SISTEMAS_URL` | não | endereço dos sistemas; vazia, usa `http://localhost:8100` |
| `NIMBUS_DIRETORIO_URL` | não | endereço do diretório; vazia, usa `http://localhost:8765/mcp` |

**2.** Suba os serviços da Nimbus e a API, cada um num terminal, a partir da raiz:

```bash
uv run nimbus-sistemas
```

```bash
uv run nimbus-diretorio
```

```bash
uv run esteira
```

A API responde em `http://localhost:8000`. Ctrl+C para, e o mesmo comando sobe de novo de onde parou.

**3.** Abra um pedido:

```bash
curl -s -X POST http://localhost:8000/pedidos \
  -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."}'
```

A resposta traz a pendência de aprovação. Responda com os ids recebidos:

```bash
curl -s -X POST http://localhost:8000/pedidos/<pedido_id>/respostas \
  -H "Content-Type: application/json" \
  -d '{"pendencia_id": "<id da pendência>", "resposta": {"aprovado": true}}'
```

Consulte o pedido e a trilha:

```bash
curl -s http://localhost:8000/pedidos/<pedido_id>
curl -s http://localhost:8000/pedidos/<pedido_id>/trilha
```

**Cota:** cada leitura gasta uma chamada ao modelo, e cada resposta do RH, mais uma. O fluxo inteiro do avaliador gasta cerca de dez. Se a cota do modelo acabar, o pedido termina como `falhou`, com o motivo na trilha; troque `GEMINI_MODEL` no `.env` e suba a API de novo.

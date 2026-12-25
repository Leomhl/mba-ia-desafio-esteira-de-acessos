# Esteira de acessos da Nimbus

API em Python que transforma um pedido do RH em texto livre nos acessos que a política prevê, criados uma única vez em quatro sistemas, com aprovação do gestor para o que é sensível. Feita com Google ADK 2.17.1 e Gemini.

O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

- [Arquitetura](#arquitetura)
- [Garantias](#garantias)
- [Como rodar](#como-rodar)

## Arquitetura

```mermaid
flowchart TD
    START --> interpretar
    interpretar -->|leitura do agente| conferir
    conferir -->|perguntar| perguntar_ao_rh
    perguntar_ao_rh -->|resposta do RH| interpretar
    conferir -->|admissao| planejar
    planejar --> criar_email & criar_github & criar_chat & criar_nuvem & aprovacao_do_gestor
    criar_email & criar_github & criar_chat & criar_nuvem & aprovacao_do_gestor --> juntar_admissao
    juntar_admissao --> avaliar
    avaliar -->|aprovado| criar_sensiveis_x4["criar_sensiveis_* (4 nós)"]
    criar_sensiveis_x4 --> juntar_sensiveis --> concluir
    avaliar -->|encerrar| concluir
    conferir -->|desligamento| revogar_x4["revogar_* (4 nós)"]
    revogar_x4 --> juntar_desligamento --> concluir
```

O grafo está em `criar_fluxo`, no arquivo [esteira/fluxo.py](esteira/fluxo.py).

### O agente

| Agente | O que faz | Por que assim |
|---|---|---|
| `leitor_de_pedidos` ([esteira/agente.py](esteira/agente.py)) | Copia da mensagem o tipo, a pessoa, o time, o cargo e o nível, no schema `Leitura`. | É o único ponto do fluxo que precisa entender português. Não tem ferramentas e o schema não tem campo para acesso. Ele copia o trecho como está escrito, e quem liga o trecho ao diretório é o código. |

A conferência no diretório é feita por código, e não por ferramenta do agente. Assim ela acontece em todo pedido, mesmo que o modelo não queira consultar, e cada mensagem do RH custa uma chamada ao Gemini.

### Os nós

| Nó | O que faz | Por que existe |
|---|---|---|
| `interpretar` | Chama o agente com a mensagem, a pergunta em aberto e o que já se sabe. | Pede de novo, até três vezes, quando a resposta vem vazia ou fora do schema. |
| `conferir` | Descarta campo que não está no texto, casa time, cargo e nível com o diretório via MCP, confere a pessoa e o endereço de e-mail e escolhe a rota. | É a fronteira entre o que o modelo disse e o que o fluxo aceita. |
| `perguntar_ao_rh` | Pausa com `RequestInput`. A resposta volta para `interpretar`. | O laço se repete até o pedido ficar completo. Nada é criado antes disso. |
| `planejar` | Calcula os acessos a partir de `dados/politica.json` e separa os sensíveis. | A decisão fica em um nó só, sem modelo. |
| `criar_*` | Um nó por sistema, em paralelo, com os acessos não sensíveis. | Cada sistema falha e se repete sem atrasar os outros. |
| `aprovacao_do_gestor` | Pausa com `RequestInput` se há acesso sensível. Sem sensível, segue direto. | É irmão dos `criar_*`: a pausa prende só este ramo, e os demais acessos são criados durante a espera. |
| `juntar_*` | `JoinNode`: espera todos os ramos. | O pedido só conclui quando os quatro sistemas terminam. |
| `avaliar` | Segue para os sensíveis só se a resposta do gestor for `true`. | Mantém a condição da garantia 2 em um lugar. |
| `criar_sensiveis_*` | Um nó por sistema, em paralelo, com os acessos sensíveis. | Não há outro caminho no grafo que chegue ao bloco sensível do plano. |
| `revogar_*` | Um nó por sistema, em paralelo, tirando tudo o que a pessoa tem. | Usa a mesma regra de consultar antes de escrever. |
| `concluir` | Encerra como `concluido`, ou `falhou` se algum sistema não voltou a tempo. | Encerra os dois tipos de pedido no mesmo lugar. |

### Em volta do grafo

| Arquivo | Papel |
|---|---|
| [esteira/api.py](esteira/api.py) | As quatro rotas do contrato e o comando `esteira-api`. |
| [esteira/servico.py](esteira/servico.py) | `App` e `Runner` do ADK. Abre, responde e retoma pedidos. Cada pedido é uma sessão do ADK com o mesmo id. |
| [esteira/sistemas.py](esteira/sistemas.py) | Cliente HTTP dos quatro sistemas e as funções `garantir_presentes` e `garantir_ausentes`. |
| [esteira/diretorio.py](esteira/diretorio.py) | Cliente MCP do diretório. |
| [esteira/politica.py](esteira/politica.py) | Aplicação da política. |
| [esteira/textos.py](esteira/textos.py) | Regras de texto: trecho citado, gênero e número, montagem do e-mail. |
| [esteira/armazem.py](esteira/armazem.py) | SQLite com pedidos, pendências, acessos e trilha. |
| [esteira/auditoria.py](esteira/auditoria.py) | Plugin do ADK que registra na trilha a leitura do modelo e os erros dos nós. |

O estado fica em `var/esteira/`: `sessoes.db` guarda os eventos do ADK e `pedidos.db` guarda o que a API responde.

### A trilha de auditoria

`GET /pedidos/{pedido_id}/trilha` devolve, em ordem, itens com `horario`, `etapa` e `detalhe`. As etapas são `pedido_recebido`, `leitura_do_modelo`, `pedido_estruturado`, `pergunta_ao_rh`, `resposta_do_rh`, `acessos_calculados`, `chamada_sistema`, `erro_no_fluxo`, `aprovacao_solicitada`, `decisao_do_gestor`, `retomado_apos_reinicio`, `pedido_concluido` e `pedido_falhou`.

Cada `chamada_sistema` traz sistema, método e caminho, corpo, início, fim, status e resposta, inclusive das consultas e das tentativas que falharam.

### Casos que o enunciado deixa em aberto

| Caso | O que acontece |
|---|---|
| Admissão de quem já está no diretório, ou de homônimo cujo e-mail seria o de um colaborador | O fluxo pergunta com que nome cadastrar. Não cria nada, porque daria os acessos novos à conta da outra pessoa. |
| Homônimo de alguém que a própria esteira admitiu, ou a mesma pessoa em outro time, cargo ou nível | Mesma pergunta. O endereço fica reservado para o perfil que chegou primeiro (`reservar_endereco`). |
| O mesmo pedido de admissão aberto de novo | Conclui sem criar nada, com `criados` vazio. |
| Desligamento de quem não está no diretório | O fluxo pergunta quem é. Isso inclui quem a esteira acabou de admitir, porque o diretório é somente leitura. |
| Sistema fora do ar além do limite de tentativas | O pedido termina em `falhou`, os outros sistemas ficam completos e a trilha diz o que faltou. Abrir o mesmo pedido de novo completa só o que falta. |
| Queda da API no meio da criação | Fora do escopo do enunciado, mas tratado: na subida, a API continua os pedidos interrompidos. |
| `GET` durante o processamento | A chamada espera o pedido concluir ou parar, para responder só as três situações do contrato. |

### Limitações do ADK encontradas

- **Um nó que esgota o `RetryConfig` derruba o fluxo e cancela os ramos irmãos.** Isso interromperia os outros sistemas no meio. Na última tentativa, o nó devolve a falha como saída em vez de lançar o erro, e `concluir` decide a situação (função `ramo`, em `esteira/fluxo.py`).
- **O contador de tentativas não sobrevive ao reinício e um nó interrompido roda de novo desde o começo.** Por isso nenhum nó confia em memória: todos consultam o sistema antes de escrever.
- **O `response_schema` do `RequestInput` não ajusta a resposta humana ao formato pedido**, segundo a documentação, e o Runner grava a resposta antes de o nó recebê-la. `_validar_resposta`, em `esteira/servico.py`, confere o formato antes: aprovação que não seja `true` ou `false` recebe 422 e a pendência continua aberta.
- **A resposta a uma pausa precisa ser montada à mão fora do `adk web`.** Ela é um `FunctionResponse` com o id da pausa e o nome `adk_request_input` (`_proxima_entrada`, em `esteira/servico.py`).

## Garantias

### 1. Quem decide acesso é a política

**Onde:** `calcular_plano`, em [esteira/politica.py](esteira/politica.py), chamada pelo nó `planejar`.

```python
previstos = _somar(
    [
        politica.get("todos", {}),
        politica.get("por_time", {}).get(time, {}),
        politica.get("por_nivel", {}).get(nivel, {}),
    ]
)
```

**Por que não depende do modelo:** o modelo só devolve os campos de `Leitura`, que não incluem acesso. Time e nível precisam estar escritos no texto (`esta_no_texto`) e existir no diretório (`casar_time`, `casar_nivel`). Se o modelo inventar um time, ele é descartado e vira pergunta. Um "dê também deploy-producao" no texto não tem para onde ir.

### 2. Nada sensível sem o gestor

**Onde:** nós `aprovacao_do_gestor` e `avaliar`, em [esteira/fluxo.py](esteira/fluxo.py), e `consumir_pendencia`, em [esteira/armazem.py](esteira/armazem.py).

```python
aprovado = node_input["aprovacao_do_gestor"].get("aprovado") is True
ctx.route = "aprovado" if aprovado else "encerrar"
```

O bloco `sensiveis` do plano só é lido pelos nós `criar_sensiveis_*`, e a única aresta até eles é a rota `aprovado`. O gestor vem do diretório, pela consulta do time. A pausa fica gravada na sessão do ADK, em SQLite, e por isso sobrevive ao reinício.

A pendência é consumida por um `UPDATE ... WHERE resposta IS NULL`. Entre respostas simultâneas, uma vale e as outras recebem 409.

**Por que não depende do modelo:** o que é sensível sai da política, e a aprovação é um booleano que chega pela API. O agente não participa de nada depois de `conferir`.

### 3. Cada acesso acontece uma vez só

**Onde:** `garantir_presentes`, em [esteira/sistemas.py](esteira/sistemas.py).

```python
try:
    await self._criar(pedido_id, sistema, email, recurso)
except SistemaIndisponivel as erro:
    if recurso not in await self.consultar(pedido_id, sistema, email, [recurso]):
```

A regra é consultar antes de escrever e, depois de um erro, consultar de novo antes de repetir. Uma chamada que gravou e respondeu 504 aparece na consulta e não é repetida. É isso que protege a nuvem, que não tem chave de idempotência. No chat, o cabeçalho `Idempotency-Key`, formado pelo e-mail e pelo canal, é uma segunda proteção.

Uma trava por sistema e pessoa (`_travas`) impede que dois pedidos consultem ao mesmo tempo e criem o mesmo acesso. A repetição usa o `RetryConfig` do ADK, com espera crescente, em cada nó de sistema.

**Limite conhecido:** na nuvem, se a conexão cair e o servidor só gravar depois da consulta seguinte, a repetição duplicaria. Sem chave de idempotência não há como fechar essa janela do lado do cliente. Nos sistemas simulados ela não existe, porque o efeito é aplicado antes da espera.

**Por que não depende do modelo:** as chamadas são feitas por nós de código, com a lista que veio da política.

### 4. Os quatro sistemas em paralelo

**Onde:** as arestas do grafo, no fim de `criar_fluxo`, em [esteira/fluxo.py](esteira/fluxo.py).

```python
(planejar, (*criar, aprovacao_do_gestor), juntar_admissao, avaliar),
```

`criar` tem um nó por sistema. O ADK inicia todos os ramos juntos e o `JoinNode` espera o último. Dentro de um mesmo sistema as escritas são em sequência.

**Por que não depende do modelo:** o paralelismo é a forma do grafo, não uma escolha de ferramentas do agente.

### 5. Desligamento não deixa sobra

**Onde:** `garantir_ausentes`, em [esteira/sistemas.py](esteira/sistemas.py), e `recursos_da_politica`, em [esteira/politica.py](esteira/politica.py).

```python
if atuais and (sobra := await self.consultar(pedido_id, sistema, email, recursos)):
    raise SistemaIndisponivel(f"{sistema} ainda mostra {', '.join(sobra)}")
```

O fluxo não supõe o que a pessoa tem: consulta todos os times e canais que aparecem em qualquer bloco da política e todos os papéis dela na nuvem, remove o que achar e consulta de novo no fim. Se sobrou algo, o nó é repetido. Toda remoção leva o e-mail da pessoa ou o id de uma atribuição dela, então ninguém mais é tocado.

**Por que não depende do modelo:** a pessoa precisa existir no diretório, e o e-mail usado é o do diretório, não o que o modelo escreveu.

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Uma chave do [Google AI Studio](https://aistudio.google.com/apikey).
- As portas 8000, 8100 e 8765 livres.

### Variáveis do `.env`

```bash
cp .env.example .env
```

| Variável | Obrigatória | Para que serve |
|---|---|---|
| `GOOGLE_API_KEY` | sim | Chave do Gemini. |
| `ESTEIRA_MODELO` | não | Modelo do agente, da família Gemini 3 ou mais novo. Sem valor, usa `gemini-3.5-flash-lite`. |

O modelo padrão foi escolhido por medição, com quatro pedidos de redações variadas. O `gemini-3.5-flash-lite` e o `gemini-3.6-flash` extraíram os mesmos campos; o primeiro levou até 1,6 s por chamada. O segundo, somando as chamadas do roteiro do avaliador, variou de 5 s a 55 s. O modelo menor basta porque só copia trechos, e o código confere cada um. Como a cota gratuita é por modelo, o `gemini-3.6-flash` serve de reserva.

### Subir

Cada comando em um terminal, a partir da raiz do projeto:

```bash
uv sync
uv run nimbus-sistemas     # http://localhost:8100
uv run nimbus-diretorio    # http://localhost:8765/mcp
uv run esteira-api         # http://localhost:8000
```

### Usar

```bash
curl -s localhost:8000/pedidos -H 'Content-Type: application/json' \
  -d '{"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma."}'

curl -s localhost:8000/pedidos/PEDIDO_ID/respostas -H 'Content-Type: application/json' \
  -d '{"pendencia_id": "PENDENCIA_ID", "resposta": {"aprovado": true}}'

curl -s localhost:8000/pedidos/PEDIDO_ID
curl -s localhost:8000/pedidos/PEDIDO_ID/trilha
```

### Conferir

O roteiro abaixo executa os passos 1 a 11 do avaliador com o Gemini real. Ele sobe e derruba os três servidores, então as portas precisam estar livres. São nove chamadas ao modelo.

```bash
uv run python roteiro/avaliador.py
```

Os testes usam os serviços simulados reais e trocam só o Gemini por um dublê, que fica em `testes_esteira/` e não é alcançável pela API. Também precisam das três portas livres.

```bash
uv run pytest testes_esteira
```

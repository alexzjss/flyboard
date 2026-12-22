# Flyboard — Arquitetura

Estado: decidido para o protótipo de 30/12/2026. O esqueleto em `flyboard/` implementa os contratos
abaixo e roda de ponta a ponta no backend de navegador (testes em `tests/test_runtime_*.py`).
O que ainda é stub está marcado como **[stub]** e tem ticket em [PLAN.md](PLAN.md).

## 1. Tese

> O modelo fica no caminho de cada **novidade**, nunca no caminho de cada **clique**.

Agentes de desktop atuais rodam um modelo grande a cada passo (captura → modelo → ação), o que
custa segundos por clique. O Flyboard inverte isso com cinco decisões:

1. **O modelo escreve programas, não ações.** Toda camada (regras, Holo, skill) produz um programa
   na linguagem **Fly**. Um único interpretador executa. Uma tarefa de 6 passos custa uma chamada
   de modelo, não seis.
2. **Texto do usuário nunca passa pela geração do modelo.** Programas têm lacunas (`{v1}`) que só
   recebem texto copiado do pedido. Acentos, emoji e e-mails chegam ao campo byte a byte.
3. **Toda ação é provada.** Cada passo tem pós-condição verificada no grafo de UI. Sem prova, sem
   "sucesso".
4. **Um pedido verificado vira skill na primeira execução.** A segunda vez não usa modelo algum.
5. **Autoridade vem do usuário, nunca do modelo nem da tela.** O portão de risco roda no
   interpretador, sobre o nó real, depois que o modelo já terminou.

## 2. Onde a visão original foi alterada

| Visão original | Decisão | Motivo |
|---|---|---|
| Modelo emite uma ação por passo | Modelo emite um programa Fly com lacunas | 1 inferência por pedido; texto exato por cópia; saída compilável em skill sem tradução |
| Classificar "ditado ou comando?" | Tecla de push-to-talk decide o modo (ditado / comando / composição) | 0 ms, sem erro de classificação; ditado nunca vira comando por engano |
| L1 = ranker treinado do zero, desde já | L1 começa como gramática PT/EN + casamento lexical; ranker aprendido entra atrás da mesma interface quando o diário tiver dados | Roteia em ~0,1 ms hoje; o ranker precisa de dados reais que só o uso gera |
| L3 = modelo 4B local | L3 opcional e desligado por padrão | Não cabe em 4 GB junto com Holo + STT; a escada vai de L2 para L4 (perguntar) |
| Esperar a UI "assentar" após cada ação | Verificar a pós-condição imediatamente; só esperar se ela ainda não vale | Passo semântico cai de ~40 ms para ~6 ms no backend de teste |
| OCR em regiões alteradas | Contrato definido (`VisualProbe`), implementação depois de 30/12 | O fallback visual do Holo cobre a demo; OCR é otimização |
| GRPO sobre ações isoladas | Re-treinar o SFT para emitir Fly, com decodificação restrita por gramática | O alvo de treino passa a ser o que o runtime executa |

## 3. Visão geral

```
 microfone ─ STT ─┐                         ┌──────────── Skill store (.fly) ◄── compilador
 teclado ─────────┤                         │                                        ▲
                  ▼                         ▼                                        │ execução verificada
            Utterance(mode) ─► Kernel ─► Router: L0 skill → L1 regras → L2 Holo → L2v visual → L4 perguntar
                                 │              │ Proposal(programa Fly, lacunas, confiança)
              ditado: direto ────┤              ▼
                                 └──────► Interpreter: resolver → autorizar → agir → verificar
                                                │            ▲                        │
                                                ▼            │ UIGraph / Delta        ▼
                                          Platform (browser | windows | macos)     Journal (JSONL local)
```

Três caminhos, escolhidos pela tecla que o usuário segura:

| Modo | Caminho | Modelo no caminho |
|---|---|---|
| Ditado | STT → `format_dictation` → `type "{text}"` no campo em foco | nenhum |
| Comando | Router → Interpreter → compilar / reparar | só se L0 e L1 se abstiverem |
| Composição | `Writer` gera rascunho → usuário aprova → caminho do ditado | Writer (L2) |

## 4. Módulos e contratos

Todos os contratos são `Protocol` ou dataclasses tipadas. Código e identificadores em inglês.

| Módulo | Arquivo | Contrato | Estado |
|---|---|---|---|
| Grafo de UI | `flyboard/core/graph.py` | `Node`, `UIGraph`, `Delta`, `diff`, `norm` | pronto |
| Segurança | `flyboard/core/safety.py` | `Risk`, `classify`, `Envelope`, `CancelToken` | pronto |
| Usuário | `flyboard/core/io.py` | `UserIO.confirm/notify` | console e roteirizado; overlay **[stub]** (B5) |
| Plataforma | `flyboard/platform/base.py` | `Platform` | browser pronto; windows **[stub]** (B1) |
| Percepção | `flyboard/perception/` | `Observer.observe() -> Observation`, `serialize`, `VisualProbe` | polling pronto; eventos e OCR **[stub]** |
| Linguagem | `flyboard/dsl/` | `loads`, `dumps`, `check`, `static_risk` | pronto |
| Verificador | `flyboard/verifier.py` | `resolve`, `holds -> PASS/FAIL/UNKNOWN`, `intrinsic` | pronto |
| Executor | `flyboard/executor.py` | `Interpreter.run -> RunResult`, `Grounder` | pronto; grounder real **[stub]** (B3) |
| Router | `flyboard/router/` | `Layer.propose -> Proposal`, `Router.route -> Decision` | L0/L1/L2v prontos; `PolicyModel` real **[stub]** (B3) |
| Skills | `flyboard/skills/` | `compile_skill`, `patch`, `SkillStore`, `SkillLayer` | pronto (baseline) |
| Fala | `flyboard/speech/` | `SpeechSource.utterances() -> Utterance` | contrato; motor **[stub]** (B2) |
| Kernel | `flyboard/kernel.py` | `Kernel.handle/dictate/command/compose -> Outcome` | pronto |
| Diário | `flyboard/journal.py` | `Journal.write` | pronto |

### 4.1 Grafo de UI

`Node(id, role, name, bbox, parent, value, states, actions, automation_id)`, imutável.

- `id` é estável enquanto o elemento existir (RuntimeId no UIA; contador por elemento no browser),
  o que torna `diff(before, after)` barato e significativo.
- `actions` diz o que o elemento aceita semanticamente (`invoke`, `set_value`, `toggle`, `focus`).
- `norm()` normaliza para comparação (NFC, caixa, espaços) **preservando acentos**: "avó" ≠ "avo".
- IDs são locais ao snapshot. Nunca são gravados em skills (o verificador estático rejeita).

### 4.2 Plataforma

```python
class Platform(Protocol):
    def snapshot(self) -> UIGraph: ...
    def wait_settled(self, quiet_ms: int, timeout_ms: int) -> bool: ...
    def screenshot(self, region: Rect | None = None) -> bytes: ...
    def open(self, target: str) -> None: ...
    def invoke(self, node: Node) -> None: ...           # semântico
    def set_value(self, node: Node, text: str) -> None: # semântico
    def focus(self, node: Node) -> None: ...            # semântico
    def insert_text(self, text: str) -> None: ...       # Unicode em bloco, nunca tecla a tecla
    def press(self, keys: str) -> None: ...
    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None: ...
    def scroll(self, x: int, y: int, dy: int) -> None: ...
    def close(self) -> None: ...

class KillSwitch(Protocol):                             # capacidade opcional da plataforma
    def arm(self, active: bool) -> None: ...
```

`create(name, cancel=token, **options)` entrega ao backend o `CancelToken` de quem monta o kernel.
A tecla de parar cancela sempre. Movimento físico do mouse só cancela enquanto a plataforma está
**armada**: o executor arma ao começar um programa, desarma enquanto o usuário responde a uma
confirmação e desarma ao terminar. Mexer no mouse parado, falando ou confirmando não é parada.

- **`browser`** (pronto): Chromium via Playwright como desktop falso. Ações semânticas usam APIs do
  DOM (análogas aos patterns do UIA); `insert_text`/`click` usam eventos reais de entrada. É o
  backend de referência para testes em Linux e CI.
- **`windows`** **[stub]**: desenho em `flyboard/platform/windows.py` — thread MTA dona dos objetos
  COM, `CacheRequest` + eventos `StructureChanged`/`PropertyChanged`/`FocusChanged` para manter o
  grafo sem varrer a árvore, `InvokePattern`/`ValuePattern`/`TogglePattern`, `SendInput` com
  `KEYEVENTF_UNICODE` em lote, DPI awareness, hooks físicos para o kill switch. Nunca foi executado.
- **`macos`**: mesma interface sobre AXUIElement. Fora do escopo de 30/12.

O conjunto de testes de contrato roda contra os backends de referência. Os contratos de sistema
nativos são opt-in: `python -m pytest -q tests/contract --platform=windows`.

O L1 no Windows emite ações de sistema tipadas: `volume`, `media`, `open_app`, `focus_app`,
`search`, `settings`, `wifi`, `wifi_connect` e `airplane`. O executor valida os argumentos,
aplica a confirmação para ações que podem interromper a rede e delega ao adaptador nativo.
O L2 não emite esses verbos. A verificação usa o estado do endpoint de áudio, a sessão de mídia,
o processo em primeiro plano, UIA ou o estado de rede. Um efeito sem evidência fica `unverified`;
mudanças na árvore não são usadas como prova genérica. As bibliotecas nativas são carregadas sob demanda.

### 4.3 Executor

`Interpreter.run(program, env, start=0, envelope, granted) -> RunResult`. Por passo:

1. **Resolver** o seletor no grafo atual. Zero ou mais de um candidato é falha (`not_found`,
   `ambiguous`); nunca se escolhe "o primeiro".
2. **Autorizar**: `classify()` sobre o nó real; acima de `envelope.max_risk` pede confirmação;
   acima de `envelope.ceiling` recusa.
3. **Agir**, na ordem semântico → entrada → pixel. `trace.method` registra qual foi usado.
4. **Verificar** a pós-condição (declarada ou intrínseca) até `within_ms`.

Falha para no primeiro passo. O executor não tenta de novo nem improvisa: quem decide o que fazer
com a falha é o kernel (reparo, outra camada ou parar).

`RunResult.observations` contém os grafos antes/depois dos passos verificados, indexados pelo
número do passo. O compilador de skills usa esses pares para inferir pós-condições; os grafos
ficam em memória e não vão para o diário.

## 5. Linguagem Fly

### 5.1 Gramática

```ebnf
file      = { skill } ;
skill     = "skill" IDENT "(" [ IDENT { "," IDENT } ] ")" ":" NL
            { "say" STRING NL }            (* gatilhos; lacunas = parâmetros *)
            [ "in" selector NL ]           (* escopo: só casa se existir na tela *)
            step { step } ;
step      = action [ "=>" cond { "and" cond } ] [ "within" INT "ms" ] [ "--" intent ] NL ;
action    = "invoke" selector
          | "focus"  selector
          | "set"    selector "=" STRING
          | "toggle" selector ( "on" | "off" )
          | "scroll" selector ( "up" | "down" )
          | "type"   STRING
          | "key"    STRING
          | "open"   STRING
          | "wait"                         (* exige "=>" *)
          | "confirm" STRING ;
selector  = "@" ID                         (* local ao snapshot; proibido em skills *)
          | "focused"
          | "visual" STRING                (* localizado por visão em tempo de execução *)
          | ( ROLE | "any" ) [ STRING ] [ "id" STRING ] [ "in" selector ] ;
cond      = "changed"
          | ( "exists" | "gone" | "focused" ) selector
          | "value" selector ( "==" | "contains" ) STRING
          | "state" selector [ "not" ] STATE ;
```

`STRING` é um molde: `{nome}` é uma lacuna, `{{` e `}}` são chaves literais. A fonte da verdade da
sintaxe é `flyboard/dsl/parser.py`; `dumps(loads(x))` é estável (testado).

Exemplo, exatamente como o compilador grava hoje:

```
skill preencha_nome_com_e_mail_com_e_clique_em(p1, p2):
  say "preencha Nome com {p1}, E-mail com {p2} e clique em Próximo"
  set textbox "Nome" = "{p1}"  -- preencha Nome com {p1}
  set textbox "E-mail" = "{p2}"  -- preencha E-mail com {p2}
  invoke button "Próximo"  -- clique em Próximo
```

### 5.2 Semântica

- Sem laços, sem desvios, sem variáveis além dos parâmetros. Um programa é uma sequência finita;
  termina sempre e pode ser lido por uma pessoa em segundos.
- Lacunas são substituídas só no momento da execução, e só por texto do pedido do usuário. O valor
  de uma lacuna nunca é reinterpretado como Fly.
- `set` substitui o valor do campo; `type` insere no foco atual. Ambos em bloco.
- `confirm` pede aprovação e autoriza **apenas o passo seguinte**. O texto mostrado sempre inclui a ação real
  que será liberada (ex.: `→ Confirmar: acionar “Enviar”?`), para que uma skill não peça aprovação
  com um texto e execute outra coisa.
- `-- intent` guarda o pedido em linguagem natural que originou o passo. É o que permite reparo.

### 5.3 Pós-condições

Se o passo não declara `=>`, vale a intrínseca:

| Ação | Pós-condição intrínseca |
|---|---|
| `set S = T` | `value S == T` |
| `type T` | valor do campo em foco contém `T` |
| `focus S` | `focused S` |
| `toggle S on/off` | `state S [not] checked` |
| `invoke`, `key`, `scroll`, `open` | `changed` (algo no grafo mudou) |

O verificador responde `PASS`, `FAIL` ou `UNKNOWN`. `UNKNOWN` (campo de senha, alvo visual sem nó)
não bloqueia, mas o passo fica com `verified=False` no diário e não conta como prova para
calibração.

### 5.4 Verificação estática

Uma skill só entra na biblioteca se `check()` não retornar erro:

| Código | Regra |
|---|---|
| E001 | lacuna sem parâmetro correspondente |
| E002 | seletor `@id` em skill |
| E003 | passo de classe COMMIT sem `confirm` imediatamente antes |
| E004–E006 | gatilho e parâmetros inconsistentes |
| E007 | skill vazia |
| E008 | escopo (`in`) com lacuna |

E003 é conservador: alvo com lacuna ou só conhecido em execução conta como COMMIT.

### 5.5 Compilação

`compile_skill(utterance, program, env, graph, confirmed)` roda depois de uma execução verificada:

1. Valores de lacuna que aparecem literalmente no pedido viram parâmetros; o pedido vira gatilho.
2. Lacunas que nomeiam **alvos** ficam literais ("clique em gravar" não vira "clique em {x}").
3. Seletores `@id` são trocados por seletores semânticos únicos no grafo (`selector_for`).
4. Cada confirmação dada em execução vira um passo `confirm` explícito.
5. O resultado passa por `check()`; se falhar, não é gravado.

Não há modelo nesta etapa: a generalização é mecânica porque as lacunas já separam o que é
estrutura do que é dado.

### 5.6 Reparo

Quando um passo de skill falha com `not_found`, `ambiguous` ou `postcondition`:

1. O kernel roteia o `intent` daquele passo (com os valores atuais) pulando L0.
2. O conserto roda; se verificar, o resto da skill continua do passo seguinte.
3. O conserto é reescrito nos parâmetros da skill e gravado com `version + 1`, após `check()`.
4. Três falhas seguidas sem conserto põem a skill em quarentena.

Um passo que já agiu e falhou só na pós-condição nunca é refeito: o kernel para e informa.

Uma confirmação já dada antes do passo quebrado vale para o conserto; um conserto de classe
COMMIT sem confirmação prévia pede confirmação de novo.

## 6. Router e confiança

Camadas em ordem de custo; a primeira que propõe com confiança suficiente vence.

| Camada | O que faz | Custo esperado |
|---|---|---|
| L0 | Skill compilada: regex do gatilho + escopo presente na tela | < 1 ms |
| L1 | Gramática de comandos PT/EN + casamento lexical de alvos | < 1 ms |
| L2 | Holo 0.8B GGUF escreve Fly sobre o grafo serializado (`PolicyModel`) | alvo ≤ 600 ms |
| L2v | Alvo fora da árvore: Holo localiza na captura (`Grounder`) | alvo ≤ 800 ms |
| L3 | Modelo maior, opcional, desligado por padrão | — |
| L4 | Ninguém confiante: dizer ao usuário o que faltou | 0 |

`PolicyModel.plan(request, graph)` devolve `(texto Fly, confiança)` ou `(texto Fly, confiança, lacunas)`.
`ModelLayer` só aceita a proposta se toda lacuna usada tiver valor e esse valor for cópia de um
trecho literal do pedido, sem decodificar escapes (a skill aprendida repete o mesmo trecho cru).
Um modelo não consegue, por construção, escolher o texto que será digitado.
`ModelLayer(model, named_targets=True)` aplica a mesma ideia aos alvos: o nome de cada alvo tem de
aparecer no pedido, fora das lacunas. Os valores são retirados do pedido pela posição de cada lacuna
(o literal entre aspas, ou a única ocorrência), nunca por substituição global; se a posição é
ambígua, a camada se abstém. Um alvo não nomeado, em pedido sem verbo explícito de clique/marcação, ("envie" → botão "Enviar") só é aceito para
`invoke`/`toggle`, com um único controle compatível e confiança ≥ 0,9: o kernel pergunta antes de
agir ("Acionar “Enviar”?"); recusado, termina com `declined`; aceito, executa e **não compila
skill**. Se o alvo também é de risco (enviar, apagar), há uma única pergunta que mostra o pedido e
o alvo ("Envie o formulário? (Acionar “Enviar”)") e vale para os dois portões; o executor só a
aceita se o controle resolvido na hora for o mesmo elemento mostrado (mesmo `id`). O kill switch fica desarmado
enquanto a pergunta está aberta. Escrita em campo não nomeado é sempre recusada.

**Cobertura.** Um programa válido e verificado pode fazer só metade do pedido (o Holo L6 devolveu
só a marcação para "marque Aceito os termos e clique em Enviar"); a pós-condição não vê o que não
foi tentado. `uncovered(request, program, env, graph)` lista o que o pedido nomeia e o programa
omite: valores entre aspas não escritos, rótulos de controles da tela não usados como alvo e verbos
de ação sem um passo próprio. Com a lista não vazia (`Proposal.missing`), o kernel pergunta antes
de agir ("O plano não cobre …. Fazer só isto: …?"); recusado, termina com `incomplete`; aceito,
executa e **não compila skill**. Uma lacuna com valor vazio também é recusada. Limite: a checagem
só conhece rótulos presentes na tela e os verbos da gramática da L1; uma omissão dita por paráfrase
passa.

**Confiança** é uma estimativa de P(verificador passa), não um logit. Aceita-se quando
`confidence >= threshold[layer] + risk_shift[risk]`:

| | L0 | L1 | L2 | L2v |
|---|---|---|---|---|
| Limiar base | 0,90 | 0,75 | 0,60 | 0,50 |

| Risco do programa | OBSERVE / NAVIGATE | EDIT | COMMIT |
|---|---|---|---|
| Deslocamento | −0,10 | 0 | +0,15 |

Ações reversíveis podem rodar com menos certeza porque o verificador pega o erro; ações de
envio exigem mais. Os valores são iniciais; o ticket B4 os recalibra a partir do diário.

Regras da L1: empate entre candidatos (margem < 0,05) derruba a confiança para 0,4; alvo abaixo de
0,6 de similaridade faz a camada se abster. Abster-se é barato, errar não.

Depois de uma falha, outra camada só tenta do zero se nenhum passo EDIT ou COMMIT já foi aplicado.
Caso contrário o kernel para e informa onde parou.

Por padrão, dois servidores locais servem os pesos mesclados: L9 na porta 8091,
com a calibração original, e L2v-2 na 8093. O modo de pouca VRAM usa um servidor
com adaptadores por requisição e calibração própria. A L2v só propõe
um clique se L1/L2 não resolveram o pedido e o alvo não consta na árvore.
O limiar de roteamento acima não é a confiança do ponto: o executor exige
1,00 de confiança calibrada para clicar sem perguntar e sempre confirma
ações de risco. Como ainda não há calibração para a L2v-2 mesclada, todo ponto
válido nesse modo exige confirmação. Cliques visuais não são aprendidos como skills.

## 7. Orçamento de latência

Metas para o PC alvo (GTX 1650 Super, 4 GB). Salvo indicação explícita na própria linha, a coluna
"medido" é do backend de navegador na VM de desenvolvimento (CPU, Chromium headless); **nada foi
medido ainda no Windows nem com modelos reais**.

| Etapa | Meta | Medido |
|---|---|---|
| Snapshot do grafo | ≤ 10 ms | 2,0 ms p50, 7 nós, 100 amostras ([PR #7](https://github.com/alexzjss/flyboard/pull/7)) |
| Roteamento L0 / L1 | ≤ 1 ms | 0,03 ms / 0,12 ms p50, 1.000 amostras ([PR #7](https://github.com/alexzjss/flyboard/pull/7)) |
| Passo semântico verificado | ≤ 30 ms | 3,8 ms p50, 30 execuções ([PR #7](https://github.com/alexzjss/flyboard/pull/7)) |
| Skill de 3 passos (L0), pedido → verificado | ≤ 50 ms | 17,6 ms p50, 24,1 ms máx, 30 execuções ([PR #7](https://github.com/alexzjss/flyboard/pull/7)) |
| Ditado, texto final → campo verificado | ≤ 50 ms | 7,3 ms p50, 150 caracteres, 30 execuções ([PR #7](https://github.com/alexzjss/flyboard/pull/7)) |
| STT, soltar tecla → texto final | ≤ 250 ms | não medido (B2) |
| **Ditado ponta a ponta** | **≤ 300 ms** | não medido |
| L2 Holo, pedido → programa | ≤ 600 ms | não medido (B3). Referência não equivalente: benchmark de ação isolada em 120 passos sintéticos, Kaggle Tesla T4 FP32, p50 de 2,2 s no modelo base e 2,6 s no SFT ([PR #1](https://github.com/alexzjss/flyboard/pull/1)) |
| L2v localização visual | ≤ 800 ms | não medido (B3) |
| VRAM total (Holo + STT) | ≤ 3,5 GB | não medido |

Os números marcados com PR #7 foram medidos em 21/12/2026 no backend `browser` da VM de
desenvolvimento Linux (2 CPUs, Python 3.10.12, Playwright 1.66.1, Chromium headless 161.0.8219.4),
na página `tests/pages/form.html`: snapshot em 100 amostras após 5 de aquecimento; roteamento em
1.000 amostras após 10 de aquecimento, com uma skill compilada para L0; passos, skill e ditado em
30 execuções. É uma medição operacional, não o benchmark formal do B5. Quando um ticket medir de
novo uma etapa, esta coluna deve ser substituída pelo novo valor e pela referência do PR que trouxe
a medição.

Como o orçamento é atingido:

- Verificação imediata: se a pós-condição já vale logo após agir, não há janela de espera.
- STT com hipóteses parciais (`Utterance.final=False`) permite pré-aquecer L0/L1 antes do fim da fala.
- L2 recebe o grafo serializado só com nós acionáveis (`serialize`), sem imagem, quando a árvore basta.
- A imagem só é codificada em L2v.
- Saída do modelo restrita por gramática (GBNF derivada da EBNF acima): poucas dezenas de tokens.

## 8. Segurança

| Classe | Exemplos | Política padrão |
|---|---|---|
| OBSERVE | `wait`, `confirm` | livre |
| NAVIGATE | foco, rolagem, abrir, links, abas | livre |
| EDIT | preencher, marcar, botão desconhecido | livre, sempre verificado |
| COMMIT | enviar, excluir, pagar, publicar, Enter fora de campo multilinha | confirmação por passo |

- **Portão no executor.** O risco é reclassificado sobre o nó resolvido, em execução. Nenhuma
  camada do router consegue marcar um passo como seguro. Testado com um modelo "sequestrado" que
  responde `invoke button "Enviar"` com confiança 1,0: o usuário é consultado e, ao negar, nada é
  enviado.
- **Desconhecido é caro.** Operação não reconhecida é COMMIT; botão sem nome reconhecido é EDIT,
  nunca menos.
- **Envelope.** `Envelope(max_risk, ceiling)` limita o que um pedido autoriza. É definido pelo
  runtime; modelos não o leem nem escrevem.
- **Tela é dado.** Texto de nós entra no prompt do modelo em bloco delimitado e nunca é
  concatenado a instruções. Mesmo que o modelo seja enganado, o dano máximo sem confirmação é uma
  edição reversível e verificada.
- **Lacunas não são código.** Valores de usuário nunca são analisados como Fly.
- **Composição.** O rascunho é mostrado e precisa de aprovação antes de ser inserido.
- **Ditado.** Só insere se houver campo editável em foco.
- **Kill switch.** `CancelToken` é verificado antes de cada ação e durante esperas. Tecla global
  sempre ativa; movimento físico do mouse só enquanto o executor age (`KillSwitch.arm`, §4.2).
  O kernel zera o token uma única vez, no início de cada pedido: uma parada durante o rascunho
  ou a confirmação vale até o fim daquele pedido.
- **Diário local.** JSONL em disco; valores digitados não são gravados por padrão (`log_values`).
- **Sem rede.** O runtime não faz chamadas externas. L3 por API, se existir, é opt-in.

Limite conhecido: a classificação de COMMIT por radical de palavra (PT/EN) erra em rótulos fora da
lista ou em ícones sem nome. O padrão EDIT + verificação reduz o dano, mas não o elimina; B4 inclui
ampliar a lista e tratar botões sem nome dentro de diálogos como COMMIT.

## 9. O que é único

| | Agentes com modelo grande por passo | Macros / RPA | Ditado (Whisper etc.) | Flyboard |
|---|---|---|---|---|
| Custo do 2º uso de uma tarefa | igual ao 1º | zero, mas gravado à mão | — | zero, compilado sozinho |
| Tarefa nova | sim, lenta | não | não | sim (L1/L2) |
| Prova de que funcionou | não | não | não | pós-condição por passo |
| UI mudou | re-planeja tudo | quebra | — | conserta o passo e regrava |
| Texto exato com acentos | passa pelo modelo | sim | sim | sim, por cópia |
| Roda em 4 GB, offline | não | sim | sim | sim (meta) |
| Skill legível e auditável | não | parcialmente | — | texto Fly, verificado estaticamente |

A combinação que não encontramos em outro produto: **programas com lacunas + verificação por passo
+ compilação automática em skills que se consertam**. Esta comparação é de arquitetura; não há
benchmark lado a lado ainda (ticket B5 inclui medir).

## 10. Volante de dados

Cada linha do diário tem camada, confiança, risco, método e veredito do verificador. Isso alimenta:

- calibração dos limiares por camada (B4);
- treino do ranker L1 (pares pedido → nó escolhido e verificado);
- SFT do Holo para emitir Fly (pares pedido + grafo → programa verificado).

Tudo local. Exportar dados é uma ação explícita do usuário.

## 11. Limites atuais

- Só o backend de navegador foi executado. Windows UIA é desenho.
- `PolicyModel`, `Grounder`, `Writer` e `SpeechSource` só têm dublês de teste.
- O Holo treinado no PR #1 emite ações isoladas, não Fly; precisa de novo SFT (B3).
- A gramática da L1 cobre clicar, preencher, digitar, marcar/desmarcar, em PT e EN.
- Latências com modelo e VRAM no hardware alvo não foram medidas.

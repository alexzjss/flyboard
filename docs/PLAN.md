# Flyboard — Plano até 30/12/2026

Base: branch `devin/1797835798-runtime-skeleton`. Contratos em [ARCHITECTURE.md](ARCHITECTURE.md).
Cada ticket mexe em arquivos próprios e depende só das interfaces já existentes, então os cinco
tickets Fusion podem rodar em paralelo desde o dia 1.

## Demo de 30/12 (critério de pronto)

Rodando no PC do Alex (Windows, GTX 1650 Super), gravado em vídeo:

| # | Cenário | Prova |
|---|---|---|
| D1 | Ditado com acentos num campo real (Bloco de Notas e um campo de navegador) | texto idêntico ao transcrito; ≤ 300 ms após soltar a tecla |
| D2 | Formulário de várias etapas com confirmação antes de enviar | todos os passos `verified`; envio só após "sim" |
| D3 | Mesmo pedido de D2 pela segunda vez | camada `L0`, sem chamada de modelo, tempo ≥ 5× menor que a primeira |
| D4 | Controle sem nome acessível, só visível na tela | camada `L2v`, clique via Holo GGUF, pós-condição verificada |

D2–D4 já passam no backend de navegador com dublês de modelo (`tests/test_runtime_browser.py`).
O trabalho abaixo troca os dublês por peças reais e leva tudo ao Windows.

## Tickets Fusion (paralelos)

### B1 — Backend Windows UIA
Arquivos: `flyboard/platform/windows.py`, `tests/contract/`, `tests/pages/`.

- Implementar `UIAPlatform` conforme o desenho do docstring (thread MTA, cache, eventos, patterns,
  `SendInput` Unicode, DPI).
- Extrair de `tests/test_runtime_browser.py` uma suíte de contrato parametrizada por plataforma
  (`pytest --platform=browser|windows`).
- `python -m flyboard --doctor --platform windows` imprime nós, tempo de snapshot e foco atual.

Aceite:
- Suíte de contrato passa em `browser` (CI) e em `windows` contra Bloco de Notas e Edge.
- `insert_text` insere `Coração “aspas” — 東京 😀` sem alterar a área de transferência.
- Snapshot incremental ≤ 10 ms p50 numa janela com ~300 nós; valor medido vai para o PR.
- Tecla global e movimento físico do mouse acionam `CancelToken` em ≤ 50 ms.

Testes: suíte de contrato; teste unitário do mapeamento `ROLE_MAP`; em Linux os testes Windows são
`skip` com motivo. **Precisa do Alex**: rodar a suíte no PC e colar a saída (≈ 10 min).

### B2 — Fala
Arquivos: `flyboard/speech/`.

- `SpeechSource` real: captura com push-to-talk (três teclas: ditado, comando, composição), VAD,
  STT local em PT-BR com hipóteses parciais.
- Escolher o motor por medição (faster-whisper vs whisper.cpp; tamanhos small / turbo) em CPU e GPU.
- Formatador opcional de pontuação falada ("vírgula", "nova linha"), desligado por padrão.

Aceite:
- Soltar a tecla → `Utterance(final=True)` em ≤ 250 ms p50 para frases de até 5 s, no hardware alvo.
- WER em PT-BR medido num conjunto fixo de 50 frases com acentos, nomes e números; valor no PR.
- VRAM do STT medida; se passar de 1 GB junto com o Holo, STT vai para CPU.
- Ditado nunca chama o router (teste).

Testes: arquivos WAV fixos → texto esperado; teste de modo por tecla; teste de latência marcado `slow`.

### B3 — Modelos: Holo como `PolicyModel`, `Grounder` e `Writer`
Arquivos: `flyboard/models/`, `train/`, `export/`, `eval/`.

- Cliente llama.cpp (servidor local) com gramática GBNF gerada a partir da EBNF do Fly.
- Novo SFT do Holo3.1-0.8B: entrada = pedido + `serialize(graph)`, saída = programa Fly com lacunas.
  Reaproveitar o gerador sintético do PR #1, trocando o alvo de ação única por programa.
- `Grounder`: descrição + captura → `(x, y, confiança)`.
- `Writer`: pedido de composição → rascunho.
- Quantização (Q4_K_M e Q5) e medição no hardware alvo.

Aceite:
- Saída sempre analisável por `loads_program` (gramática garante; teste com 200 amostras).
- Taxa de passagem do verificador em programas de 1–4 passos no conjunto retido ≥ 85%; texto exato
  em 100% dos casos de digitação (lacunas).
- L2 ≤ 600 ms p50 e L2v ≤ 800 ms p50 na GTX 1650 Super; VRAM total ≤ 3,5 GB. Valores no PR.
- Confiança reportada com curva de calibração (confiança × taxa de passagem).

Testes: testes de contrato com servidor falso; benchmark `eval/` estendido para Fly.
**Precisa do Alex**: rodar o benchmark de latência no PC.

### B4 — Router e skills
Arquivos: `flyboard/router/`, `flyboard/skills/`, `flyboard/core/safety.py`.

- Ampliar a gramática da L1 (selecionar em lista, abrir app, rolar, atalhos, "próximo/anterior").
- Ranker de elementos aprendido atrás de `Layer`, treinado a partir do diário e do gerador sintético.
- Calibração dos limiares por camada a partir do diário.
- Compilador: inferir pós-condições a partir do `Delta` observado, inferir `in` (escopo), fundir
  variantes do mesmo gatilho, gatilhos tolerantes a pequenas variações de fala.
- Segurança: ampliar radicais de COMMIT; botão sem nome dentro de diálogo conta como COMMIT.
- Preenchimento múltiplo: "e"/"and" (em qualquer caixa) pode ser separador de campos ou parte de
  um rótulo ("cidade e estado"). Decidir consultando os rótulos da tela: se o trecho inteiro casa
  um rótulo existente, é um campo só; se nenhuma leitura casa, abster-se.

Aceite:
- Conjunto fixo de 100 pedidos PT/EN: L1 acerta ≥ 80% dos que estão na gramática e se abstém em
  100% dos que não estão (nenhuma ação errada).
- Skill compilada em tela A não dispara em tela B sem o escopo (teste).
- Reparo cobre renomear, mover e trocar o papel de um controle (3 testes).
- Roteamento L0 + L1 ≤ 1 ms p50 com 500 skills na biblioteca.
- "preencha cidade e estado com X" numa tela com o campo "Cidade e estado" preenche um campo;
  numa tela com "Cidade" e "Estado" separados não age errado (teste nos dois sentidos).

Testes: unitários sem navegador; propriedade `loads(dumps(skill)) == skill` para toda skill compilada.

### B5 — Shell, overlay e demo
Arquivos: `flyboard/app/`, `scripts/`, `tests/e2e/`.

- Processo residente com bandeja, teclas globais e overlay: estado (ouvindo / agindo), rascunho de
  composição, pedido de confirmação, botão de parar. Implementa `UserIO`.
- `python -m flyboard.bench`: executa D1–D4 e imprime latências por camada a partir do diário.
- Roteiro da demo e páginas/apps de teste; gravação do vídeo.
- Comparação lado a lado: mesma tarefa com modelo por passo (baseline do PR #1) × Flyboard.

Aceite:
- D1–D4 passam em `browser` no CI com modelos reais ou gravados, e no Windows manualmente.
- Confirmação e kill switch funcionam sem foco na janela do Flyboard.
- Relatório de latência gerado por comando único.

Testes: e2e em `browser`; teste de `UserIO` do overlay com eventos sintéticos.

### B6 — Integração (Arquiteto)
Arquivos: `flyboard/app/build.py` (raiz de composição), `flyboard/config.py`, `tests/e2e/`.

- Único ponto que monta plataforma + kernel + fala + modelos. B3 e B2 exportam peças
  (`HoloPolicy`, `HoloGrounder`, `HoloWriter`, `LocalSpeech`); nenhum outro módulo constrói `Kernel`
  fora de testes. O shell do B5 recebe o kernel pronto.
- Tabela única de teclas e portas (abaixo) em `flyboard/config.py`; B1, B2 e B5 leem dali.
- D1–D4 no backend `browser` por um comando, com as peças reais disponíveis: STT em CPU a partir
  de WAV; Holo GGUF quando o B3 publicar o SFT. Cada cenário diz no relatório se usou peça real
  ou dublê.

Aceite:
- `python -m flyboard.app.build --demo` roda D1–D4 em `browser` e imprime, por cenário, camada,
  tempo e origem de cada peça (`real` / `dublê`).
- Sem servidor de modelo ou sem pesos de STT, o comando ainda roda e marca a peça como ausente.
- Teste e2e no CI com dublês; teste marcado `slow` com STT real.

#### Teclas (uma tecla sozinha, sem modificadores)

`Ctrl+Alt` é AltGr no Windows (em ABNT2 digita `₢`, `?`, `/`…) e `Ctrl+Shift+Esc` abre o
Gerenciador de Tarefas; por isso nenhum acorde com `Ctrl+Alt` nem teclas reservadas do sistema.
As teclas são engolidas pelo gancho (não chegam ao aplicativo em foco).

| Função | Tecla | Comportamento |
|---|---|---|
| Ditado | F8 | segurar para falar |
| Comando | F9 | segurar para falar |
| Composição | F10 | segurar para falar |
| Sim (confirmar) | F6 | toque; só tem efeito com confirmação pendente |
| Não (recusar) | F7 | toque; só tem efeito com confirmação pendente |
| Parar | Pause | toque; sempre ativa. Mouse físico também para, só durante a ação |

#### Portas (somente `127.0.0.1`)

| Serviço | Porta |
|---|---|
| llama.cpp (`llama-server`, L9 ou servidor único opcional) | 8091 |
| whisper.cpp (`whisper-server`), se usado | 8092 |
| llama.cpp (`llama-server`, L2v-2 mesclada) | 8093 |

## Tarefas Lite (operador)

| # | Tarefa | Aceite |
|---|---|---|
| L1 | README: seção "Runtime" com instalação e `python -m flyboard --url ...` | comandos copiados do README rodam numa VM limpa |
| L2 | CI: GitHub Actions com `pytest` (sem `test_training.py` quando não há torch) e `ruff` | verde na branch base |
| L3 | `scripts/setup_windows.ps1`: Python, venv, dependências, Playwright | Alex roda um comando e `--doctor` responde |
| L4 | `scripts/fetch_models.py`: baixa GGUF e modelo de STT com checagem de hash | segunda execução não baixa nada |
| L5 | Extra `runtime` no `pyproject.toml` separando dependências de treino | `pip install .[runtime]` não instala torch |
| L6 | Rodar o notebook Kaggle do novo SFT (B3) e anexar métricas | tabela de métricas no PR do B3 |
| L7 | Manter a coluna "medido" de ARCHITECTURE.md §7 atualizada | cada número cita o PR de origem |

## Cronograma

| Data | Marco |
|---|---|
| 21/12 | Esqueleto e contratos (este PR). Disparar B1–B5 e L1–L5 |
| 22–24/12 | B1: snapshot + ações no Windows. B2: motor escolhido. B3: gramática + dados Fly. B4: L1 ampliada. B5: overlay |
| 24/12 | **Checkpoint 1**: Alex roda `--doctor` e a suíte de contrato no PC. D1 com STT real em `browser` |
| 25–27/12 | B3: SFT + GGUF + medição. B1: eventos + kill switch. B4: ranker + calibração. B5: bench |
| 27/12 | **Checkpoint 2**: D1–D4 em `browser` com modelos reais; latências medidas no PC do Alex |
| 28/12 | Integração no Windows; correções do que o checkpoint 2 mostrar |
| 29/12 | Congelar código. Ensaio da demo, vídeo, tabela comparativa |
| 30/12 | Demo D1–D4 no PC do Alex |

## Riscos

| Risco | Sinal | Plano B |
|---|---|---|
| Holo 0.8B não escreve Fly bem o bastante | < 85% no conjunto retido em 26/12 | L2 só para um passo por vez (como no PR #1), L1 cobre o multi-passo |
| L2 acima de 600 ms na 1650 Super | medição de 27/12 | grafo serializado menor (top-k da L1), Q4, sem imagem fora de L2v |
| STT + Holo não cabem em 3,5 GB | medição de B2/B3 | STT em CPU com modelo menor |
| Apps com UIA pobre | suíte de contrato falha em app real | demo em Bloco de Notas + Edge; L2v cobre o resto |
| Só o Alex tem o hardware | checkpoints atrasam | scripts de um comando (L3) e saída colável; nada bloqueia o CI em `browser` |

## Regras para os agentes

- Teclas e portas vêm de `flyboard/config.py` (tabela do B6); nenhum módulo define as suas.
- Só `flyboard/app/build.py` monta o produto; os outros módulos exportam peças.
- Não mudar assinaturas em `flyboard/core`, `flyboard/dsl` e `flyboard/platform/base.py` sem
  avisar o Arquiteto; os outros tickets dependem delas.
- Um PR por ticket, contra a branch base. Sem merge.
- Todo número de latência ou acurácia no PR diz onde e como foi medido.
- Nada que só rodou em `browser` é descrito como funcionando no Windows.

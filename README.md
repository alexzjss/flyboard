# Flyboard — treino local de um modelo de interface

O Flyboard treina um **adaptador próprio** para o Holo 3.1 (0.8B por padrão), não um modelo de bilhões de parâmetros iniciado do zero. O objetivo é ensinar um modelo pequeno a localizar controles e escolher a próxima ação em português ou inglês usando dados verificáveis. Não é um clone pronto do Skydive: não captura o desktop real, não usa microfone, não executa saídas do modelo e não controla o sistema operacional. O único executor deste projeto é a política-oráculo, que opera em páginas sintéticas do Chromium.

O Skydive elimina boa parte da espera do ciclo captura → modelo → ação com visão e áudio contínuos e processamento em paralelo. Em hardware modesto, a aposta aqui é diferente: **mandar texto compacto quando a interface expõe sua estrutura e usar a imagem quando o texto não basta**. Depois do treino, vale medir cada caminho antes de investir em cache, captura contínua ou em um modelo maior.

## Como a decisão é criada

1. **O que o modelo recebe:** um pedido em português ou inglês, a observação antes da ação e o histórico de ações anteriores. A observação pode ser uma captura ou dados da árvore de interface. Identificadores dos nós são opacos e estáveis dentro do episódio: não indicam a resposta.
2. **Como aprende:** primeiro, o oráculo mostra respostas corretas verificadas no navegador. O SFT ensina o formato e imita essas demonstrações. Depois, o GRPO compara várias respostas ao mesmo estado e dá mais peso às que passaram no verificador, quando o grupo tem resultados diferentes.
3. **O que pode decidir:** apontar (clique, duplo, direito), arrastar, digitar, usar atalho, rolar, esperar, sinalizar conclusão, declarar que o alvo não está visível ou pedir esclarecimento. O treinamento inclui ditado literal e composições curtas, além dos controles básicos. Pedir esclarecimento, esperar, clique duplo e direito são parte do contrato, não habilidades validadas.
4. **No produto futuro:** quando houver uma correspondência acessível inequívoca, uma regra pode resolver a ação sem chamar o modelo. Em uma tela ambígua, o runtime pode recorrer à imagem, pedir esclarecimento ou passar a decisão a um modelo maior. A execução deve ficar separada do modelo: uma proposta de ação nunca é autorização para executá-la.

### O que isso demonstra no portfólio

O diferencial não é só “uma IA que clica”. É um experimento reproduzível que liga geração de dados, verificadores do DOM, ajuste fino e avaliação em telas que não entraram no treino. Uma demonstração forte compararia **base × SFT × GRPO** e **imagem × árvore × delta** na mesma bancada, com acurácia, falsos alarmes de alvo ausente, latência e memória. Mostre também um erro reproduzível e o que mudou ao corrigir o problema. O teste mínimo prova que as etapas rodam; não prova que o modelo ficou melhor nem que funciona em qualquer aplicativo. Um vídeo de uma tarefa real com fallback e intervenção humana seria a próxima demonstração, quando o runtime existir.

## Reprodução rápida

Python 3.10+, Git e Chromium. Estas instruções assumem Linux/macOS com shell POSIX; no Windows é possível treinar/gerar em WSL2 e servir o GGUF com llama.cpp nativo.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[train,test]'
python -m playwright install chromium  # no Linux, acrescente --with-deps se faltar biblioteca
python -m datagen.generate --output data/smoke --count 12 --test-count 8
python -m pytest -q

python -m train.sft --config configs/cpu-smoke.json --data data/smoke/train.jsonl --output runs/sft
python -m train.grpo --config configs/cpu-smoke.json --data data/smoke/train.jsonl \
  --adapter runs/sft --output runs/grpo
python -m eval.benchmark --config configs/cpu-smoke.json --data data/smoke/test.jsonl \
  --adapter runs/grpo --smoke
```

É possível usar Chrome instalado com `--browser-path /caminho/para/chromium` na geração e a variável `FLYBOARD_BROWSER` nos testes. No perfil CPU, a primeira execução baixa cerca de 2.1 GiB de pesos e pode levar minutos; os passos de treino consomem bem mais RAM que a inferência. Não use o perfil CPU como referência para latência na GPU.

### Treinar no Kaggle

Importe [notebooks/kaggle_train.ipynb](notebooks/kaggle_train.ipynb). Ative Internet e selecione GPU. Comece com `configs/kaggle-0.8b.json` (LoRA FP32: o treino em FP16 produziu gradientes não finitos na T4), depois teste `configs/kaggle-4b.json` separadamente (QLoRA NF4 FP16; instale também `.[qlora]`). Os perfis usam resolução reduzida, um exemplo por vez, checkpoints de gradiente e, no SFT, acumulação de gradiente. São pontos de partida para 16 GB, não garantias de memória nem de que haverá T4/P100 grátis no momento. O perfil 4B/P100 depende de um pacote bitsandbytes com suporte ao CUDA e à arquitetura da GPU disponíveis no notebook; se ele não funcionar, use o 0.8B LoRA.

Para aumentar o volume, use mais episódios, faça mais passos com `--steps` e compare em um conjunto de teste fixo. Controle a RAM/VRAM com `max_image_edge`, `max_new_tokens`, `rank` e `checkpointing` no JSON. Os limites de geração preservam espaço para a chamada nativa: 44 tokens para cliques e 76 para trajetórias com arrasto; `max_new_tokens` ajusta o espaço para digitação sem baixar desse piso de 44 tokens. **Não faça seleção de hiperparâmetros no conjunto de teste final**: gere outro conjunto para desenvolvimento, com outra semente, e mantenha o final congelado.

## Como os dados e o treino funcionam

- **Geração:** `datagen.generate` cria formulários, menus, diálogos, tabelas, preferências, arquivos e barras de ferramentas, com temas claros/escuros, idiomas, viewport e DPI variáveis. Há pedidos diretos, pedidos pela função do controle e alvos ausentes que exigem `not_found`. Nas trajetórias, o oráculo abre o menu e o diálogo, digita, usa um atalho, rola, arrasta e finaliza. Cada passo só é gravado após uma asserção do DOM.
- **Digitação:** o oráculo focaliza o campo, insere o texto e confirma com `Control+Enter` numa página de teste. No ditado, a recompensa exige igualdade exata, incluindo acentos, aspas, espaços e quebras de linha. Na composição de um e-mail curto, ela aceita redações diferentes e confere idioma por heurística, menção à reunião, verbo de remarcação, dia solicitado e limites de tamanho. É uma heurística por palavras-chave: pode rejeitar flexões válidas ou frases com negação, como “não foi cancelada”; um avaliador semântico fica para uma etapa futura. Isso não avalia tom, gramática ou sentido completo; é um verificador binário para uma família de tarefas, não uma capacidade de escrever qualquer texto. Nenhuma mensagem real é enviada.
- **Observações:** cada linha JSONL guarda a imagem pré-ação, árvore de UI, delta pré-ação, árvore anterior, histórico de ações, rótulo, verificador e delta pós-ação. As caixas são `[x0,y0,x1,y1]` normalizadas (0–1000); nas imagens, a origem fica no canto superior esquerdo e o DPI não muda o espaço normalizado. IDs estáveis, papel, nome, pai, foco, estado e caixa formam o contrato de `datagen.tree.Node`. Um coletor futuro de Windows UIA/macOS AX pode alimentar esse contrato sem depender de Playwright. `+` adiciona um nó, `-` remove por ID e `~` substitui o nó inteiro.
- **Entrada:** `--mode image` envia a captura; `tree` envia a árvore; `delta` envia a árvore anterior e a diferença; `mixed` alterna imagem, delta e árvore. No modo delta atual, a árvore anterior ainda é reenviada: a economia de tokens com estado persistente/prefixo em cache precisa ser implementada e medida em um runtime.
- **Ação:** o registro usa JSON como `{"action":"click","x":365,"y":142}`. O prompt declara ferramentas e o SFT produz chamadas `<tool_call><function=…>…</function></tool_call>` de acordo com o [template do Holo 3.1](https://huggingface.co/Hcompany/Holo-3.1-0.8B/blob/main/chat_template.jinja). As coordenadas inteiras de clique seguem a [documentação H Company](https://hub.hcompany.ai/models-api/build-an-agent/function-calling). Outros nomes são ferramentas do Flyboard: `double_click`, `right_click`, `drag`, `type`, `hotkey`, `scroll`, `wait`, `done`, `not_found` e `ask_user`. Nem todas aparecem no oráculo desta versão.
- **SFT e GRPO:** o SFT aplica LoRA no modelo de linguagem e calcula perda só sobre os tokens da resposta. O GRPO amostra respostas do adaptador, dá recompensa 1 para clique dentro da caixa, ausência correta ou ação com argumentos compatíveis com o verificador; caso contrário, dá 0. Calcula a vantagem relativa ao grupo e atualiza a política com razão cortada e penalidade KL contra o modelo-base. Se todas as respostas do grupo recebem a mesma recompensa, o termo de vantagem é zero; o log registra isso para não confundir execução bem-sucedida com aprendizado.
- **Avaliação e velocidade:** layouts e paletas do teste não aparecem no treino. A base e o adaptador recebem as mesmas observações. A saída é uma única ação, sem raciocínio exibido, com orçamento pequeno para cliques/atalhos e maior para digitação depois de focalizar o campo. O benchmark reporta acerto, falsos alarmes de ausência, saídas inválidas, latência p50/p95 (pré-processamento mais geração) e tokens gerados, inclusive separados por ação esperada. `--smoke` cobre clique, alvo ausente, ditado e composição com um exemplo de cada. Use `--mode image`, `--mode tree` ou `--mode delta` em rodadas separadas para comparar as mesmas telas por modalidade. O teste mede **próximas ações com histórico do oráculo**, não conclusão autônoma nem generalização a apps reais.

## Exportar e usar localmente

Use uma revisão recente do [llama.cpp](https://github.com/ggml-org/llama.cpp) com suporte a Qwen3.5, ao projetor de visão e a `--no-mtp` (o Holo 3.1 não traz a cabeça especulativa no checkpoint que exportamos). Tenha `llama-quantize` e `llama-server` de uma release ou do build; use o checkout para o conversor Python. Rode estes comandos no Flyboard, no ambiente de treino.

```bash
python -m export.gguf --adapter runs/grpo --output runs/gguf \
  --llama-cpp ../llama.cpp --quantizer ../llama.cpp/build/bin/llama-quantize

llama-server -m runs/gguf/flyboard-Q4_K_M.gguf \
  --mmproj runs/gguf/mmproj-flyboard-f16.gguf \
  --host 127.0.0.1 --port 8080 -c 2048 -np 1 -ngl 99 \
  --chat-template-kwargs '{"enable_thinking":false}'
```

A exportação funde o adaptador com o checkpoint original sem quantização e gera GGUF Q4_K_M para o modelo de linguagem e F16 para o projetor. Para 4B, acrescente `--base Hcompany/Holo-3.1-4B`. `--merge-only` gera apenas `merged-hf/`. Sirva o resultado via `/v1/chat/completions`: envie a instrução e uma imagem ou o texto da árvore, junto com a lista de ferramentas de `datagen.actions.tool_schema()`; o servidor pode retornar as chamadas já separadas no campo `tool_calls`.

| Máquina | Primeiro teste recomendado |
|---|---|
| GTX 1650 Super (4 GB) | Comece com 0.8B Q4_K_M, uma sessão, contexto 2048, captura redimensionada. Use um build CUDA compatível com a arquitetura Turing (SM 7.5); se faltar VRAM, reduza o contexto/lotes ou `-ngl` e teste `--no-mmproj-offload`. O 4B pode precisar de offload parcial e perder velocidade. |
| MacBook Air M1 / outros Apple Silicon | Use o mesmo GGUF com build Metal e comece no 0.8B. Para testar MLX, exporte com `--merge-only` e tente `python -m mlx_vlm.convert --hf-path runs/gguf/merged-hf --mlx-path runs/mlx -q` numa versão de [mlx-vlm](https://github.com/Blaizzy/mlx-vlm) com Qwen3.5 visual. Meça separadamente; o suporte da conversão e a memória disponível variam. |

Não há medição de desempenho nesses computadores neste repositório. Para montar o produto, a próxima etapa é conectar captura + UIA/AX, OCR ou imagem como fallback, e STT local em português (por exemplo, whisper.cpp). Para baixa latência, o executor futuro deve inserir o bloco de texto em uma operação, por colagem controlada ou num lote de eventos Unicode do `SendInput` no Windows, sem digitar tecla por tecla. Deve validar a janela e o foco antes de inserir, permitir interrupção imediata e pedir confirmação antes de ações externas como enviar uma mensagem. O pipeline oferece um modelo para testar esse desenho, não esses controles de runtime.

## Runtime

O pacote `flyboard/` é o runtime: grafo de UI, linguagem Fly, router em camadas, executor com
pós-condições, compilador de skills e abstração de plataforma. Hoje só o backend de navegador
(Chromium via Playwright) foi executado; o backend Windows UIA é um desenho ainda não implementado
(ticket B1). Nada nesta seção deve ser lido como validação do backend Windows.

### Instalação local (Linux/macOS)

Python 3.10+ e Git. Em uma cópia limpa do repositório:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[runtime]'
python -m playwright install chromium
python -m flyboard --url tests/pages/form.html --doctor
python -m flyboard --url tests/pages/form.html
```

No Linux, se o Chromium não abrir por falta de bibliotecas do sistema, use
`python -m playwright install chromium --with-deps`. Para ver a janela em vez de rodar headless,
acrescente `--headed` ao último comando. O REPL aceita comandos em linguagem natural, `d: texto`
para ditado no campo em foco, `:tree`, `:skills` e `:q`.

Para rodar os testes do runtime:

```bash
python -m pip install -e '.[runtime,test]'
python -m pytest -q --ignore=tests/test_training.py
```

`test_training.py` precisa de torch; torch faz parte somente do extra `train`, nunca do extra
`runtime`. Portanto `python -m pip install -e '.[runtime]'` instala Playwright/Pillow, mas não
instala torch nem as bibliotecas de treino.

### Windows

Em um PowerShell aberto na raiz do repositório:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
```

O script instala Python 3.12 pelo winget se não houver Python 3.10+, cria `.venv`, instala
`.[runtime,test]`, baixa o Chromium do Playwright e termina rodando `--doctor` no backend
`browser`. Enquanto B1 não implementa o UIA, isso valida o ambiente do Windows sem afirmar que o
backend Windows funciona. Depois do B1, a verificação alvo será
`.\.venv\Scripts\python.exe -m flyboard --doctor --platform windows`.

### Modelos locais

O runtime ainda não consome esses arquivos (B2/B3), mas o download já é reproduzível e verificado:

```bash
python scripts/fetch_models.py --list
python scripts/fetch_models.py
```

O conjunto padrão baixa cerca de 1,3 GiB em `models/`: Holo 3.1 0.8B Q4_K_M, projetor de visão
F16 e Whisper small para whisper.cpp. Cada arquivo tem SHA-256 fixo no script; uma segunda execução
verifica os arquivos e imprime `present`, sem baixar nada. Para baixar só um item, use por exemplo
`python scripts/fetch_models.py --only whisper-small`.

Arquitetura em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); plano até 30/12 em [docs/PLAN.md](docs/PLAN.md).

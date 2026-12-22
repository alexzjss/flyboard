# B3 — Treino, exportação e benchmark Fly

O cliente roda só em loopback, na porta 8091. A montagem do produto fica em
`flyboard/app/build.py` (B6). `HoloPolicy.plan()` devolve texto, confiança e valores das
lacunas; `ModelLayer` valida que cada valor é um trecho literal do pedido. Nunca execute
programas produzidos pelo modelo sem o `Interpreter`. O modelo não emite `confirm`: a aprovação
de ações de risco é do executor e a de rascunhos é do kernel.

Para texto literal em comandos da L2, use aspas (`preencha Nome com “João”`) ou um trecho final
com dois-pontos (`digite: Coração 😀`). Em comandos de preenchimento que a L1 também
reconhece, use aspas curvas para delimitar texto com aspas ASCII ou quebras de linha reais.
Não há decodificação de escapes: `\n` no pedido significa os
dois caracteres literais. A L2 mascara os valores antes de enviar o pedido e os copia localmente.
Diferenças entre `slots_for` (L2) e a gramática da L1 na base do PR #9:

- `Fill Message with 'Hello'` e `Fill Message with Hello`: a L1 extrai `Hello`; a L2 não
  cria lacuna. Para ambas reconhecerem o valor, use `"Hello"` ou `“Hello”`.
- `Fill Message with «alpha and Other with "beta"»`: a L2 lê um único literal, mas a L1
  pode interpretar duas atribuições se os dois campos existirem. Use aspas curvas `“…”`
  para proteger o literal com aspas ASCII.
- `digite: Coração 😀` e `Focus Message and write "Hello"`: a L2 extrai a cauda explícita
  ou o valor entre aspas; a L1 não reconhece esses comandos.

Quando o grafo não cabe, a L2 prioriza rótulos citados, foco e similaridade da L1, sem alterar IDs.
O JSON de entrada da política tem teto de 1536 bytes UTF-8, deixando espaço para o sistema, o
template e até 192 tokens de saída em um contexto de 2048. A L2 não envia captura; a L2v recebe uma imagem redimensionada
com as coordenadas em 0–1000 e converte o resultado para pixels do grafo.

## Treino e GGUF

Para reproduzir a L8, rode `python -m train.fly_l7_kaggle --curriculum l8` a partir
do repo num notebook privado do Kaggle com T4 e Internet. A L8 treina com formulários
variados de preenchimento e consentimento e com cenas visuais de múltiplos alvos.
O runner remove o `torchao`, treina em FP32 e exporta Q4_K_M, Q5_K_M e projetor F16 para
`/kaggle/working`. Para retomar só a exportação, use `--resume-export DIRETÓRIO`
com o adaptador, `fly-run.json` e `fly-training.jsonl` do treino concluído.
Sem `--curriculum`, o runner mantém a receita L7.

Use `--curriculum l9` para repetir os 2.560 exemplos L7 completos, com
1.120 exemplos direcionados do currículo L8 e 160 pedidos com controle ausente
e vizinhos plausíveis. A mistura é embaralhada pelo SFT e treinada desde o Holo
base, com 960 atualizações FP32. A suíte fixa do Arquiteto fica separada.

### L10 experimental

A [v2 do notebook L10](https://www.kaggle.com/code/alexdejesussantana/flyboard-l10-fly-sft/versions/2)
treinou com 3.840 exemplos da mistura L9 e 1.600 das novas famílias L10 (29,4%).
O notebook exportou os três GGUFs do [dataset privado L10](https://www.kaggle.com/datasets/alexdejesussantana/flyboard-l10-gguf).
A L10 acertou 9/9 casos novos do Arquiteto e não regrediu na suíte fixa, mas
falhou no gate de quatro passos no sintético CPU: 39/40 (97,5%) contra
40/40 da L9, abaixo do mínimo de 98%. A L9 permanece padrão de texto e a L2v
continua desligada. Para reproduzir a avaliação L10, use a
[calibração experimental Q4_K_M](../configs/holo-fly-l10-q4_k_m-calibration.json)
somente com os pesos identificados pelos hashes no arquivo.

### L2v-1 experimental

`python -m train.fly_l7_kaggle --curriculum l2v1` treina uma LoRA visual
separada a partir do Holo base em Kaggle/T4, em FP32 e sem `torchao`. O currículo
tem 3.200 capturas (painéis de desenho e controles de interfaces sintéticas),
com negativos `null` e coordenadas compactas compatíveis com `POINT_GRAMMAR`.
O runner exporta GGUFs visuais Q4_K_M/Q5_K_M, o projetor F16 e a LoRA F16
independente; nenhum deles substitui a L9 para texto.

Para calibrar e avaliar o GGUF visual isoladamente, gere os splits retidos com
`python -m train.fly_data --curriculum l2v1 --output data/l2v1 --count 0 --calibration-count 160 --test-count 400`
e use `eval.fly_benchmark --data data/l2v1` com o servidor visual. A cena fixa de
`eval.fly_architect` é uma avaliação separada. O mínimo é 80% de pontos corretos
e 90% de `null` no sintético, mais 5/5 presentes e 2/2 ausentes na cena fixa.
Os pesos estão no [dataset privado L2v-1](https://www.kaggle.com/datasets/alexdejesussantana/flyboard-l2v1-gguf).

O teste visual original tinha 312 alvos presentes e 88 ausentes. A correção
das formas sobrepostas mudou o consumo da semente compartilhada, regenerando
também cenários de controles. Use o teste corrigido de 400 casos (316 presentes
e 84 ausentes) para comparar L2v-1 e L2v-2 no mesmo split. Com os pesos L2v-1
mesclados, o resultado corrigido foi 182/316 pontos e 83/84 respostas `null`,
contra 191/312 e 85/88 no original. Não é uma comparação pareada.
A calibração experimental `configs/holo-fly-l2v1-q4_k_m-calibration.json` vale
somente para o GGUF visual mesclado Q4_K_M e o projetor F16 identificados pelos
hashes no arquivo. Em CPU, o modelo acertou 191/312 pontos e retornou `null`
em 85/88 ausências; na cena fixa, fez 5/5 e 2/2. **A L2v-1 não é usada no produto**:
o resultado sintético em alvos presentes ficou abaixo de 80%.

No llama-server b13562, o experimento de servidor único usa o Holo **base**,
`--lora texto.gguf,visual.gguf` (um único argumento) e seleciona explicitamente
o adaptador por requisição: `"lora": [{"id": 0, "scale": 1}]` para texto ou
`"lora": [{"id": 1, "scale": 1}]` para visão; confirme os IDs em
`GET /lora-adapters`. Requisições com adaptadores diferentes não compartilham
batch e a troca pode invalidar o cache do prompt. Não carregue a LoRA visual
sobre o GGUF L9 já mesclado. O caminho isolado mantém a L9 Q4_K_M na porta 8091
e executa o GGUF visual com projetor em outra porta (8092 é reservada ao STT).
O modo com dois servidores é somente uma referência de medição.

### L2v-2 conservadora (padrão com servidor único)

O [notebook L2v-2 v1](https://www.kaggle.com/code/alexdejesussantana/flyboard-l2v2-sft/versions/1)
treinou a LoRA visual separada em 12.800 exemplos (3.200 atualizações FP32)
e exportou os pesos do [dataset privado L2v-2](https://www.kaggle.com/datasets/alexdejesussantana/flyboard-l2v2-gguf).
No servidor único, a L2v-2 passou no teste corrigido (267/316 pontos e 84/84
respostas `null`) e na cena fixa (5/5 presentes e 2/2 ausentes).
Use a [calibração visual](../configs/holo-fly-l2v2-q4_k_m-per-request-calibration.json)
somente com o Holo base Q4_K_M, o projetor e os adaptadores identificados pelos
hashes no arquivo. Ela não calibra a L9 por requisição nem o GGUF visual mesclado.

No b13562, verifique os IDs e zere as escalas globais com `POST /lora-adapters`
e corpo `[]` se necessário; confirme escala zero no GET antes de selecionar
o adaptador com `LlamaClient(lora_id=...)`. O pico em **Tesla T4 ≠ GTX 1650 Super**
foi 1.151 MiB sem STT. Isso não valida os 4 GB da GTX 1650 Super com STT.

O produto usa L9 (ID 0) para texto e L2v-2 (ID 1) para visão na mesma porta.
Suba o servidor com os pesos que correspondem aos SHA-256 do
[perfil padrão](../flyboard/app/holo-per-request-calibration.json).
O arquivo base é a quantização Q4_K_M **sem** mesclar a L9; o adaptador de
texto é a LoRA F16 separada, não o GGUF mesclado usado no comparativo.

```sh
llama-server -m base-q4.gguf --mmproj mmproj-flyboard-f16.gguf \
  --lora l9-adapter.gguf,flyboard-l2v2-lora-f16.gguf --lora-init-without-apply \
  --host 127.0.0.1 --port 8091 --alias holo --jinja -c 2048 -np 1 -ngl 99
# Em outro terminal, após /health indicar "ok":
curl -fsS -H 'Content-Type: application/json' -d '[]' http://127.0.0.1:8091/lora-adapters
curl -fsS http://127.0.0.1:8091/lora-adapters
python -m flyboard.app.build --demo
```

Só há captura depois de L1/L2 e se não houver correspondência do alvo na árvore.
A L2v só propõe um clique simples (`invoke`); não escreve, preenche, alterna nem
compila skills. Abaixo de **1,00 de confiança calibrada**, o executor pergunta
«Clicar em X aqui?»; pedidos de risco sempre exigem confirmação. `null` não clica.
Na **Tesla T4 ≠ GTX 1650 Super**, o limiar 1,00 corresponde à faixa bruta [0,7; 0,8).
No teste corrigido e separado, essa faixa aceitaria 19/400 casos antes dos
filtros da aplicação, com 19/19 acertos. Ao incluir a faixa calibrada seguinte
(0,883), seriam 246/282 acertos (87,23%). Esse é um critério empírico: 19/19 não
demonstra que a precisão em produção seja de 98%.

#### Recalibração textual — Tesla T4 ≠ GTX 1650 Super

llama.cpp b13562 CUDA, Linux, Chromium headless, sem STT. Mesma suíte
sintética: 120 exemplos textuais para ajuste e 240 separados para teste.
Latência no cliente (inferência, sem captura, execução ou STT); p95 pelo
posto mais próximo.

| Configuração da L9 | p50 | p95 | Confiança prevista na faixa [0,9; 1] | Acerto observado nessa faixa |
|---|---:|---:|---:|---:|
| Servidor único, LoRA por requisição | 113,75 ms | 488,53 ms | 93% | 184/198 (92,93%) |
| Dois servidores: L9 Q4_K_M mesclada, L2v-1 mesclada ociosa | 117,19 ms | 428,20 ms | 100% | 196/199 (98,49%) |

Os outros bins do ajuste de texto estão vazios nas duas curvas. O comparativo
mantém o segundo servidor carregado, sem enviar pedidos visuais durante o
teste textual. O perfil da L9 mesclada não vale para o servidor único.

No D4 com os modelos reais (**Tesla T4 ≠ GTX 1650 Super**, Chromium headless),
o rótulo «Gravar» foi desenhado no canvas, sem nome acessível. A confiança de
0,883 disparou a pergunta: recusar não alterou a página; aceitar mudou o status
para «Gravando» e verificou a pós-condição sem compilar skill. Com o alvo
presente na árvore (inclusive desabilitado), não houve inferência visual.

### Fluxo manual

Em Linux, por exemplo, no Kaggle com GPU e Internet ativadas, a partir desta branch do Flyboard:

```bash
python -m pip install -e '.[train]'
python -m playwright install --with-deps chromium
python -m train.fly_data --output data/fly --seed 42
python -m train.fly_sft --config configs/kaggle-0.8b.json --data data/fly/train.jsonl --output runs/fly-sft
```

Calibração e teste usam sementes próprias e os layouts/temas que não aparecem no treino.
Preserve os arquivos JSONL e imagens ao transferir os resultados. Gere as duas quantizações
com um checkout recente do llama.cpp com suporte a Qwen3.5, a `--no-mtp` e ao projetor:

```bash
git clone https://github.com/ggml-org/llama.cpp.git ../llama.cpp
cmake -S ../llama.cpp -B ../llama.cpp/build -DCMAKE_BUILD_TYPE=Release
cmake --build ../llama.cpp/build --config Release -j 4 --target llama-quantize
python -m pip install -r ../llama.cpp/requirements/requirements-convert_hf_to_gguf.txt
python -m export.gguf --adapter runs/fly-sft --output runs/fly-gguf --llama-cpp ../llama.cpp
```

## Precisa do Alex

Pré-requisitos: Python, Git, driver NVIDIA e acesso ao
[dataset privado L9](https://www.kaggle.com/datasets/alexdejesussantana/flyboard-l9-gguf).
A L9 Q4_K_M é o padrão para L2; Q5_K_M é apenas comparação. Rodar no PowerShell,
na raiz da branch do B3, com a CLI Kaggle autenticada:

```powershell
kaggle datasets download -d alexdejesussantana/flyboard-l9-gguf -p runs/fly-gguf --unzip
if ($LASTEXITCODE -ne 0) { throw "download da L9 falhou" }
py -3 -m venv .venv
if (Select-String -Path pyproject.toml -Pattern '^\s*runtime\s*=' -Quiet) {
    & .\.venv\Scripts\python.exe -m pip install -e '.[runtime]'
} else {
    & .\.venv\Scripts\python.exe -m pip install -e .
}
& .\.venv\Scripts\python.exe -m playwright install chromium
& .\.venv\Scripts\python.exe -m train.fly_data --output data/fly --count 0 --seed 42
$release = 'https://github.com/ggml-org/llama.cpp/releases/download/b13562'
New-Item -ItemType Directory -Force runs\llama | Out-Null
Invoke-WebRequest "$release/llama-b13562-bin-win-cuda-12.4-x64.zip" -OutFile runs\llama\server.zip
Invoke-WebRequest "$release/cudart-llama-bin-win-cuda-12.4-x64.zip" -OutFile runs\llama\cudart.zip
Expand-Archive runs\llama\server.zip runs\llama -Force
Expand-Archive runs\llama\cudart.zip runs\llama -Force
$server = (Get-ChildItem runs\llama -Recurse -Filter llama-server.exe | Select-Object -First 1).FullName
foreach ($q in 'Q4_K_M', 'Q5_K_M') {
    $proc = Start-Process -FilePath $server -ArgumentList @('-m', "runs/fly-gguf/flyboard-$q.gguf", '--mmproj', 'runs/fly-gguf/mmproj-flyboard-f16.gguf', '--host', '127.0.0.1', '--port', '8091', '--cors-origins', 'localhost', '--alias', 'holo', '--jinja', '-c', '2048', '-np', '1', '-ngl', '99') -PassThru
    try {
        $ready = $false
        for ($i = 0; $i -lt 120; $i++) {
            if ($proc.HasExited) { throw "llama-server encerrou para $q" }
            try { $ready = (Invoke-RestMethod http://127.0.0.1:8091/health -TimeoutSec 2).status -eq 'ok' } catch {}
            if ($ready) { break }
            Start-Sleep -Seconds 1
        }
        if (!$ready) { throw "llama-server não ficou pronto para $q" }
        & .\.venv\Scripts\python.exe -m eval.fly_benchmark --data data/fly --quantization $q --stt off --output "runs/fly-$q.json"
        if ($LASTEXITCODE -ne 0) { throw "benchmark falhou para $q" }
    } finally {
        if (!$proc.HasExited) { Stop-Process -Id $proc.Id }
    }
}
```

Enviar os dois JSONs e a linha de versão do servidor. Repetir com o STT da B2 ativo e processando
áudio durante o benchmark para verificar o **total** Holo + STT; no comando, substituir
`--stt off` por `--stt "motor/perfil B2 em uso"` e usar outro arquivo de saída.
O benchmark mede o caminho de inferência pela CPU de controle e GPU do servidor, não UIA nativo.

O relatório conta todas as respostas L2 (inclusive abstenções) para análise sintática e as
respostas de 1–4 passos esperados para a taxa de passagem. Um caso passa quando cada passo foi
verificado pelo executor e o estado final corresponde ao objetivo independente do DOM.
A digitação compara o valor final integral e considera falha quando não há proposta.
L2v mede acerto dentro da caixa visual; Writer usa a rubrica sintética de composição do PR #1.
Confiança é ajustada por faixas da média geométrica das probabilidades pré-amostragem
em `calibration.jsonl`, com curvas avaliadas em `test.jsonl`. Antes de ajustar, esse escore
é só um sinal bruto: a política o limita abaixo do limiar de edição da L2 e a localização recebe
confiança zero. O benchmark mede as propostas diretamente no executor, sem filtrar pela confiança
do roteador. O Writer só devolve um rascunho, sem confiança ou execução automática; o kernel
pede aprovação explícita antes de inserir.

Para repetir a referência **mesclada** da L9 em modo dedicado, use o
[perfil L9 Q4_K_M](../configs/holo-fly-l9-q4_k_m-calibration.json) somente com
esse GGUF. A montagem padrão já carrega o perfil separado do servidor único:

```python
from flyboard.models import HoloPolicy, load_calibrations

policy_cal, _ = load_calibrations("configs/holo-fly-l9-q4_k_m-calibration.json")
policy = HoloPolicy(client, calibration=policy_cal)
```

A L9 é o padrão para L2; a montagem habilita a L2v-2 conservadora quando
encontra os dois adaptadores com escalas globais zeradas.

Use somente com os GGUFs Q4_K_M e projetor F16 identificados pelos SHA-256 no arquivo;
o loader lê as taxas, mas não verifica quais pesos estão no servidor. Recalibre para outros
pesos ou quantizações. A L2v ficou superconfiante na faixa alta do teste L6 (66,7% de
confiança média versus 42,9% de acerto, 7 respostas); não trate esse perfil como validação
fora desse conjunto sintético.

### Regressões fixas da revisão L6

Com o mesmo llama-server, rode `python -m eval.fly_architect --output runs/architect.json`
para avaliar as formas de preenchimento, alvos ausentes e passos omitidos no formulário
`tests/pages/form.html`. O relatório separa a passagem do verificador, a presença
dos passos pedidos e o objetivo no DOM. Um alvo ausente só passa com abstenção ou
`not_found`, sem alterar o formulário. Esse teste não aplica o filtro de confiança
nem a seleção de alvos do B6.

Para visão, a suíte pontua acertos dentro do círculo e respostas `null` em alvos
presentes e ausentes. A meta é ≥ 80% de acerto em presentes e ≥ 90% de `null` em
ausentes. As cinco descrições presentes compartilham a mesma cena: esta é uma
regressão fixa, não evidência suficiente por si só para religar L2v no produto.

Para validar a gramática com o amostrador nativo (sem treinar): instale `llama-cpp-python` e
aponte `FLYBOARD_GRAMMAR_GGUF` ao GGUF
[`stories260K.gguf`](https://huggingface.co/ggml-org/models/resolve/main/tinyllamas/stories260K.gguf).
O teste verifica 200 sequências completas sob a GBNF nativa e o parser Fly, não a qualidade
do Holo. O benchmark contra o Holo real mede também respostas truncadas; o runtime as descarta.

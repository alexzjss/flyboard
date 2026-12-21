# B3 — Treino, exportação e benchmark Fly

O cliente roda só em loopback. Para ligar os modelos a uma plataforma `Platform`, use
`flyboard.models.holo_kernel(platform, io)`. O REPL da branch base não é alterado.
O método `PolicyModel.plan()` devolve apenas texto e confiança: o caminho completo usa
`HoloLayer`, que entrega as lacunas **e** os seus valores no `Proposal.env`. Nunca execute
programas produzidos pelo modelo sem o `Interpreter`. O modelo não emite `confirm`: a aprovação
de ações de risco é do executor e a de rascunhos é do kernel.

Para texto literal em comandos da L2, use aspas (`preencha Nome com “João”`) ou um trecho final
com dois-pontos (`digite: Coração 😀`). Para aspas internas ou quebras de linha serializadas,
use `(JSON):` antes da string JSON. A L2 mascara esses trechos antes de enviar o pedido e os copia
localmente na execução. Não envia captura para planejar; a L2v recebe uma imagem redimensionada
com as coordenadas em 0–1000 e converte o resultado para pixels do grafo.

## Treino (L6) e GGUF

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

Pré-requisitos: Python, Git e driver NVIDIA; colocar os arquivos exportados da L6 em
`runs/fly-gguf` na raiz do Flyboard: `flyboard-Q4_K_M.gguf`, `flyboard-Q5_K_M.gguf` e
`mmproj-flyboard-f16.gguf`. Rodar no PowerShell, na raiz da branch do B3:

```powershell
py -3 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -e .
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
    $proc = Start-Process -FilePath $server -ArgumentList @('-m', "runs/fly-gguf/flyboard-$q.gguf", '--mmproj', 'runs/fly-gguf/mmproj-flyboard-f16.gguf', '--host', '127.0.0.1', '--port', '8080', '--cors-origins', 'localhost', '--alias', 'holo', '--jinja', '-c', '2048', '-np', '1', '-ngl', '99') -PassThru
    try {
        $ready = $false
        for ($i = 0; $i -lt 120; $i++) {
            if ($proc.HasExited) { throw "llama-server encerrou para $q" }
            try { $ready = (Invoke-RestMethod http://127.0.0.1:8080/health -TimeoutSec 2).status -eq 'ok' } catch {}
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
é só um sinal bruto, não uma probabilidade de sucesso validada. Use `Calibration(tuple(...))`
com `L2_rates` e `L2v_rates` do relatório para reproduzir o ajuste em `holo_kernel`.

Para validar a gramática com o amostrador nativo (sem treinar): instale `llama-cpp-python` e
aponte `FLYBOARD_GRAMMAR_GGUF` ao GGUF
[`stories260K.gguf`](https://huggingface.co/ggml-org/models/resolve/main/tinyllamas/stories260K.gguf).
O teste verifica 200 sequências completas sob a GBNF nativa e o parser Fly, não a qualidade
do Holo. O benchmark contra o Holo real mede também respostas truncadas; o runtime as descarta.

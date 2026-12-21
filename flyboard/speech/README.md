# B2 — Fala local

`LocalSpeech` implementa `SpeechSource` com microfone mono de 16 kHz, push-to-talk e VAD
WebRTC. As teclas padrão são **F8** (ditado), **F9** (comando) e **F10** (composição).
Segure uma tecla, fale e solte. Uma segunda tecla pressionada durante a gravação não troca o modo.
As teclas não são bloqueadas no aplicativo em foco; o shell pode fornecer outras teclas via
`LocalSpeech(engine, keys={...})`. Fora do push-to-talk, os blocos do microfone são descartados.

As hipóteses parciais usam o áudio acumulado e saem com `final=False`; o kernel não as executa.
Após soltar a tecla, o resultado final usa todo o trecho com voz (mais margens), ou reaproveita a
última hipótese se os bytes de áudio forem idênticos. Um trecho sem voz não aciona o kernel.
O reconhecimento usa o idioma `pt` do Whisper. Não há API externa: faster-whisper carrega
arquivos locais; whisper.cpp roda num `whisper-server` persistente na interface de loopback.

`--spoken-punctuation` interpreta “vírgula” e “nova linha” no ditado; por padrão, essas palavras
continuam literais. Comandos e pedidos de composição não são reescritos.

## Uso

No checkout do repositório, instale os pacotes de fala separadamente do runtime:

```sh
python -m pip install -e . sounddevice pynput webrtcvad-wheels faster-whisper==1.2.1
python -m flyboard.speech --model /caminho/para/modelo-ctranslate2 --device cpu
```

Em Linux, `sounddevice` requer PortAudio e o backend padrão do `pynput` requer X11;
compilar a dependência `evdev` do `pynput` pode requerer os cabeçalhos Python. A instalação
do modelo é separada; a execução não baixa pesos. Para usar o outro motor, inicie o
`whisper-server` com `--host 127.0.0.1` e use `python -m flyboard.speech --cpp-port 8080`.
Não exponha o servidor na rede e não use `--convert`. O utilitário só imprime JSON;
para executar ditado no aplicativo, passe os resultados de `speech.utterances()` ao
`Kernel.handle` no shell (B5).

## Como medir

O manifesto `fixtures/coraa.tsv` fixa 50 gravações humanas PT-BR do split de teste do
[CORAA v1.1](https://huggingface.co/datasets/gabrielrstan/CORAA-v1.1), incluindo acentos,
nomes e números. Os WAVs não estão no Git: `prepare_corpus` extrai apenas as entradas
listadas e converte para PCM mono 16 kHz, sem cortar as frases (todas ≤ 5 s).
WER = soma das edições de palavras / total de palavras de referência, ignorando maiúsculas
e pontuação, mas preservando acentos e distinguindo algarismos de números por extenso.
Finais ausentes contam como deleções na WER e são contabilizados separadamente; o p50
é calculado sobre os finais emitidos. Uma execução de aquecimento não entra nas métricas.

`--realtime` entrega blocos de 20 ms no tempo original e mede liberação simulada →
`Utterance(final=True)`, incluindo eventual fila de STT, VAD e formatação. Sem essa opção,
o benchmark entrega o WAV em rajada e desliga as parciais, útil para comparar o custo da
finalização; não é medição de microfone, tecla física ou digitação. O servidor whisper.cpp usa
contexto acústico limitado à duração do áudio com folga, e ambos os motores usam busca gulosa.

### Comparativo em CPU

VM Ubuntu, Linux x86-64, Intel Xeon virtualizado (8 vCPUs), quatro threads por motor;
faster-whisper 1.2.1/CTranslate2 4.9.4 INT8 e whisper.cpp 1.8.2 Q8_0. Mesmas 50 gravações
CORAA e 453 palavras de referência, WAV em rajada sem parciais e modelos aquecidos.
As execuções tiveram sobreposição de carga na VM; os tempos são indicativos.

| Motor e modelo | WER | Finais ausentes | Soltura simulada → final (p50) |
|---|---:|---:|---:|
| faster-whisper small | 49,01% | 3/50 | 2.012,98 ms |
| faster-whisper turbo | 33,33% | 0/50 | 9.656,00 ms |
| whisper.cpp small | 124,94% | 0/50 | 1.054,05 ms |
| whisper.cpp turbo | 506,18% | 0/50 | 4.802,56 ms |

Para CPU, a escolha provisória para priorizar velocidade sem a WER observada no
whisper.cpp é **faster-whisper small**. O turbo do faster-whisper errou menos, mas foi
mais lento; a WER acima de 100% no whisper.cpp indica mais edições do que palavras de
referência. Na repetição com `--realtime` do faster-whisper small, na mesma VM com
quatro threads fixadas a quatro vCPUs e sem outro benchmark simultâneo, o p50 foi
**2.834,70 ms**, com WER de 47,68%, 17 parciais e 3 finais ausentes nas mesmas 50 frases.
Nenhuma configuração nesta VM atingiu a meta de 250 ms. O motor para GPU, o cumprimento
da meta e o uso de VRAM junto com o Holo ainda dependem da medição no Windows/GTX 1650 Super.

### Testes

As duas amostras WAV de teste no Git vêm do split `pt_br/test` do
[FLEURS](https://huggingface.co/datasets/google/fleurs) (Conneau et al., licença
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)):
`9106588849762065542.wav` (esqui) e `15540683980807855599.wav` (Luna), convertidas
para PCM16 sem edição da fala.

```sh
python -m pytest flyboard/speech tests/test_runtime_units.py tests/test_runtime_browser.py
ruff check flyboard/speech
```

O teste WAV com modelo real é habilitado por `FLYBOARD_TEST_TURBO` (pasta do modelo
`mobiuslabsgmbh/faster-whisper-large-v3-turbo`). Para testar a meta de latência, defina
`FLYBOARD_B2_CORPUS` e `FLYBOARD_B2_MODEL`, opcionalmente `FLYBOARD_B2_CPP_SERVER`
e `FLYBOARD_B2_DEVICE=cuda`, e execute
`python -m pytest flyboard/speech -m slow -k target_latency`.

## Precisa do Alex

**Windows x64 / PowerShell**, na raiz do checkout deste PR. Requer Python 3.11,
driver NVIDIA atualizado e Git. A GPU do faster-whisper requer bibliotecas CUDA
12/cuBLAS e cuDNN 9 no `PATH`, conforme as
[instruções upstream](https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1#gpu).

```powershell
py -3.11 -m venv .venv-b2
$PY = "$PWD\.venv-b2\Scripts\python.exe"
$HF = "$PWD\.venv-b2\Scripts\hf.exe"
& $PY -m pip install -e ".[test]" "faster-whisper==1.2.1" sounddevice pynput webrtcvad-wheels
New-Item -Force -ItemType Directory .b2 | Out-Null
curl.exe -fL "https://huggingface.co/datasets/gabrielrstan/CORAA-v1.1/resolve/719c91226a79f5f9a8984145f15f29626eabc29a/test.zip?download=true" -o .b2\test.zip
if ((Get-FileHash .b2\test.zip -Algorithm SHA256).Hash -ne "4dd6cb9e658c83e45496058dbae8f08ade55eafe1ae617094000f6ef042f7238") { throw "SHA-256 do CORAA incorreto" }
& $PY -m flyboard.speech.prepare_corpus .b2\test.zip .b2\corpus
& $HF download Systran/faster-whisper-small --revision 536b0662742c02347bc0e980a01041f333bce120 --local-dir .b2\fw-small
& $HF download mobiuslabsgmbh/faster-whisper-large-v3-turbo --revision 0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf --local-dir .b2\fw-turbo
& $HF download ggerganov/whisper.cpp ggml-small-q8_0.bin ggml-large-v3-turbo-q8_0.bin --revision 5359861c739e955e79d9a303bcbc70fb988958b1 --local-dir .b2
curl.exe -fL https://github.com/ggml-org/whisper.cpp/releases/download/v1.8.2/whisper-cublas-12.4.0-bin-x64.zip -o .b2\whisper.zip
Expand-Archive -Force .b2\whisper.zip .b2\whisper
$CPP = (Get-ChildItem .b2\whisper -Recurse -Filter whisper-server.exe | Select-Object -First 1).FullName
if (!$CPP) { throw "whisper-server.exe não encontrado no ZIP" }
```

Se as DLLs CUDA 12 ainda não estiverem no `PATH`, baixe as versões oficiais da NVIDIA
e adicione as pastas à sessão antes da medição:

```powershell
curl.exe -fL https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-12.4.5.8-archive.zip -o .b2\cublas.zip
curl.exe -fL https://developer.download.nvidia.com/compute/cudnn/redist/cudnn/windows-x86_64/cudnn-windows-x86_64-9.10.2.21_cuda12-archive.zip -o .b2\cudnn.zip
Expand-Archive -Force .b2\cublas.zip .b2\cublas
Expand-Archive -Force .b2\cudnn.zip .b2\cudnn
$BLAS = (Get-ChildItem .b2\cublas -Recurse -Filter cublas64_12.dll | Select-Object -First 1).DirectoryName
$DNN = (Get-ChildItem .b2\cudnn -Recurse -Filter cudnn64_9.dll | Select-Object -First 1).DirectoryName
if (!$BLAS -or !$DNN) { throw "DLLs CUDA não encontradas" }
$env:Path = "$BLAS;$DNN;$env:Path"
```

Deixe o Holo do B3 carregado na GPU e aqueça-o com a carga prevista para a demo antes
de medir. Mantenha a mesma carga nas rodadas CUDA. O benchmark amostra o uso total via
`nvidia-smi` a cada 200 ms, com baseline antes de carregar o STT. Se o pico incremental
passar de 1 GiB ou a combinação Holo + STT ultrapassar 3,5 GiB, use STT em CPU.
Cole as saídas, incluindo eventuais erros de carregamento CUDA:

```powershell
nvidia-smi
Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores
foreach ($device in @("cpu", "cuda")) {
    $VRAM = @()
    if ($device -eq "cuda") { $VRAM = @("--gpu-index", "0") }
    foreach ($model in @("fw-small", "fw-turbo")) {
        & $PY -m flyboard.speech.benchmark .b2\corpus --model ".b2\$model" --device $device --realtime @VRAM
    }
    foreach ($model in @("ggml-small-q8_0.bin", "ggml-large-v3-turbo-q8_0.bin")) {
        & $PY -m flyboard.speech.benchmark .b2\corpus --model ".b2\$model" --cpp-server $CPP --device $device --realtime @VRAM
    }
}
```

Para validar o microfone e as teclas físicas com faster-whisper em CPU, execute o comando
abaixo, segure cada tecla e dite uma frase curta, por exemplo “João comprou três pães”.
Confirme os modos do JSON, uma hipótese final ao soltar cada tecla e o campo `stt_ms`.
`Ctrl+C` encerra o teste. Repita com o motor/modelo vencedor para validar a configuração
da demo. Esse teste não escreve no aplicativo em foco; a integração com o Bloco de Notas
e Edge depende de B1/B5.

```powershell
$env:PYTHONUTF8 = "1"
& $PY -m flyboard.speech --model .b2\fw-small --device cpu
```

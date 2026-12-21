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

Dois manifestos fixam 50 gravações humanas PT-BR cada:

- `fixtures/coraa.tsv`: fala espontânea do teste do
  [CORAA v1.1](https://huggingface.co/datasets/gabrielrstan/CORAA-v1.1), incluindo
  acentos, nomes e números.
- `fixtures/common_voice_ptbr.tsv`: 45 frases lidas e 5 leituras de frases imperativas
  (aproximação de comandos curtos, não testes de execução). São gravações da variante
  `Portuguese (Brasil)` do teste do
  [Common Voice 13.0, no espelho lgris](https://huggingface.co/datasets/lgris/common_voice_13_0_pt_pseudo_labelled/tree/7b4e623aca631c292791d9a88cd9620ffc4288e4).
  A referência vem da coluna original `sentence`, não de pseudorrótulos. A preparação
  valida SHA-256, variante e texto por gravação.

Os WAVs não estão no Git: `prepare_corpus` extrai apenas as entradas listadas e converte
para PCM mono 16 kHz, sem cortar as frases (todas ≤ 5 s).
WER = soma das edições de palavras / total de palavras de referência, ignorando maiúsculas
e pontuação, mas preservando acentos e distinguindo algarismos de números por extenso.
Finais ausentes contam como deleções na WER e são contabilizados separadamente; p50 e p95
(posto mais próximo para p95) consideram só os finais emitidos. O aquecimento fica de
fora das métricas. Use `--details` para incluir referência, hipótese, edições e latência por WAV.

`--realtime` entrega blocos de 20 ms no tempo original e mede liberação simulada →
`Utterance(final=True)`, incluindo eventual fila de STT, VAD e formatação. Sem essa opção,
o benchmark entrega o WAV em rajada e desliga as parciais, útil para comparar o custo da
finalização; não é medição de microfone, tecla física ou digitação. Os dois Whisper usam
busca gulosa (beam 1). Com `--vosk --realtime`, o Vosk recebe áudio incrementalmente durante
o replay (VAD como filtro de emissão, sem recortar o áudio); o caminho é experimental,
exclusivo do benchmark, não da captura real.

### Por que o whisper.cpp ultrapassou 100%?

O servidor já recebia `language=pt` (o log mostrava `lang = pt`), sem prompt, com
`no_context=true` e `temperature=temperature_inc=0` (sem aumento de temperatura).
O WebRTC VAD já filtrava os trechos no cliente; no servidor, a supressão de branco era
ativa por padrão, com limiar de não-fala 0,6. O cliente lia `text` uma única vez;
as repetições estavam no próprio texto de inferência.

Um exemplo do CORAA, “um dos melhores restaurante de são paulo”, teve 166 edições
com o turbo Q8_0 e `audio_ctx=256` porque o servidor repetiu “Um dos melhores restaurantes
de São Paulo”. Na VM Linux da tabela, mantendo o mesmo WAV e aumentando `audio_ctx`
para 512, caiu para uma edição, com ou sem supressão de tokens não verbais. Só ativar
a supressão a 256 não resolveu. Ativar timestamps com o contexto antigo ajudou nessa
amostra, mas agravou outra (6 → 28 edições); usar o contexto completo também ajudou
algumas amostras, com custo alto em CPU. A correção eleva o piso do contexto para 512
e ativa `suppress_nst`; a supressão sozinha não explica a regressão. Na repetição em
rajada no CORAA, nas condições abaixo, o small caiu de 124,94% para 47,24% WER, e o
turbo de 506,18% para 118,76%. O turbo ainda repetiu texto: só duas gravações somaram
372 das 538 edições. Isso não descarta efeitos do áudio ou do VAD nas demais frases.

### Comparativo em CPU

VM Ubuntu x86-64, Intel Xeon virtualizado com 8 vCPUs; modelos aquecidos. Os motores
Whisper usaram quatro threads; o Vosk 0.3.45 usou um núcleo. Rajada desliga as parciais.
As rodadas tiveram sobreposição de carga; os tempos são indicativos. Cada corpus tem
50 gravações: 453 palavras no CORAA e 279 no Common Voice. As colunas de ambos seguem a
mesma ordem: **WER / soltura simulada → final p50 / p95 / finais ausentes (de 50)**.

| Motor / modelo (CPU) | Replay | CORAA (espontâneo) | Common Voice (lido) |
|---|---|---|---|
| faster-whisper tiny INT8 | Rajada | 131,13% / 403 ms / 467 ms / 0 | 53,76% / 480 ms / 603 ms / 0 |
| faster-whisper base INT8 | Rajada | 71,08% / 957 ms / 1.199 ms / 2 | 30,82% / 1.089 ms / 1.668 ms / 0 |
| faster-whisper small INT8 | Rajada | 47,68% / 2.434 ms / 3.258 ms / 3 | 13,62% / 2.157 ms / 2.438 ms / 0 |
| faster-whisper large-v3-turbo INT8 | Rajada | 32,45% / 9.450 ms / 10.884 ms / 0 | 4,66% / 9.088 ms / 10.359 ms / 0 |
| whisper.cpp small Q8_0 | Rajada | 47,24% / 1.490 ms / 3.071 ms / 0 | 17,20% / 1.303 ms / 1.539 ms / 0 |
| whisper.cpp small Q8_0 | Tempo real com parciais | 47,24% / 1.818 ms / 2.560 ms / 0 | 17,20% / 1.638 ms / 2.495 ms / 0 |
| whisper.cpp large-v3-turbo Q8_0 | Rajada | 118,76% / 5.745 ms / 9.247 ms / 0 | 93,19% / 5.857 ms / 7.289 ms / 0 |
| Vosk small-pt-0.3 | Rajada | 80,57% / 1.884 ms / 2.704 ms / 15 | 35,48% / 1.427 ms / 2.483 ms / 0 |
| Vosk small-pt-0.3 | Streaming em tempo real | 81,68% / 300 ms / 518 ms / 14 | 34,41% / 157 ms / 301 ms / 0 |

Versões: faster-whisper 1.2.1 / CTranslate2 4.9.4 e whisper.cpp 1.8.2. O
[Distil-Whisper large-v3](https://huggingface.co/distil-whisper/distil-large-v3) é
destinado ao inglês; não entra como candidato para PT-BR.

**CPU:** o padrão recomendado é **whisper.cpp small Q8_0**, com a correção acima:
em comparação com o faster-whisper small, teve menos finais ausentes e menor p50 em
rajada no CORAA; também melhora a relação entre latência e WER para frases lidas em
comparação com base e tiny. O faster-whisper turbo obteve a menor WER nos dois
conjuntos, mas o p50 acima de 9 s em rajada não serve ao modo interativo.
Em tempo real, o small Q8_0 emitiu 54 parciais no CORAA e 78 no Common Voice, mas
não chegou à meta de 250 ms p50 em nenhum dos dois.
O Vosk já decodifica enquanto a pessoa fala: no conjunto
lido ficou abaixo de 250 ms p50, mas errou cerca do dobro do small Q8_0 e, no CORAA,
perdeu 14 de 50 finais. Não recomendamos trocá-lo pelo Whisper como padrão geral.

**GTX 1650 Super (4 GB):** mantenha o Holo na GPU e comece com whisper.cpp small Q8_0
em CPU. Primeiro candidato a CUDA: o mesmo small Q8_0, para aproveitar o equilíbrio
medido em CPU sem começar pelo turbo, de pesos maiores. Só adote CUDA se a rodagem
com Holo confirmar ganho em tempo real, VRAM incremental ≤ 1 GiB e pico total ≤
3,5 GiB. A VM não tinha CUDA; VRAM, latência na 1650 Super e o aceite de 250 ms no
hardware alvo continuam sem validação.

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
& $PY -m pip install -e ".[test]" "faster-whisper==1.2.1" "vosk==0.3.45" "pyarrow==25.0.1" sounddevice pynput webrtcvad-wheels
New-Item -Force -ItemType Directory .b2 | Out-Null
curl.exe -fL "https://huggingface.co/datasets/gabrielrstan/CORAA-v1.1/resolve/719c91226a79f5f9a8984145f15f29626eabc29a/test.zip?download=true" -o .b2\test.zip
if ((Get-FileHash .b2\test.zip -Algorithm SHA256).Hash -ne "4dd6cb9e658c83e45496058dbae8f08ade55eafe1ae617094000f6ef042f7238") { throw "SHA-256 do CORAA incorreto" }
& $PY -m flyboard.speech.prepare_corpus .b2\test.zip .b2\corpus
curl.exe -fL "https://huggingface.co/datasets/lgris/common_voice_13_0_pt_pseudo_labelled/resolve/7b4e623aca631c292791d9a88cd9620ffc4288e4/pt/test-00000-of-00001.parquet?download=true" -o .b2\cv13-pt-test.parquet
if ((Get-FileHash .b2\cv13-pt-test.parquet -Algorithm SHA256).Hash -ne "1f1561b2e1d20bdfd5380aaa8b9625b99e349e3d29e176498b14639a11bcb4cb") { throw "SHA-256 do Common Voice incorreto" }
& $PY -m flyboard.speech.prepare_corpus --read .b2\cv13-pt-test.parquet .b2\read
& $HF download Systran/faster-whisper-tiny --revision d90ca5fe260221311c53c58e660288d3deb8d356 --local-dir .b2\fw-tiny
& $HF download Systran/faster-whisper-base --revision ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66 --local-dir .b2\fw-base
& $HF download Systran/faster-whisper-small --revision 536b0662742c02347bc0e980a01041f333bce120 --local-dir .b2\fw-small
& $HF download mobiuslabsgmbh/faster-whisper-large-v3-turbo --revision 0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf --local-dir .b2\fw-turbo
curl.exe -fL https://alphacephei.com/vosk/models/vosk-model-small-pt-0.3.zip -o .b2\vosk-pt.zip
if ((Get-FileHash .b2\vosk-pt.zip -Algorithm SHA256).Hash -ne "6e1ce909032e1afa7a88e68a3d628afff302bdf195befab308826c395e93b7") { throw "SHA-256 do Vosk incorreto" }
Expand-Archive -Force .b2\vosk-pt.zip .b2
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
foreach ($corpus in @(".b2\corpus", ".b2\read")) {
    & $PY -m flyboard.speech.benchmark $corpus --model .b2\vosk-model-small-pt-0.3 --vosk --threads 1 --realtime
    foreach ($device in @("cpu", "cuda")) {
        $VRAM = @()
        if ($device -eq "cuda") { $VRAM = @("--gpu-index", "0") }
        foreach ($model in @("fw-small", "fw-base", "fw-tiny", "fw-turbo")) {
            & $PY -m flyboard.speech.benchmark $corpus --model ".b2\$model" --device $device --realtime @VRAM
        }
        foreach ($model in @("ggml-small-q8_0.bin", "ggml-large-v3-turbo-q8_0.bin")) {
            & $PY -m flyboard.speech.benchmark $corpus --model ".b2\$model" --cpp-server $CPP --device $device --realtime @VRAM
        }
    }
}
```

Para validar o microfone e as teclas físicas com o candidato recomendado em CPU,
deixe o servidor rodando no primeiro terminal e execute o cliente em outro terminal
PowerShell, na raiz do mesmo checkout. Segure cada tecla e dite uma frase curta,
por exemplo “João comprou três pães”.
Confirme os modos do JSON, uma hipótese final ao soltar cada tecla e o campo `stt_ms`.
`Ctrl+C` encerra o teste. Repita com o motor/modelo vencedor para validar a configuração
da demo. Esse teste não escreve no aplicativo em foco; a integração com o Bloco de Notas
e Edge depende de B1/B5.

```powershell
# Terminal 1 (na sessão em que $CPP foi definido):
& $CPP -m "$PWD\.b2\ggml-small-q8_0.bin" --host 127.0.0.1 --port 8080 -l pt --no-gpu

# Terminal 2:
$env:PYTHONUTF8 = "1"
& .\.venv-b2\Scripts\python.exe -m flyboard.speech --cpp-port 8080
```

# B2 — Fala local

`LocalSpeech` implementa `SpeechSource` com microfone mono de 16 kHz, push-to-talk e VAD
WebRTC. O aplicativo é dono das teclas, definidas em `flyboard.config.SPEECH_HOTKEYS`:
**F8** (ditado), **F9** (comando), **F10** (composição). O app passa mudanças de estado
por modo a `capture.on_ptt(mode, pressed)`, onde `capture = PushToTalk()`, e monta
`LocalSpeech(engine, events=capture)`. O módulo de fala não tem gancho de teclado.
Uma segunda tecla não troca o modo da gravação ativa; fora do push-to-talk, os blocos
do microfone são descartados.

As hipóteses parciais usam o áudio acumulado e saem com `final=False`; o kernel não as executa.
Após soltar a tecla, o resultado final usa todo o trecho com voz (mais margens), ou reaproveita a
última hipótese se o áudio for idêntico ou se apenas silêncio digital (amostras zero)
tiver sido acrescentado. Um trecho sem voz não aciona o kernel.
O reconhecimento usa o idioma `pt` do Whisper. Não há API externa: faster-whisper carrega
arquivos locais; whisper.cpp roda num `whisper-server` persistente na interface de loopback.

`--spoken-punctuation` interpreta “vírgula” e “nova linha” no ditado; por padrão, essas palavras
continuam literais. Comandos e pedidos de composição não são reescritos.

## Uso

No checkout do repositório, instale os pacotes de fala separadamente do runtime:

```sh
python -m pip install -e ".[speech]"
python -m flyboard.speech tests/speech/fixtures/fleurs-esqui.wav --model /caminho/para/modelo-ctranslate2 --device cpu
```

Em Linux, a captura com `sounddevice` requer PortAudio. A instalação do modelo é
separada; a execução não baixa pesos. Para usar o outro motor, inicie o `whisper-server`
com `--host 127.0.0.1 --port 8092` e substitua `--model ... --device cpu` por
`--cpp-port` no comando. Não exponha o servidor na rede e não use `--convert`.
O diagnóstico reproduz um WAV e só imprime JSON; não usa as teclas nem o microfone.
O app é que encaminha `speech.utterances()` ao `Kernel.handle` no shell (B5).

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
Ao omitir `audio_ctx` nessas duas gravações (turbo Q8_0, mesmo WAV cortado pelo VAD,
quatro threads na mesma VM), as edições caíram de 166 para 6 e de 206 para 4. Isso
confirma que o contexto reduzido contribuiu para as repetições nesses casos, mas
não garante que o contexto completo evite repetições. No small com contexto
completo, um único clipe CORAA somou 220 das 424 edições.

### Comparativo em CPU

VM Ubuntu x86-64, Intel Xeon virtualizado com 8 vCPUs; modelos aquecidos. Os motores
Whisper usaram quatro threads; o Vosk 0.3.45 usou um núcleo. Rajada desliga as parciais.
As rodadas tiveram sobreposição de carga; os tempos são indicativos. Cada corpus tem
50 gravações: 453 palavras no CORAA e 279 no Common Voice. As colunas de ambos seguem a
mesma ordem: **WER / soltura simulada → final p50 / p95 / finais ausentes (de 50)**.

| Motor / modelo | Dispositivo | Replay | CORAA (espontâneo) | Common Voice (lido) |
|---|---|---|---|---|
| faster-whisper tiny INT8 | CPU | Rajada | 131,13% / 403 ms / 467 ms / 0 | 53,76% / 480 ms / 603 ms / 0 |
| faster-whisper base INT8 | CPU | Rajada | 71,08% / 957 ms / 1.199 ms / 2 | 30,82% / 1.089 ms / 1.668 ms / 0 |
| faster-whisper small INT8 | CPU | Rajada | 47,68% / 2.434 ms / 3.258 ms / 3 | 13,62% / 2.157 ms / 2.438 ms / 0 |
| faster-whisper large-v3-turbo INT8 | CPU | Rajada | 32,45% / 9.450 ms / 10.884 ms / 0 | 4,66% / 9.088 ms / 10.359 ms / 0 |
| whisper.cpp small Q8_0, contexto reduzido | CPU | Rajada | 47,24% / 1.490 ms / 3.071 ms / 0 | 17,20% / 1.303 ms / 1.539 ms / 0 |
| whisper.cpp small Q8_0, contexto reduzido | CPU | Tempo real com parciais | 47,24% / 1.818 ms / 2.560 ms / 0 | 17,20% / 1.638 ms / 2.495 ms / 0 |
| whisper.cpp small Q8_0, contexto completo | CPU | Rajada | 93,60% / 6.447 ms / 8.695 ms / 0 | 14,70% / 6.504 ms / 9.324 ms / 0 |
| whisper.cpp large-v3-turbo Q8_0, contexto reduzido | CPU | Rajada | 118,76% / 5.745 ms / 9.247 ms / 0 | 93,19% / 5.857 ms / 7.289 ms / 0 |
| whisper.cpp large-v3-turbo Q8_0, contexto completo | CPU | Rajada | 32,01% / 24.847 ms / 30.100 ms / 0 | 4,30% / 26.097 ms / 33.485 ms / 0 |
| Vosk small-pt-0.3 | CPU | Rajada | 80,57% / 1.884 ms / 2.704 ms / 15 | 35,48% / 1.427 ms / 2.483 ms / 0 |
| Vosk small-pt-0.3 | CPU | Streaming em tempo real | 81,68% / 300 ms / 518 ms / 14 | 34,41% / 157 ms / 301 ms / 0 |

As rodadas CPU e T4 com contexto completo usaram `--full-audio-ctx`: o benchmark
iniciou o servidor sem `--audio-ctx` e o cliente omitia `audio_ctx`, mantendo o
padrão do servidor (as 1.500 posições do encoder). A opção agora envia
`audio_ctx=0` explicitamente, inclusive no diagnóstico ao conectar a um servidor
iniciado com um limite menor. As rodadas CPU foram feitas em rajada
para comparar com as rodadas de contexto reduzido, com quatro vCPUs por processo
e sobreposição entre rodadas em conjuntos distintos de vCPUs.

Versões: faster-whisper 1.2.1 / CTranslate2 4.9.4 e whisper.cpp 1.8.2. O
[Distil-Whisper large-v3](https://huggingface.co/distil-whisper/distil-large-v3) é
destinado ao inglês; não entra como candidato para PT-BR.

Na gravação FLEURS “Pense na rota de esqui como uma rota de caminhada.”, o
faster-whisper small transcreveu “eles que” em vez de “de esqui” nas quatro
combinações de INT8/FP32 e beam 1/5. O turbo INT8 com beam 1 acertou a frase.
Teste direto do WAV, sem VAD, com idioma `pt`, temperatura 0, sem timestamps,
na mesma VM e com quatro threads; não é uma estimativa de WER.
O diagnóstico completo com whisper.cpp small Q8_0 em CPU no mesmo WAV também
produziu “eles que”. A recomendação de small prioriza latência, não ditado exato.

**Ablação do VAD:** no CORAA (50 WAVs, 453 palavras), o faster-whisper small INT8
com beam 1, aquecido em CPU na mesma VM com quatro threads, obteve:

| Entrada e caminho | WER | Finais ausentes |
|---|---:|---:|
| WAV inteiro, direto no motor | 50,11% | 3 |
| WAV com corte WebRTC VAD modo 2 e margem de 240 ms, direto no motor | 47,68% | 3 |
| Caminho completo `LocalSpeech` em rajada, sem parciais | 47,68% | 3 |

O VAD não descartou nenhum clipe por completo; os mesmos três WAVs ficaram sem
texto nas duas chamadas diretas, com ou sem corte. Nesta amostra, retirar o VAD
não recupera esses três finais e piora a WER agregada.

**CPU:** o padrão recomendado é **whisper.cpp small Q8_0**, com a correção acima:
em comparação com o faster-whisper small, teve menos finais ausentes e menor p50 em
rajada no CORAA; também melhora a relação entre latência e WER para frases lidas em
comparação com base e tiny. O turbo Q8_0 com contexto completo ficou com a menor WER
em CPU nos dois conjuntos, mas seu p50 de cerca de 25–26 s inviabiliza o uso interativo.
Para transcrição sem exigência interativa, faster-whisper turbo INT8 ficou a menos
de meio ponto percentual de WER nos dois conjuntos, com p50 de cerca de 9 s.
Mantenha o contexto reduzido no small: nesse modelo, o contexto completo piorou
o CORAA, além de multiplicar a latência nos dois conjuntos.
Em tempo real, o small Q8_0 emitiu 54 parciais no CORAA e 78 no Common Voice, mas
não chegou à meta de 250 ms p50 em nenhum dos dois.
O Vosk já decodifica enquanto a pessoa fala: no conjunto
lido ficou abaixo de 250 ms p50, mas errou cerca do dobro do small Q8_0 e, no CORAA,
perdeu 14 de 50 finais. Não recomendamos trocá-lo pelo Whisper como padrão geral.

**GTX 1650 Super (4 GB):** mantenha o Holo na GPU e o whisper.cpp small Q8_0 com
contexto reduzido na CPU. A T4 tem mais VRAM e Tensor Cores que a 1650 Super não
tem: mesmo com a mesma capacidade de computação CUDA 7.5, não extrapole a latência
nem o pico de memória. O primeiro candidato a testar em CUDA no PC é o mesmo small
Q8_0, ainda não medido em GPU. Só habilite CUDA se o teste local com Holo mostrar
ganho em tempo real, VRAM incremental ≤ 1 GiB e pico total ≤ 3,5 GiB. Latência e
VRAM com Holo no Windows continuam sem validação.

### Testes

As duas amostras WAV de teste no Git vêm do split `pt_br/test` do
[FLEURS](https://huggingface.co/datasets/google/fleurs) (Conneau et al., licença
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)):
`9106588849762065542.wav` (esqui) e `15540683980807855599.wav` (Luna), convertidas
para PCM16 sem edição da fala.

```sh
python -m pytest tests/speech tests/test_runtime_units.py tests/test_runtime_browser.py
ruff check flyboard/speech flyboard/config.py flyboard/kernel.py tests/speech
```

O teste WAV com modelo real é habilitado por `FLYBOARD_TEST_TURBO` (pasta do modelo
`mobiuslabsgmbh/faster-whisper-large-v3-turbo`). Para testar a meta de latência, defina
`FLYBOARD_B2_CORPUS` e `FLYBOARD_B2_MODEL`, opcionalmente `FLYBOARD_B2_CPP_SERVER`
e `FLYBOARD_B2_DEVICE=cuda`, e execute
`python -m pytest tests/speech -m slow -k target_latency`.

## Rodada CUDA em Linux (T4)

Kaggle Linux x86-64, Xeon de 4 vCPUs, uma Tesla T4 de 16 GB em uso (GPU 0 de uma
sessão com duas T4), driver 580.178.04. Replay em tempo real com parciais a partir
de 1.200 ms, quatro threads, modelos aquecidos, mesmos 50 WAVs por corpus e sem
Holo. A latência começa na soltura simulada e os percentis só incluem finais
emitidos. O benchmark amostrou o uso total da GPU via `nvidia-smi` a cada 200 ms:
**basal / pico total / incremento**, em MiB.

| Motor / modelo | Dispositivo | Corpus | WER | p50 / p95 | Finais ausentes | VRAM (MiB) |
|---|---|---|---:|---:|---:|---:|
| faster-whisper large-v3-turbo FP16 | T4 | CORAA | 31,57% | 340 / 626 ms | 0/50 | 0 / 1.943 / 1.943 |
| faster-whisper large-v3-turbo FP16 | T4 | Common Voice | 5,02% | 336 / 518 ms | 0/50 | 0 / 1.943 / 1.943 |
| faster-whisper large-v3-turbo INT8/FP16 | T4 | CORAA | 32,45% | 337 / 589 ms | 0/50 | 0 / 1.143 / 1.143 |
| faster-whisper large-v3-turbo INT8/FP16 | T4 | Common Voice | 5,02% | 327 / 484 ms | 0/50 | 0 / 1.143 / 1.143 |
| whisper.cpp large-v3-turbo Q8_0, contexto completo | T4 | CORAA | 30,91% | 251,23 / 416,84 ms | 0/50 | 0 / 1.271 / 1.271 |
| whisper.cpp large-v3-turbo Q8_0, contexto completo | T4 | Common Voice | 4,30% | 250,12 / 341,03 ms | 0/50 | 0 / 1.271 / 1.271 |

O whisper.cpp turbo com contexto completo foi o mais rápido e teve a menor WER
na T4, mas ficou acima de 250 ms p50 nos dois corpora, mesmo sem Holo. O
faster-whisper `int8_float16` economizou 800 MiB frente a `float16`;
**nenhuma das três configurações** ficou dentro do orçamento incremental de 1 GiB.
O whisper.cpp 1.8.2 usou o backend CUDA 0, compilado com CUDA 13.0 para a
arquitetura 7.5, sem VMM (`GGML_CUDA_NO_VMM=ON`).

No Kaggle, selecione GPU T4, ative Internet e mantenha o notebook privado. Na raiz
do checkout deste PR, com o toolkit CUDA, cuBLAS CUDA 12 e cuDNN 9 para o faster-whisper e
as dependências de fala e PyArrow disponíveis,
`python -m flyboard.speech.kaggle_cuda_bench` baixa os artefatos fixados, compila o
whisper.cpp 1.8.2 com CUDA e grava os JSONs, os logs e as versões em
`/kaggle/working/flyboard-b2-results`. A rodada usa apenas a GPU 0, mesmo quando o
Kaggle disponibiliza duas T4. Não carrega o Holo.
`--only faster-whisper` ou `--only whisper.cpp` repetem só um motor.

Na VM de benchmark, depois de confirmar que o driver NVIDIA e o toolkit CUDA 12
estão instalados (`nvidia-smi` e `nvcc`), rode na raiz do checkout. Os caminhos abaixo
reusam os modelos, corpora e a instalação de fala da rodada CPU. Use GPU 0, sem
outras cargas, ou registre explicitamente se o Holo estava rodando com a carga da
demo. Não trate VRAM/latência da T4 como medição da 1650 Super.

```bash
PY="$HOME/.flyboard-b2/bin/python"
WHISPER="$HOME/repos/whisper.cpp-b2"
OUT="$HOME/flyboard-b2-cuda"
mkdir -p "$OUT"
nvidia-smi -i 0 | tee "$OUT/hardware.txt"
nvcc --version | tee -a "$OUT/hardware.txt"
"$PY" -m pip install "nvidia-cublas-cu12" "nvidia-cudnn-cu12>=9,<10"
CUDA_LIBS=$("$PY" -c 'from pathlib import Path; import nvidia.cublas, nvidia.cudnn; print(":".join(str(Path(pkg.__path__[0]) / "lib") for pkg in (nvidia.cublas, nvidia.cudnn)))')
export LD_LIBRARY_PATH="$CUDA_LIBS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CUDA_VISIBLE_DEVICES=0
cmake -S "$WHISPER" -B "$WHISPER/build-cuda" -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=75 -DGGML_CUDA_NO_VMM=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$WHISPER/build-cuda" --config Release -j 4 --target whisper-server
CPP="$WHISPER/build-cuda/bin/whisper-server"

run_cuda() {
    local name=$1 corpus=$2
    shift 2
    "$PY" -m flyboard.speech.benchmark "$HOME/$corpus" --device cuda --gpu-index 0 \
        --realtime --threads 4 --details "$@" > "$OUT/$name-$corpus.json" \
        2> "$OUT/$name-$corpus.log" || printf 'Falha: %s %s (consulte o log)\n' "$name" "$corpus" >&2
}
for corpus in flyboard-b2-corpus flyboard-b2-read; do
    for precision in int8_float16 float16; do
        run_cuda "fw-turbo-$precision" "$corpus" --model "$HOME/flyboard-b2-models/fw-turbo" --compute-type "$precision"
    done
    run_cuda fw-small-int8_float16 "$corpus" --model "$HOME/flyboard-b2-models/fw-small" --compute-type int8_float16
    for model in small large-v3-turbo; do
        context=()
        if [[ $model == large-v3-turbo ]]; then context=(--full-audio-ctx); fi
        run_cuda "cpp-$model-q8_0" "$corpus" --cpp-server "$CPP" \
            --model "$HOME/flyboard-b2-cpp-models/ggml-$model-q8_0.bin" "${context[@]}"
    done
done
```

Confira nos logs que o whisper.cpp carregou o backend CUDA (não contabilize eventual
fallback para CPU como GPU). Em cada JSON registre WER, finais ausentes, p50/p95,
VRAM basal, pico total e pico incremental. O baseline precisa ser medido antes
de carregar o STT; para a decisão no PC do Alex, deixe o Holo carregado.
Se a porta padrão 8092 estiver ocupada, o benchmark espera até 5 s e então usa
uma porta livre. Use `--cpp-port 0` para escolher uma porta livre sem esperar, ou
informe uma porta fixa com `--cpp-port PORTA` para não usar outra automaticamente.

## Precisa do Alex

**Windows x64 / PowerShell**, na raiz do checkout deste PR. Requer Python 3.11,
driver NVIDIA atualizado e Git. A GPU do faster-whisper requer bibliotecas CUDA
12/cuBLAS e cuDNN 9 no `PATH`, conforme as
[instruções upstream](https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1#gpu).

```powershell
py -3.11 -m venv .venv-b2
$PY = "$PWD\.venv-b2\Scripts\python.exe"
$HF = "$PWD\.venv-b2\Scripts\hf.exe"
& $PY -m pip install -e ".[speech,test]" "vosk==0.3.45" "pyarrow==25.0.1"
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
        if ($device -eq "cuda") {
            & $PY -m flyboard.speech.benchmark $corpus --model .b2\fw-turbo --device cuda --compute-type float16 --realtime @VRAM
        }
        foreach ($model in @("ggml-small-q8_0.bin", "ggml-large-v3-turbo-q8_0.bin")) {
            $Context = @()
            if ($model -eq "ggml-large-v3-turbo-q8_0.bin") { $Context = @("--full-audio-ctx") }
            & $PY -m flyboard.speech.benchmark $corpus --model ".b2\$model" --cpp-server $CPP --device $device --realtime @VRAM @Context
        }
    }
}
```

Para diagnosticar STT em CPU, deixe o servidor rodando no primeiro terminal e execute
o cliente em outro PowerShell, na raiz do mesmo checkout. Verifique a transcrição e o
campo `stt_ms`. O teste de microfone e das teclas físicas deve ser feito no app
integrado (B5/B6), não neste utilitário.

```powershell
# Terminal 1 (na sessão em que $CPP foi definido):
& $CPP -m "$PWD\.b2\ggml-small-q8_0.bin" --host 127.0.0.1 --port 8092 -l pt --no-gpu

# Terminal 2:
$env:PYTHONUTF8 = "1"
& .\.venv-b2\Scripts\python.exe -m flyboard.speech tests\speech\fixtures\fleurs-esqui.wav --cpp-port
```

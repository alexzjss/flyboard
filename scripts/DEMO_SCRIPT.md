# Roteiro da demo Flyboard

## Reproduzir com dublês (Chromium/Playwright)

Na raiz do checkout, no PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe scripts/run_demo.py --platform browser --headed --record-video .flyboard\videos
.\.venv\Scripts\python.exe -m flyboard.bench --runs 5 --out .flyboard\benchmark.md
```

O vídeo WebM contém **só a página**, não a bandeja, o painel ou o áudio. Envio automático
nesta variante é resposta do dublê; o formulário é local e não faz envio pela rede.
O relatório mede o runtime com Chromium headless; o custo de modelo é simulado, não é uma
medição do Holo nem de Windows/UIA.

## Precisa do Alex — Windows nativo

Na branch com B1 integrado, em PowerShell, instale as integrações opcionais e rode o ensaio
nativo da página local (B2/B3 não são usados no ensaio):

```powershell
.\.venv\Scripts\python.exe -m pip install pynput pystray
.\.venv\Scripts\python.exe -m flyboard.app --platform windows
# Após verificar painel, bandeja e teclas no shell, saia pela bandeja e execute:
.\.venv\Scripts\python.exe scripts/run_demo.py --platform windows
```

Se solicitado no terminal, traga a janela do Edge com o título indicado para o
primeiro plano. O ensaio espera F6 (sim) ou F7 (não) em D2 e D3, sem tirar o foco do alvo.
No Edge via UIA, o D1 usa uma única linha: o controle do Edge não aceita as quebras
enviadas como texto Unicode. Teste as quebras no Bloco de Notas.
Pause interrompe a execução. No modo nativo, grave a tela inteira com
Ferramenta de Captura do Windows (`Win+Shift+R`, selecione a área, **Iniciar**);
salve como `.flyboard\videos\flyboard-windows.mp4`. Antes de gravar, use uma janela
de Edge limpa, sem outros controles vermelhos na área capturada: o dublê de D4
procura o vermelho do canvas do fixture, não entende outras telas.

Para a gravação final (B1, B2 e B3 integrados):

```powershell
.\.venv\Scripts\python.exe -m pip install sounddevice webrtcvad-wheels "faster-whisper==1.2.1"
.\.venv\Scripts\python.exe -m flyboard.app --platform windows --stt-model .b2\fw-tiny --llama-port 8091
```

Use a pasta local do modelo de STT no seu checkout e inicie o servidor local llama.cpp
com o Holo GGUF antes de abrir o shell. F10 é o push-to-talk de composição.

1. **D1 — Ditado.** Foque o Bloco de Notas e depois o campo **Mensagem** da página de teste.
   Segure F8; dite uma frase com acentos e solte. Mostre o texto final idêntico à
   transcrição nos dois alvos. Na prova de Unicode use também `Coração “aspas” — 東京 😀`.
   Anote soltura da tecla → texto verificado, com o método de medição.
2. **D2 — Formulário.** Na primeira execução, comece com biblioteca vazia e e-mail
   `joao@exemplo.com.br` pré-preenchido. Segure F9 e peça
   “Faça o cadastro de João Ávila, avance e envie”. Mostre que o envio não acontece enquanto
   o painel aguarda. Confirme com F6 sem tocar no foco do alvo. Verifique o status
   `Enviado: João Ávila <joao@exemplo.com.br>` e a prova de cada ação no diário.
3. **D3 — Reexecução.** Recarregue a página, pré-preencha o mesmo e-mail e repita o pedido.
   Confirme de novo. Mostre `L0`, nenhuma chamada de modelo e a razão entre as latências
   D2/D3 medidas no mesmo PC, separando o tempo de confirmação humana ao interpretar o resultado.
4. **D4 — Visão.** Recarregue a página e peça “clique em gravar”. Mostre o círculo sem nome
   acessível, o status `Gravando` e o diário (`L2v`, método `pixel`, `verified=true`).
   Use o Holo GGUF na gravação final; o ensaio de cor não é evidência dessa integração.

Anexe o MP4, o diário sem valores digitados e o relatório. Identifique backend, hardware,
modelos e como cada tempo foi obtido. Ainda não há gravação nem validação nativa neste ticket.

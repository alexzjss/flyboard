# Flyboard

**Um agente que usa o computador por você: fale ou digite o que quer, e o Flyboard vê a tela, clica e escreve.**
Ele roda 100% no seu PC, sem nuvem, sem conta e sem custo, e foi pensado para ser rápido em hardware comum (GPU de 4 GB).

> **Status: pré-release v0.1.0.** Os componentes estão integrados e testados em ambiente automatizado.
> A validação no Windows real ainda está em andamento. Veja [Limitações atuais](#limitações-atuais).

## O que ele faz

- **Comandos por voz ou texto, em português ou inglês:** "preencha Nome com Ana e E-mail com ana@exemplo.com e clique em Próximo".
- **Ditado exato:** escreve no campo em foco exatamente o que você falou, com acentos, aspas, emoji e quebras de linha.
- **Vê a tela:** usa a árvore de acessibilidade do Windows (UI Automation). Quando um controle não tem nome, usa a imagem.
- **Aprende com o uso:** um pedido que já deu certo vira habilidade. Na segunda vez ele roda sem chamar o modelo, muito mais rápido.
- **Seguro por padrão:**
  - pede confirmação antes de ações com efeito externo, como enviar ou comprar;
  - verifica o resultado de cada passo;
  - se não tem certeza, prefere não agir;
  - a tecla Pause interrompe na hora.

## Privacidade

Tudo roda localmente: o reconhecimento de voz (Whisper), o modelo de ação (Holo 3.1 0.8B via llama.cpp) e o controle da interface.
Os serviços escutam só em `127.0.0.1`. Nenhuma tela, áudio ou texto sai do seu computador.

## Requisitos

| | Mínimo testado/alvo |
|---|---|
| Sistema | Windows 10/11 (macOS com Apple Silicon planejado) |
| GPU | NVIDIA com 4 GB (ex.: GTX 1650 Super); também roda na CPU, mais devagar |
| Disco | ~2 GB para modelos |
| Software | nenhum além do Git: o instalador baixa Python, llama.cpp e modelos |

## Instalação (Windows)

No Prompt de Comando (cmd):

```bat
git clone https://github.com/alexzjss/flyboard.git
cd flyboard
scripts\install_windows.cmd
```

O instalador:
- prepara o Python;
- baixa o modelo Flyboard (~740 MB) e o reconhecimento de voz (~490 MB), conferindo o SHA-256 de cada arquivo;
- baixa o llama.cpp e as bibliotecas de voz para CUDA se detectar uma GPU NVIDIA;
- cria o atalho **Flyboard** na Área de Trabalho.

Para forçar CPU, use `scripts\install_windows.cmd -Cpu`. Os pesos de visão L2v‑2 estão no
[dataset privado do Kaggle](https://www.kaggle.com/datasets/alexdejesussantana/flyboard-l2v2-gguf).
Se a sua conta autenticada tem acesso a ele, use `scripts\install_windows.cmd -VisionFromKaggle`.

## Uso

Abra pelo atalho, ou rode `scripts\start_flyboard.cmd`. Isso sobe o modelo local de texto em
`127.0.0.1:8091` e, se os pesos estiverem instalados, o de visão em `127.0.0.1:8093`.
Ao sair, os servidores são encerrados. Se faltar VRAM, use `scripts\start_flyboard.cmd -VisionCpu`.

Ele fica na bandeja do sistema, com um painel discreto que mostra o que está fazendo.

| Tecla | Ação |
|---|---|
| Segurar **F8** | Ditado: escreve o que você fala no campo em foco |
| Segurar **F9** | Comando: "preencha…", "marque…", "clique em…" |
| Segurar **F10** | Composição: redigir um texto curto |
| **F11** | Silencia ou retoma a escuta contínua |
| **F6** / **F7** | Confirmar / recusar uma ação sensível |
| **Pause** | Parar imediatamente |

Sem microfone, use o modo console: rode `scripts\start_flyboard.cmd -NoGui` e digite os pedidos.

### Comandos de sistema (Windows)

Com o microfone disponível, a escuta contínua começa ao iniciar o Flyboard. Não é preciso começar os comandos com “Flyboard”, nem para ditar texto com um comando como “digite olá”. Ações de risco, como fechar uma janela, continuam pedindo confirmação. Diga “silêncio” ou “volta” para alternar por voz; “Flyboard, silêncio” e “Flyboard, volta” também funcionam. Silenciado, o Flyboard ainda processa áudio localmente para reconhecer a reativação, mas ignora outros comandos contínuos. F8–F10 continuam disponíveis.

O modo experimental de navegação em várias etapas usa F9 ou o console, sem palavra de ativação. Na escuta contínua, o roteamento permanece limitado a skills, regras e propostas calibradas do modelo.

- **Abas e janelas:** “mude para a aba X”, “próxima aba”, “vá para a janela Y” ou “feche a janela Y”. Fechar abas e janelas exige confirmação. Ações em abas dependem dos controles de acessibilidade do aplicativo; em navegadores conhecidos, a troca pode usar atalhos quando não há abas expostas.
- **Navegador e apps:** “pesquise X” com o navegador em foco, “abra o site example.org” ou “procure o app Spotify”. Fora do catálogo, a busca abre o Iniciar sem executar resultados automaticamente.

- **Áudio:** “ajuste o volume para 35%”, “silencie o som”, “pause a música” ou “próxima faixa”. As teclas de mídia controlam a sessão que o Windows seleciona, não necessariamente o Spotify.
- **Apps e busca:** “abra o Spotify”, “foque o Explorador de Arquivos” ou “pesquise por Calculadora”. A busca do Iniciar não executa resultados. O catálogo inclui Edge, Chrome, Firefox, Brave, Spotify, Explorador e Bloco de Notas; controle dentro de um app depende do que ele expõe via UI Automation.
- **Configurações e rede:** “abra as Configurações de Wi-Fi”, “ligue o Wi-Fi”, “conecte à rede Minha Rede” (perfil Wi-Fi já salvo) ou “desligue o modo avião”. Desligar o Wi-Fi, conectar a outra rede e mudar o modo avião exigem confirmação. Algumas operações dependem das permissões e dos controles expostos pela versão do Windows.

Sem acesso ao rádio Wi-Fi, o Flyboard tenta abrir a página correspondente sem afirmar que alterou o rádio. Se não puder confirmar o efeito solicitado, informa **comando enviado, não verificado**. Os comandos de sistema não precisam do modelo nem aceitam comandos de shell.

## Como funciona

Cada pedido passa por camadas, da mais rápida para a mais cara:

1. **L0, habilidades:** repete um pedido já aprendido, sem chamar o modelo.
2. **L1, regras:** pedidos comuns, como clicar, preencher e marcar, resolvidos em menos de 1 ms.
3. **L2, modelo de texto:** o Holo 3.1 0.8B transforma o pedido num pequeno programa verificável, de até 4 passos.
4. **L2v, visão:** localiza na imagem um controle sem nome acessível.

O executor tenta conferir o efeito de cada ação. No ditado, o texto digitado é copiado do pedido; a composição é um fluxo separado.
Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Desempenho medido

| Medida | Valor | Onde |
|---|---|---|
| Modelo de texto (L2), p50 | ~100 ms | GPU Tesla T4, llama.cpp CUDA, Q4_K_M |
| Visão (L2v), p50 | ~260 ms | mesma T4 |
| VRAM do modelo | ~1,1 GB | mesma T4 |
| Programas de 1–4 passos corretos | 98,5% | benchmark sintético, CPU |
| Texto digitado exato | 100% | benchmark sintético, CPU |

A T4 não é a GTX 1650 Super; as medições no PC-alvo estão pendentes.

## Limitações atuais

- **Windows real:** a validação está em andamento. Os testes automatizados rodam no navegador (Chromium).
- **Visão (L2v):** exige os pesos L2v‑2 e um servidor de visão ativo; sem eles, o texto continua funcionando.
- **macOS:** planejado.

## Desenvolvimento

```bash
python -m pip install -e '.[runtime,test]'
python -m playwright install chromium
python -m pytest -q --ignore=tests/test_training.py
ruff check .
```

- [docs/TRAINING.md](docs/TRAINING.md): como o modelo é treinado e exportado.
- [eval/README-Fly.md](eval/README-Fly.md): benchmarks.
- [scripts/DEMO_SCRIPT.md](scripts/DEMO_SCRIPT.md): roteiro de demonstração.

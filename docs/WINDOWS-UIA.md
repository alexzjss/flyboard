# Validação do backend Windows UIA

## Precisa do Alex

No PowerShell sem privilégios de administrador, na pasta do repositório:

```powershell
git fetch origin devin/1797836678-b1-windows-uia
git switch --detach FETCH_HEAD
py -3 -m venv .venv-b1
.\.venv-b1\Scripts\python.exe -m pip install -e '.[windows,test]'
.\.venv-b1\Scripts\python.exe -m pytest tests/contract --platform=windows -q -rs -s
```

Não mova o mouse durante os testes automatizados. Quando solicitado, pressione
**Pause** sem mover o mouse; no prompt seguinte, mova o mouse físico. Envie a
saída completa, incluindo a mediana do snapshot incremental e as latências do
kill switch. O teste de latência do snapshot mede mudanças no valor de um campo
no Edge com acessibilidade forçada; não mede inserções de nós.

Para inspecionar uma janela com o doctor, execute:

```powershell
Start-Process notepad.exe
Start-Sleep -Seconds 5
.\.venv-b1\Scripts\python.exe -m flyboard --doctor --platform windows
```

Durante os cinco segundos, clique no editor do Bloco de Notas. Repita com o
Edge aberto normalmente, sem `--force-renderer-accessibility`, para conferir
se os nós e o foco da página aparecem. Rode também o contrato com escala de
125% e 150% para conferir a captura e o clique nas mesmas coordenadas.

Ainda falta verificar a quebra de linha em um editor nativo e em um
`<textarea>` do Edge. A digitação envia a quebra como texto Unicode, nunca
como um atalho Return. O REPL de texto não transfere o foco do terminal para
outro app; o doctor inspeciona a janela que estiver em primeiro plano.

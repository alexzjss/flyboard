$ErrorActionPreference = 'Stop'

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $repoRoot

function Test-PythonCommand {
    param(
        [string]$Exe,
        [string[]]$Arguments = @()
    )
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) {
        return $false
    }
    try {
        & $Exe @Arguments -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" *> $null
    } catch {
        return $false
    }
    return $LASTEXITCODE -eq 0
}

function Select-Python {
    $candidates = @(
        @{ Exe = 'py'; Arguments = @('-3.12') },
        @{ Exe = 'py'; Arguments = @('-3') },
        @{ Exe = 'python'; Arguments = @() }
    )
    foreach ($candidate in $candidates) {
        if (Test-PythonCommand -Exe $candidate.Exe -Arguments $candidate.Arguments) {
            return $candidate
        }
    }
    return $null
}

$python = Select-Python
if (-not $python) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw 'Python 3.10+ não encontrado e winget não está disponível. Instale Python 3.12 de https://www.python.org/downloads/windows/ e rode este script de novo.'
    }
    Write-Host 'Python 3.10+ não encontrado; instalando Python 3.12 com winget...'
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $python = Select-Python
    if (-not $python) {
        throw 'Python foi instalado, mas não apareceu nesta sessão. Feche e abra o PowerShell e rode este script de novo.'
    }
}

Write-Host 'Criando/atualizando .venv e instalando dependências de runtime...'
& $python.Exe @($python.Arguments) -m venv .venv
$venvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -e '.[runtime,test]'
& $venvPython -m playwright install chromium

Write-Host 'Verificando o backend browser (o backend Windows UIA é o ticket B1)...'
& $venvPython -m flyboard --platform browser --url tests/pages/form.html --doctor
if ($LASTEXITCODE -ne 0) {
    throw 'python -m flyboard --doctor falhou'
}

Write-Host ''
Write-Host 'Setup concluído. Para o REPL no navegador:'
Write-Host '  .\.venv\Scripts\python.exe -m flyboard --platform browser --url tests/pages/form.html'
Write-Host 'Quando o ticket B1 implementar o UIA, o comando de verificação será:'
Write-Host '  .\.venv\Scripts\python.exe -m flyboard --doctor --platform windows'

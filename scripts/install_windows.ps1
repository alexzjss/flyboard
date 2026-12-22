# One-command Flyboard install for Windows: Python env, app extras, models, llama.cpp and a desktop shortcut.
#   powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1 [-Cpu]
param([switch]$Cpu, [switch]$VisionFromKaggle)
$ErrorActionPreference = 'Stop'
$repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $repoRoot

& (Join-Path $PSScriptRoot 'setup_windows.ps1')
$py = Join-Path $repoRoot '.venv\Scripts\python.exe'

Write-Host 'Instalando os componentes do aplicativo (Windows, voz, bandeja)...'
& $py -m pip install -e '.[runtime,windows,speech,app]'
if ($LASTEXITCODE -ne 0) { throw 'pip install falhou' }

$useCpu = $Cpu -or -not (Get-CimInstance Win32_VideoController | Where-Object { $_.PNPDeviceID -like 'PCI\VEN_10DE*' })
if (-not $useCpu) {
    Write-Host 'Instalando as bibliotecas NVIDIA para reconhecimento de voz...'
    & $py -m pip install nvidia-cublas-cu12 'nvidia-cudnn-cu12==9.*'
    if ($LASTEXITCODE -ne 0) { throw 'pip install das DLLs NVIDIA falhou' }
    $site = & $py -c "import sysconfig; print(sysconfig.get_path('platlib'))"
    if ($LASTEXITCODE -ne 0) { throw 'Não foi possível localizar site-packages' }
    foreach ($library in @('cublas', 'cudnn')) {
        Copy-Item (Join-Path $site "nvidia\$library\bin\*.dll") (Join-Path $site 'ctranslate2') -Force
    }
}

Write-Host 'Baixando os modelos (modelo Flyboard L9 e reconhecimento de voz)...'
if ($VisionFromKaggle) {
    & $py -m pip install kaggle
    if ($LASTEXITCODE -ne 0) { throw 'pip install kaggle falhou' }
    & $py scripts\fetch_models.py --vision-from-kaggle
} else {
    & $py scripts\fetch_models.py
}
if ($LASTEXITCODE -ne 0) { throw 'download dos modelos falhou' }

$release = 'https://github.com/ggml-org/llama.cpp/releases/download/b13562'
if ($useCpu) {
    $archives = @(@{ Name = 'llama-b13562-bin-win-cpu-x64.zip'; Sha = 'a03ed59b3e26e7ccfa9caf438aafa84d52c50ba9eb21180c94729c7ef67d3ac4' })
} else {
    $archives = @(
        @{ Name = 'llama-b13562-bin-win-cuda-12.4-x64.zip'; Sha = '6d68dbb3f8d6600a709170290e8285e2839ef302dc073fcd7f8602b35e0d0878' },
        @{ Name = 'cudart-llama-bin-win-cuda-12.4-x64.zip'; Sha = '8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6' }
    )
}
$tools = Join-Path $repoRoot 'tools\llama'
New-Item -ItemType Directory -Force $tools | Out-Null
foreach ($archive in $archives) {
    $zip = Join-Path $tools $archive.Name
    if (-not (Test-Path $zip) -or (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne $archive.Sha) {
        Write-Host "Baixando $($archive.Name)..."
        $partial = "$zip.part"
        if (-not (Test-Path $partial) -or (Get-FileHash $partial -Algorithm SHA256).Hash.ToLower() -ne $archive.Sha) {
            & curl.exe --fail -L -C - --retry 3 --output $partial "$release/$($archive.Name)"
            if ($LASTEXITCODE -ne 0) { throw "Download interrompido: $($archive.Name). Rode o instalador para retomar." }
        }
        if ((Get-FileHash $partial -Algorithm SHA256).Hash.ToLower() -ne $archive.Sha) {
            Remove-Item $partial
            throw "SHA-256 inválido em $($archive.Name)"
        }
        Move-Item $partial $zip -Force
    }
    Expand-Archive $zip $tools -Force
}
$backend = if ($useCpu) { 'cpu' } else { 'cuda' }
Set-Content -Path (Join-Path $tools 'backend.txt') -Value $backend

$shortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Flyboard.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($shortcut)
$link.TargetPath = 'powershell.exe'
$link.Arguments = "-ExecutionPolicy Bypass -WindowStyle Minimized -File `"$(Join-Path $repoRoot 'scripts\start_flyboard.ps1')`""
$link.WorkingDirectory = "$repoRoot"
$link.Save()

Write-Host "Pronto. Abra o Flyboard pelo atalho na Área de Trabalho ou rode scripts\start_flyboard.cmd."

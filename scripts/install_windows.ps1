# One-command Flyboard install for Windows: Python env, app extras, models, llama.cpp and a desktop shortcut.
#   powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1 [-Cpu]
param([switch]$Cpu)
$ErrorActionPreference = 'Stop'
$repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $repoRoot

& (Join-Path $PSScriptRoot 'setup_windows.ps1')
$py = Join-Path $repoRoot '.venv\Scripts\python.exe'

Write-Host 'Instalando os componentes do aplicativo (Windows, voz, bandeja)...'
& $py -m pip install -e '.[runtime,windows,speech,app]'
if ($LASTEXITCODE -ne 0) { throw 'pip install falhou' }

Write-Host 'Baixando os modelos (modelo Flyboard L9 e reconhecimento de voz)...'
& $py scripts\fetch_models.py
if ($LASTEXITCODE -ne 0) { throw 'download dos modelos falhou' }

$release = 'https://github.com/ggml-org/llama.cpp/releases/download/b13562'
if ($Cpu) {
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
        Invoke-WebRequest "$release/$($archive.Name)" -OutFile $zip
        if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne $archive.Sha) {
            Remove-Item $zip
            throw "SHA-256 inválido em $($archive.Name)"
        }
    }
    Expand-Archive $zip $tools -Force
}
$backend = if ($Cpu) { 'cpu' } else { 'cuda' }
Set-Content -Path (Join-Path $tools 'backend.txt') -Value $backend

$shortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Flyboard.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($shortcut)
$link.TargetPath = 'powershell.exe'
$link.Arguments = "-ExecutionPolicy Bypass -WindowStyle Minimized -File `"$(Join-Path $repoRoot 'scripts\start_flyboard.ps1')`""
$link.WorkingDirectory = "$repoRoot"
$link.Save()

Write-Host "Pronto. Abra o Flyboard pelo atalho na Área de Trabalho ou rode scripts\start_flyboard.ps1."

# Starts the local model server (127.0.0.1:8091) and the Flyboard app; stops the server when the app exits.
param([switch]$NoGui)
$ErrorActionPreference = 'Stop'
$repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $repoRoot

$py = Join-Path $repoRoot '.venv\Scripts\python.exe'
$tools = Join-Path $repoRoot 'tools\llama'
$server = Get-ChildItem $tools -Recurse -Filter llama-server.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $server -or -not (Test-Path $py)) { throw 'Flyboard não está instalado. Rode scripts\install_windows.ps1.' }
$model = 'models\flyboard\flyboard-l9-Q4_K_M.gguf'
$mmproj = 'models\flyboard\flyboard-l9-mmproj-f16.gguf'
$stt = 'models\stt\faster-whisper-small'
$gpu = (Get-Content (Join-Path $tools 'backend.txt') -ErrorAction SilentlyContinue) -ne 'cpu'

$serverArgs = @('-m', $model, '--mmproj', $mmproj, '--host', '127.0.0.1', '--port', '8091',
                '--alias', 'holo', '--jinja', '-c', '2048', '-np', '1', '-ngl', $(if ($gpu) { '99' } else { '0' }))
New-Item -ItemType Directory -Force '.flyboard' | Out-Null
$proc = Start-Process -FilePath $server.FullName -ArgumentList $serverArgs -WindowStyle Hidden -PassThru `
    -RedirectStandardError '.flyboard\llama-server.log'
try {
    $ready = $false
    for ($i = 0; $i -lt 120 -and -not $ready; $i++) {
        if ($proc.HasExited) { throw 'O servidor do modelo encerrou; veja .flyboard\llama-server.log' }
        try { $ready = (Invoke-RestMethod http://127.0.0.1:8091/health -TimeoutSec 2).status -eq 'ok' } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $ready) { throw 'O servidor do modelo não ficou pronto em 2 minutos.' }
    $appArgs = @('-m', 'flyboard.app', '--platform', 'windows', '--stt-model', $stt,
                 '--stt-device', $(if ($gpu) { 'cuda' } else { 'cpu' }))
    if ($NoGui) { $appArgs += '--no-gui' }
    & $py @appArgs
} finally {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id }
}

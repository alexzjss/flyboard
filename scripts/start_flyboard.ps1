# Starts the local model servers and Flyboard, then stops only the servers it started.
param([switch]$NoGui, [switch]$VisionCpu)
$ErrorActionPreference = 'Stop'
$repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Set-Location $repoRoot

$py = Join-Path $repoRoot '.venv\Scripts\python.exe'
$tools = Join-Path $repoRoot 'tools\llama'
$server = Get-ChildItem $tools -Recurse -Filter llama-server.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $server -or -not (Test-Path $py)) { throw 'Flyboard não está instalado. Rode scripts\install_windows.cmd.' }
$model = 'models\flyboard\flyboard-l9-Q4_K_M.gguf'
$vision = 'models\flyboard\flyboard-l2v2-Q4_K_M.gguf'
$mmproj = 'models\flyboard\flyboard-l2v2-mmproj-f16.gguf'
$stt = 'models\stt\faster-whisper-small'
$gpu = (Get-Content (Join-Path $tools 'backend.txt') -ErrorAction SilentlyContinue) -ne 'cpu'

function Start-ModelServer($Port, $ModelPath, $Projector, $UseGpu) {
    $modelArgs = @('-m', $ModelPath, '--host', '127.0.0.1', '--port', "$Port",
                   '--alias', 'holo', '--jinja', '-c', '2048', '-np', '1', '-ngl', $(if ($UseGpu) { '99' } else { '0' }))
    if ($Projector) {
        $modelArgs += @('--mmproj', $Projector)
        if (-not $UseGpu) { $modelArgs += '--no-mmproj-offload' }
    }
    Start-Process -FilePath $server.FullName -ArgumentList $modelArgs -WindowStyle Hidden -PassThru `
        -RedirectStandardError ".flyboard\llama-server-$Port.log"
}

function Wait-ModelServer($Process, $Port) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt 120 -and -not $Process.HasExited) {
        try {
            if ((Invoke-RestMethod "http://127.0.0.1:${Port}/health" -TimeoutSec 2).status -eq 'ok') { return $true }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    return $false
}

New-Item -ItemType Directory -Force '.flyboard' | Out-Null
$processes = @{}
try {
    $processes[8091] = Start-ModelServer 8091 $model $null $gpu
    if (-not (Wait-ModelServer $processes[8091] 8091)) {
        throw 'O servidor de texto não ficou pronto; veja .flyboard\llama-server-8091.log'
    }
    if ((Test-Path $vision -PathType Leaf) -and (Test-Path $mmproj -PathType Leaf)) {
        $processes[8093] = Start-ModelServer 8093 $vision $mmproj ($gpu -and -not $VisionCpu)
        if (-not (Wait-ModelServer $processes[8093] 8093)) {
            if (-not $processes[8093].HasExited) { Stop-Process -Id $processes[8093].Id }
            Write-Warning 'Visão indisponível; veja .flyboard\llama-server-8093.log. Se faltar VRAM, tente -VisionCpu.'
        }
    } else {
        Write-Warning 'Visão indisponível. Com acesso ao dataset privado, rode scripts\install_windows.cmd -VisionFromKaggle.'
    }
    $appArgs = @('-m', 'flyboard.app', '--platform', 'windows', '--stt-model', $stt,
                 '--stt-device', $(if ($gpu) { 'cuda' } else { 'cpu' }))
    if ($NoGui) { $appArgs += '--no-gui' }
    & $py @appArgs
} finally {
    foreach ($proc in $processes.Values) {
        if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -ErrorAction SilentlyContinue }
    }
}

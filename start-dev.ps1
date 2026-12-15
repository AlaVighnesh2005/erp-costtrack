param([switch]$BackendOnly)

$ErrorActionPreference = 'Stop'
$projectPath = $PSScriptRoot
$pythonPath = Join-Path $projectPath '.venv\Scripts\python.exe'
$frontendPath = Join-Path $projectPath 'frontend'
$logPath = Join-Path $projectPath '.local\logs'
$configUrl = 'http://127.0.0.1:8001/api/auth/oracle-sso/config'

function Test-BackendReady {
    try {
        $config = Invoke-RestMethod -Uri $configUrl -TimeoutSec 2
        return $config.password -is [bool] -and $config.oracle_sso -is [bool]
    } catch {
        return $false
    }
}

if (!(Test-BackendReady)) {
    if (!(Test-Path -LiteralPath $pythonPath)) { throw 'The project Python environment is missing.' }
    if (!$env:DATABASE_URL -and !(Test-Path (Join-Path $projectPath 'backend\.env')) -and
        !(Test-Path (Join-Path $projectPath 'backend\.env.local'))) {
        throw 'Configure DATABASE_URL and AUTH_MASTER_KEY in backend/.env.local before starting CostBridge.'
    }
    New-Item -ItemType Directory -Path $logPath -Force | Out-Null
    $backend = Start-Process -FilePath $pythonPath -WorkingDirectory $projectPath -WindowStyle Hidden -PassThru `
        -ArgumentList '-m', 'uvicorn', 'backend.server:app', '--host', '127.0.0.1', '--port', '8001', '--reload', '--reload-dir', 'backend' `
        -RedirectStandardOutput (Join-Path $logPath 'dev-backend.out.log') `
        -RedirectStandardError (Join-Path $logPath 'dev-backend.err.log')

    $ready = $false
    for ($attempt = 0; $attempt -lt 45; $attempt++) {
        if ($backend.HasExited) { break }
        if (Test-BackendReady) {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (!$ready) {
        if (!$backend.HasExited) { taskkill.exe /PID $backend.Id /T /F | Out-Null }
        throw "The CostBridge backend could not start. See $logPath\dev-backend.err.log."
    }
}

Write-Host 'CostBridge backend is ready at http://127.0.0.1:8001.'
if ($BackendOnly) { return }

$env:REACT_APP_BACKEND_URL = 'http://127.0.0.1:8001'
$env:HOST = '127.0.0.1'
$env:PORT = '3000'
$env:BROWSER = 'none'
Write-Host 'Starting the frontend at http://localhost:3000.'
Push-Location $frontendPath
try {
    npm.cmd start
} finally {
    Pop-Location
}

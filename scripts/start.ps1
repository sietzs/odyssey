# Odyssey launcher for the distribution zip. Requires Docker Desktop (Linux containers).
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example. Edit AGENT_WORKSPACE_ROOT and the model settings, then run this script again."
    notepad .env
    exit 0
}

docker compose up -d --build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Waiting for http://localhost:6868 ..."
for ($i = 0; $i -lt 60; $i++) {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:6868/api/v1/health" -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -eq 200) { Start-Process "http://localhost:6868"; exit 0 }
    } catch {}
    Start-Sleep -Seconds 2
}
Write-Host "Frontend did not become healthy. Check: docker compose logs --tail 100"
exit 1

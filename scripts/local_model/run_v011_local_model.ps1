<#
.SYNOPSIS
  OpenSmith v0.1.1 local-model verification wrapper.

.DESCRIPTION
  Runs the complete local-model test sequence from the repository root:
    1) offline provider / fault-injection / pricing tests (no network, no DB)
    2) backend/tests/test_local_pricing.py on the dedicated test DB opensmith_test_local
    3) live E2E: real Ollama (qwen2.5:7b / llama3.1:8b) -> OpenSmith 0.1.1 -> PostgreSQL -> read API -> Dashboard

  Requirements: backend/.venv, Ollama at 127.0.0.1:11434 with the two models already installed
  (no download is performed), OpenSmith 0.1.1 at 127.0.0.1:18080 (or OPENSMITH_WEB_URL), and admin
  credentials in artifacts/qa/admin-creds.json (or OPENSMITH_ADMIN_EMAIL / OPENSMITH_ADMIN_PASSWORD).

  No commit/tag/push/publish; no secrets are printed. Artifacts go to artifacts/v0.1.1/local_model.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/local_model/run_v011_local_model.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/local_model/run_v011_local_model.ps1 -SkipOffline -Timeout 240
#>
param(
    [switch]$SkipOffline,
    [switch]$SkipDbTests,
    [switch]$SkipLive,
    [string]$Timeout = "180"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root

$python = Join-Path $root "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "backend/.venv Python not found at $python. Create the backend venv first (see backend/README.md)."
    exit 2
}

$env:PYTHONIOENCODING = "utf-8"
if (-not $env:TEST_DATABASE_URL) {
    $env:TEST_DATABASE_URL = "postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test_local"
}
if (-not $env:OPENSMITH_WEB_URL) { $env:OPENSMITH_WEB_URL = "http://127.0.0.1:18080" }
if (-not $env:OLLAMA_BASE_URL) { $env:OLLAMA_BASE_URL = "http://127.0.0.1:11434" }

$runnerArgs = @("tests/v011/local_model/run_live_e2e.py", "--timeout", $Timeout)
if ($SkipOffline) { $runnerArgs += "--skip-offline" }
if ($SkipDbTests) { $runnerArgs += "--skip-db-tests" }
if ($SkipLive) { $runnerArgs += "--skip-live" }

Write-Host "OpenSmith v0.1.1 local-model verification" -ForegroundColor Cyan
Write-Host "  repo   : $root"
Write-Host "  python : $python"
Write-Host "  runner : $($runnerArgs -join ' ')"
& $python @runnerArgs
exit $LASTEXITCODE

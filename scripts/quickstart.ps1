#!/usr/bin/env pwsh
# Generate local secrets (if needed), build and start the OpenSmith stack.
param(
    [switch]$NoBuild,
    [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI was not found. Install Docker Desktop / Docker Engine with Compose v2.'
}

if (-not (Test-Path '.env')) {
    if (-not (Test-Path '.env.example')) { throw '.env.example is missing.' }
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $secretBytes = New-Object byte[] 32
    $dbBytes = New-Object byte[] 24
    $rng.GetBytes($secretBytes); $rng.GetBytes($dbBytes)
    $secret = [Convert]::ToHexString($secretBytes).ToLowerInvariant()
    $dbPassword = [Convert]::ToHexString($dbBytes).ToLowerInvariant()

    $lines = Get-Content '.env.example'
    $lines = $lines | ForEach-Object {
        if ($_ -match '^OPENSMITH_SECRET_KEY=') { "OPENSMITH_SECRET_KEY=$secret" }
        elseif ($_ -match '^POSTGRES_PASSWORD=') { "POSTGRES_PASSWORD=$dbPassword" }
        else { $_ }
    }
    Set-Content -Path '.env' -Value $lines -Encoding utf8
    Write-Host 'Created .env with freshly generated secrets.'
}

# Shell environment overrides the .env port (Compose interpolation precedence),
# so the printed URL must honour $env:OPENSMITH_WEB_PORT too.
$webPort = $env:OPENSMITH_WEB_PORT
if (-not $webPort) { $webPort = (Select-String -Path '.env' -Pattern '^OPENSMITH_WEB_PORT=(.+)$').Matches.Groups[1].Value }
if (-not $webPort) { $webPort = '8080' }

$composeArgs = @('compose', 'up', '-d')
if (-not $NoBuild) { $composeArgs += '--build' }
if ($Foreground) { $composeArgs = @('compose', 'up', '--build') }

Write-Host 'Starting OpenSmith...'
& docker @composeArgs
if ($LASTEXITCODE -ne 0) { throw "docker compose failed with exit code $LASTEXITCODE" }

if (-not $Foreground) {
    Write-Host 'Waiting for the API and Web to become healthy...'
    $deadline = (Get-Date).AddMinutes(4)
    do {
        Start-Sleep -Seconds 3
        $health = & docker compose ps --format json 2>$null
        $healthy = $false
        try {
            $parsed = $health | ConvertFrom-Json
            $web = @($parsed) | Where-Object { $_.Service -eq 'web' }
            $worker = @($parsed) | Where-Object { $_.Service -eq 'worker' }
            $healthy = ($web -and $web.Health -eq 'healthy' -and $worker -and $worker.Health -eq 'healthy')
        } catch { }
        if ($healthy) { break }
    } while ((Get-Date) -lt $deadline)
    if (-not $healthy) {
        Write-Warning 'Stack did not report fully healthy yet. Inspect with: docker compose ps ; docker compose logs --tail=100'
    }
    Write-Host ''
    Write-Host "OpenSmith Web:  http://localhost:$webPort"
    Write-Host "OpenSmith API:  http://127.0.0.1:$((Select-String -Path '.env' -Pattern '^OPENSMITH_API_PORT=(.+)$').Matches.Groups[1].Value)/api/v1"
    Write-Host 'First run: open the Web URL and create the administrator account.'
    Write-Host 'Logs: docker compose logs -f api worker web postgres'
}


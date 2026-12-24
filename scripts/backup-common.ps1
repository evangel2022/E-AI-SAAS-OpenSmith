# Shared helpers for scripts/backup.ps1 and scripts/restore.ps1.
# Dot-sourced; requires PowerShell 7+ and the docker CLI on PATH.

$script:OpenSmithRoot = Split-Path -Parent $PSScriptRoot

function Fail {
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [int]$Code = 1
    )
    $err = [System.Exception]::new($Message)
    $err.Data['OpenSmithExitCode'] = $Code
    throw $err
}

function Resolve-OpenSmithKey {
    # Returns @{ Hex = '<64 lowercase hex>'; Source = '<description>' }.
    # Precedence: explicit -KeyFile / --key-file > OPENSMITH_BACKUP_KEY (hex) >
    # OPENSMITH_BACKUP_KEY_FILE > <repo>/.tmp/backup-key (ignored by git).
    param([string]$Explicit = '')
    $hex = $null
    $source = $null
    if ($Explicit) {
        $source = $Explicit
        if (-not (Test-Path -LiteralPath $Explicit -PathType Leaf)) {
            Fail "Backup key file not found: $Explicit. Generate one with scripts/generate-backup-key.ps1 (or -KeyFile)." 2
        }
        $hex = Get-Content -LiteralPath $Explicit -Raw
    }
    elseif ($env:OPENSMITH_BACKUP_KEY) {
        $hex = $env:OPENSMITH_BACKUP_KEY
        $source = 'environment variable OPENSMITH_BACKUP_KEY'
    }
    elseif ($env:OPENSMITH_BACKUP_KEY_FILE) {
        $source = $env:OPENSMITH_BACKUP_KEY_FILE
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            Fail "OPENSMITH_BACKUP_KEY_FILE points to a missing file: $source" 2
        }
        $hex = Get-Content -LiteralPath $source -Raw
    }
    else {
        $source = Join-Path $script:OpenSmithRoot '.tmp/backup-key'
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            Fail ('No backup key found. Generate one with: scripts/generate-backup-key.ps1 (default .tmp/backup-key), ' +
                'or pass -KeyFile / set OPENSMITH_BACKUP_KEY_FILE / OPENSMITH_BACKUP_KEY.') 2
        }
        $hex = Get-Content -LiteralPath $source -Raw
    }
    $hex = ("$hex").Trim().ToLowerInvariant()
    if ($hex -notmatch '^[0-9a-f]{64}$') {
        Fail "Backup key from $source is invalid: expected 32 random bytes as 64 hex characters." 2
    }
    return @{ Hex = $hex; Source = $source }
}

function Write-NormalizedKeyFile {
    # Writes the key to a private temp file so native helpers never see a
    # malformed/uppercase variant and the key is not passed on a command line.
    param(
        [Parameter(Mandatory = $true)]$KeyInfo,
        [Parameter(Mandatory = $true)][string]$WorkDir
    )
    $path = Join-Path $WorkDir 'key'
    [System.IO.File]::WriteAllText($path, $KeyInfo.Hex + "`n", [System.Text.UTF8Encoding]::new($false))
    return $path
}

function Get-OpenSmithComposeProject {
    $cid = @(& docker compose ps -q postgres) | Select-Object -First 1
    if (-not $cid) { return 'unknown' }
    $project = & docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cid" 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $project) { return 'unknown' }
    return ("$project").Trim()
}

function Get-OpenSmithPgCreds {
    # Read the credentials actually configured inside the postgres container
    # (never print the password; only the user and database name are returned).
    $out = & docker compose exec -T postgres sh -c 'printf "%s\n%s\n" "$POSTGRES_USER" "$POSTGRES_DB"'
    if ($LASTEXITCODE -ne 0) { Fail 'Could not read PostgreSQL user/database from the postgres container.' 1 }
    $lines = @($out | ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' })
    if ($lines.Count -lt 2) { Fail 'Unexpected output while reading PostgreSQL user/database.' 1 }
    return @{ User = $lines[0]; Db = $lines[1] }
}

function Get-OpenSmithTableCounts {
    # Returns an ordered map of every base table in schema public -> row count.
    param([Parameter(Mandatory = $true)]$Pg)
    $sql = "SELECT c.relname || '|' || (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text::int FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
    $out = & docker compose exec -T postgres psql -U $Pg.User -d $Pg.Db -At -v ON_ERROR_STOP=1 -c $sql
    if ($LASTEXITCODE -ne 0) { Fail 'Failed to read table row counts from PostgreSQL.' 1 }
    $map = [ordered]@{}
    foreach ($line in @($out)) {
        $text = "$line".Trim()
        if (-not $text) { continue }
        $idx = $text.LastIndexOf('|')
        if ($idx -lt 1) { Fail "Unexpected row-count output from psql: $text" 1 }
        $map[$text.Substring(0, $idx)] = [long]$text.Substring($idx + 1)
    }
    if ($map.Count -eq 0) { Fail 'No base tables found in schema public; refusing to treat this as an OpenSmith database.' 1 }
    return $map
}

function Test-OpenSmithCountMapsEqual {
    param($Left, $Right)
    if ($Left.Count -ne $Right.Count) { return $false }
    foreach ($key in $Left.Keys) {
        if (-not $Right.Contains($key)) { return $false }
        if ([long]$Left[$key] -ne [long]$Right[$key]) { return $false }
    }
    return $true
}

function Wait-OpenSmithApiReady {
    # Polls /api/v1/ready from inside the API container. /ready returns 503
    # until the database, migration head and worker heartbeat are all healthy.
    param([int]$TimeoutSeconds = 150)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        & docker compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=3)" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return $true }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Get-OpenSmithAppVersion {
    $out = & docker compose exec -T api python -c "from app.config import APP_VERSION; print(APP_VERSION)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) {
        $line = @($out | ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' }) | Select-Object -Last 1
        if ($line) { return $line }
    }
    return 'unknown'
}

function Get-OpenSmithMigration {
    param([Parameter(Mandatory = $true)]$Pg)
    $out = & docker compose exec -T postgres psql -U $Pg.User -d $Pg.Db -At -c 'SELECT version_num FROM alembic_version' 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) {
        $line = @($out | ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' }) | Select-Object -Last 1
        if ($line) { return $line }
    }
    return 'unknown'
}

function Get-OpenSmithFileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Write-OpenSmithError {
    param([Parameter(Mandatory = $true)][string]$Message)
    [Console]::Error.WriteLine("ERROR: $Message")
}

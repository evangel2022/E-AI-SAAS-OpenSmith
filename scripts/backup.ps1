#!/usr/bin/env pwsh
# Create a PostgreSQL custom-format backup of the running Compose stack.
#
# DEFAULT (v0.1.1+): the dump and a JSON manifest (app version, migration, row
# counts, dump SHA-256) are encrypted and authenticated with AES-256-CBC +
# HMAC-SHA256 (PBKDF2-HMAC-SHA256, 600,000 iterations) and written as
# opensmith-<UTC timestamp>.osmbackup.  The key is read from a separate key file
# (or OPENSMITH_BACKUP_KEY / OPENSMITH_BACKUP_KEY_FILE) and is never written into
# the backup or printed.  The format is interchangeable with scripts/backup.sh.
#
# -Plaintext writes a legacy raw pg_dump (opensmith-<stamp>.PLAINTEXT.dump) with
# NO encryption and NO manifest.  It is an explicit opt-out and is loudly
# labelled; restores of plaintext files require -LegacyPlaintext.
#
# Usage:
#   scripts/backup.ps1 [-OutDir backups] [-KeyFile .tmp/backup-key]
#   scripts/backup.ps1 -Plaintext [-OutDir backups]
param(
    [string]$OutDir = '',
    [string]$KeyFile = '',
    [switch]$Plaintext
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'backup-common.ps1')
Set-Location $script:OpenSmithRoot

$script:work = $null
$exitCode = 0

function New-UniquePath {
    param([string]$Directory, [string]$BaseName, [string]$Extension)
    $candidate = Join-Path $Directory ($BaseName + $Extension)
    $n = 2
    while (Test-Path -LiteralPath $candidate) {
        $candidate = Join-Path $Directory ("$BaseName-$n$Extension")
        $n++
    }
    return $candidate
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail 'Docker CLI was not found. Install Docker Desktop / Docker Engine with the Compose plugin.' 2
    }
    if (-not $Plaintext -and -not (Get-Command node -ErrorAction SilentlyContinue)) {
        Fail 'Node.js is required for encrypted backups on Windows (the crypto helper uses Node built-ins). Install Node.js 18+, or use -Plaintext for an unencrypted legacy dump.' 2
    }
    if (-not $OutDir) { $OutDir = Join-Path $script:OpenSmithRoot 'backups' }
    if (-not (Test-Path -LiteralPath $OutDir)) { New-Item -ItemType Directory -Path $OutDir -Force | Out-Null }
    $outDirAbs = (Resolve-Path -LiteralPath $OutDir).Path

    $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
    $tmpRoot = Join-Path $script:OpenSmithRoot '.tmp'
    if (-not (Test-Path -LiteralPath $tmpRoot)) { New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null }
    $script:work = Join-Path $tmpRoot ('backup-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $script:work -Force | Out-Null

    # ---- Resolve key material up front (before touching the database) --------
    $keyInfo = $null
    $keyPath = $null
    if (-not $Plaintext) {
        $keyInfo = Resolve-OpenSmithKey -Explicit $KeyFile
        $keyPath = Write-NormalizedKeyFile -KeyInfo $keyInfo -WorkDir $script:work
    }

    $pg = Get-OpenSmithPgCreds
    $dumpPath = Join-Path $script:work 'dump.pgdump'
    $dumpName = 'opensmith-backup-' + [guid]::NewGuid().ToString('N') + '.dump'

    # ---- Take dump + row counts, retrying if the DB changed mid-backup ------
    # pg_dump is a consistent snapshot; the manifest row counts are read right
    # after it.  If a writer commits between the snapshot and the counts, the
    # before/after counts differ and we retry, so a successful backup's manifest
    # matches the dump contents.
    $counts = $null
    $stable = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $before = Get-OpenSmithTableCounts -Pg $pg
        Write-Host "Dumping PostgreSQL (custom format, attempt $attempt)..."
        & docker compose exec -T postgres sh -c "pg_dump -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" -Fc -f /tmp/$dumpName"
        if ($LASTEXITCODE -ne 0) {
            & docker compose exec -T postgres rm -f "/tmp/$dumpName" 2>$null | Out-Null
            Fail 'pg_dump failed.' 1
        }
        & docker compose cp "postgres:/tmp/$dumpName" "$dumpPath" | Out-Null
        $cpCode = $LASTEXITCODE
        & docker compose exec -T postgres rm -f "/tmp/$dumpName" 2>$null | Out-Null
        if ($cpCode -ne 0) { Fail 'docker compose cp failed while copying the dump out of the postgres container.' 1 }
        $after = Get-OpenSmithTableCounts -Pg $pg
        if (Test-OpenSmithCountMapsEqual -Left $before -Right $after) {
            $counts = $after
            $stable = $true
            break
        }
        Write-Warning "Database row counts changed while the dump was being taken (attempt $attempt of 3); retrying."
    }
    if (-not $stable) {
        Fail 'Database was being modified during backup; no backup was written. Quiesce writes (or retry) and run the backup again.' 1
    }

    $dumpItem = Get-Item -LiteralPath $dumpPath
    if ($dumpItem.Length -le 0) { Fail 'pg_dump produced an empty file.' 1 }
    $magicBytes = New-Object byte[] 5
    $magicStream = [System.IO.File]::OpenRead($dumpPath)
    try { [void]$magicStream.Read($magicBytes, 0, 5) } finally { $magicStream.Dispose() }
    if ([System.Text.Encoding]::ASCII.GetString($magicBytes) -ne 'PGDMP') {
        Fail 'pg_dump output does not start with the PostgreSQL custom-format magic (PGDMP).' 1
    }

    # ---- Verify the archive can be listed by pg_restore ----------------------
    Write-Host 'Verifying archive contains a readable PostgreSQL custom-format dump...'
    & docker compose cp "$dumpPath" "postgres:/tmp/verify-$dumpName" | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail 'Could not copy the dump into the postgres container for verification.' 1 }
    & docker compose exec -T postgres pg_restore --list "/tmp/verify-$dumpName" 2>$null | Out-Null
    $listCode = $LASTEXITCODE
    & docker compose exec -T postgres rm -f "/tmp/verify-$dumpName" 2>$null | Out-Null
    if ($listCode -ne 0) { Fail 'pg_restore --list failed: the dump archive is not readable.' 1 }

    $dumpSize = $dumpItem.Length
    $dumpSha = Get-OpenSmithFileSha256 -Path $dumpPath

    # worker_heartbeats is ephemeral runtime state: the worker restarted by a
    # restore registers a new heartbeat row before the post-restore count check,
    # so its count legitimately changes during a restore. It is still in the dump
    # (and TOC-checked) but is excluded from the manifest row-count verification.
    $excludedTables = @('worker_heartbeats')
    $excludedReason = 'ephemeral worker liveness rows: the restarted worker registers a new heartbeat row before post-restore count verification, so the count is not stable across restore'
    [void]$counts.Remove('worker_heartbeats')

    # ---- Explicit legacy plaintext opt-out -----------------------------------
    if ($Plaintext) {
        $plainDest = New-UniquePath -Directory $outDirAbs -BaseName "opensmith-$stamp.PLAINTEXT" -Extension '.dump'
        Copy-Item -LiteralPath $dumpPath -Destination $plainDest
        Write-Warning 'PLAINTEXT BACKUP (explicit opt-out): this file is NOT encrypted, contains all database data in clear text, and has NO integrity manifest. Store it accordingly; restores require the -LegacyPlaintext flag.'
        Write-Host "Plaintext legacy backup created: $plainDest ($dumpSize bytes, sha256 $dumpSha)"
        Write-Host "  tables: $($counts.Count); total rows: $(($counts.Values | Measure-Object -Sum).Sum)"
        $exitCode = 0
    }
    else {
        $appVersion = Get-OpenSmithAppVersion
        $migration = Get-OpenSmithMigration -Pg $pg
        $composeProject = Get-OpenSmithComposeProject
        $created = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')

        $totalRows = 0L
        foreach ($value in $counts.Values) { $totalRows += [long]$value }
        $manifest = [ordered]@{
            format             = 'opensmith-backup-manifest'
            manifest_version   = 1
            created_utc        = $created
            app_version        = $appVersion
            tool               = 'opensmith-backup/0.1.1 (backup.ps1)'
            source             = [ordered]@{
                compose_project = $composeProject
                database        = $pg.Db
                migration       = $migration
            }
            dump               = [ordered]@{
                format = 'pg_dump-custom'
                bytes  = [long]$dumpSize
                sha256 = $dumpSha
            }
            row_counts_scope   = 'all base tables in PostgreSQL schema public except excluded_tables'
            tables             = $counts
            excluded_tables    = $excludedTables
            excluded_reason    = $excludedReason
            total_rows         = $totalRows
        }
        $manifestJson = ($manifest | ConvertTo-Json -Depth 10 -Compress)
        if ($manifestJson -match '[\r\n]') { Fail 'Internal error: manifest JSON is not a single line.' 1 }

        $payloadPath = Join-Path $script:work 'payload.bin'
        $utf8 = [System.Text.UTF8Encoding]::new($false)
        $prefixBytes = $utf8.GetBytes("OPENSMITH-BACKUP-PAYLOAD-V1`n" + $manifestJson + "`n")
        $dumpBytes = [System.IO.File]::ReadAllBytes($dumpPath)
        $payloadStream = [System.IO.File]::Create($payloadPath)
        try {
            $payloadStream.Write($prefixBytes, 0, $prefixBytes.Length)
            $payloadStream.Write($dumpBytes, 0, $dumpBytes.Length)
        }
        finally { $payloadStream.Dispose() }

        $dest = New-UniquePath -Directory $outDirAbs -BaseName "opensmith-$stamp" -Extension '.osmbackup'
        $crypto = Join-Path $PSScriptRoot 'backup-crypto.mjs'
        $encOut = & node $crypto encrypt --key-file $keyPath --in $payloadPath --out $dest --app-version $appVersion --created $created 2>&1
        $encCode = $LASTEXITCODE
        if ($encCode -ne 0) {
            if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Force -ErrorAction SilentlyContinue }
            Fail "Backup encryption failed (helper exit $encCode): $($encOut -join ' ')" 1
        }
        $encInfo = ("$($encOut | Select-Object -Last 1)").Trim()

        # Round-trip verification: decrypt the written file and compare payloads.
        $verifyPayload = Join-Path $script:work 'verify.payload'
        & node $crypto decrypt --key-file $keyPath --in $dest --out $verifyPayload 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail 'Written backup failed round-trip decrypt verification.' 1 }
        if ((Get-OpenSmithFileSha256 -Path $payloadPath) -ne (Get-OpenSmithFileSha256 -Path $verifyPayload)) {
            Fail 'Written backup failed round-trip verification (decrypted payload differs).' 1
        }
        if ($env:OPENSMITH_BACKUP_KEY) {
            Write-Warning 'Key was supplied via OPENSMITH_BACKUP_KEY; prefer an owner-only key file (scripts/generate-backup-key.ps1).'
        }

        $destItem = Get-Item -LiteralPath $dest
        $cipherSha = Get-OpenSmithFileSha256 -Path $dest
        Write-Host "Encrypted backup created and verified: $dest"
        Write-Host "  ciphertext bytes: $($destItem.Length); sha256: $cipherSha"
        Write-Host "  envelope: $encInfo"
        Write-Host "  payload: app_version=$appVersion migration=$migration tables=$($counts.Count) total_rows=$totalRows created_utc=$created"
        Write-Host "  key source: $($keyInfo.Source) (key material is not printed or stored in the backup)"
        $exitCode = 0
    }
}
catch {
    $exitCode = 1
    if ($_.Exception.Data.Contains('OpenSmithExitCode')) { $exitCode = [int]$_.Exception.Data['OpenSmithExitCode'] }
    Write-OpenSmithError $_.Exception.Message
}
finally {
    if ($script:work -and (Test-Path -LiteralPath $script:work)) {
        Remove-Item -LiteralPath $script:work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
exit $exitCode

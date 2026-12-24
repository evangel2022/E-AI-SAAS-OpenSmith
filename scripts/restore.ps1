#!/usr/bin/env pwsh
# Restore an OpenSmith PostgreSQL backup. This REPLACES all data in the current
# Compose project (the project selected by COMPOSE_PROJECT_NAME / .env).
#
# Encrypted .osmbackup files (the v0.1.1 default) are auto-detected: the key is
# required, the HMAC-SHA256 tag and dump SHA-256 are verified BEFORE api/worker
# are stopped or the database is touched, and the restored row counts are
# compared with the manifest inside the encrypted payload afterwards.  Wrong
# key, tampering and row-count mismatches exit non-zero.
#
# Legacy raw pg_dump files (v0.1.0 backups, or v0.1.1 -Plaintext opt-out files)
# are restored only with the explicit -LegacyPlaintext flag; they carry no
# encryption and no integrity manifest.
#
# Exit codes: 0 ok; 1 general failure; 2 usage/config; 3 wrong backup key;
#             4 tampered/corrupt backup; 5 (unused); 6 row-count mismatch or
#             /ready failure after restore.
#
# Usage:
#   scripts/restore.ps1 -File backups\opensmith-....osmbackup [-KeyFile .tmp/backup-key] [-Force]
#   scripts/restore.ps1 -File backups\opensmith-....dump -LegacyPlaintext [-Force]
param(
    [Parameter(Mandatory = $true)][string]$File,
    [string]$KeyFile = '',
    [switch]$Force,
    [switch]$LegacyPlaintext
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'backup-common.ps1')
Set-Location $script:OpenSmithRoot

$script:work = $null
$script:servicesStopped = $false
$exitCode = 0
$ENC_MAGIC = "OPENSMITH-BACKUP-ENC-V1`n"

function Read-HeadBytes {
    param([string]$Path, [int]$Count = 32)
    $buf = New-Object byte[] $Count
    $stream = [System.IO.File]::OpenRead($Path)
    try { $n = $stream.Read($buf, 0, $Count) } finally { $stream.Dispose() }
    return @{ Bytes = $buf; Count = $n }
}

function Test-DumpMagic {
    param([string]$Path)
    $head = Read-HeadBytes -Path $Path -Count 5
    if ($head.Count -lt 5) { return $false }
    return ([System.Text.Encoding]::ASCII.GetString($head.Bytes, 0, 5) -eq 'PGDMP')
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail 'Docker CLI was not found. Install Docker Desktop / Docker Engine with the Compose plugin.' 2
    }
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { Fail "Backup file not found: $File" 2 }
    $src = (Resolve-Path -LiteralPath $File).Path
    if ((Get-Item -LiteralPath $src).Length -le 0) { Fail 'Backup file is empty.' 4 }

    $tmpRoot = Join-Path $script:OpenSmithRoot '.tmp'
    if (-not (Test-Path -LiteralPath $tmpRoot)) { New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null }
    $script:work = Join-Path $tmpRoot ('restore-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $script:work -Force | Out-Null

    $head = Read-HeadBytes -Path $src -Count 32
    $headText = [System.Text.Encoding]::ASCII.GetString($head.Bytes, 0, $head.Count)
    $isEncrypted = $headText.StartsWith($ENC_MAGIC)
    $isPgDump = $headText.StartsWith('PGDMP')
    if (-not $isEncrypted -and -not $isPgDump) {
        Fail 'Unrecognised backup file: not an encrypted OpenSmith backup and not a PostgreSQL custom-format dump. Nothing was changed.' 4
    }

    $manifest = $null
    $dumpPath = Join-Path $script:work 'restore.dump'

    if ($isEncrypted) {
        # ---- Authenticate + decrypt BEFORE stopping services / touching DB ---
        if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
            Fail 'Node.js is required to decrypt backups on Windows. Install Node.js 18+.' 2
        }
        $keyInfo = Resolve-OpenSmithKey -Explicit $KeyFile
        $keyPath = Write-NormalizedKeyFile -KeyInfo $keyInfo -WorkDir $script:work
        $crypto = Join-Path $PSScriptRoot 'backup-crypto.mjs'
        $payloadPath = Join-Path $script:work 'payload.bin'
        Write-Host 'Verifying backup key, integrity tag and decrypting (database not touched yet)...'
        $decOut = & node $crypto decrypt --key-file $keyPath --in $src --out $payloadPath 2>&1
        $decCode = $LASTEXITCODE
        if ($decCode -eq 3) {
            Fail 'Wrong backup key for this encrypted backup (key id does not match). Database and services were NOT modified.' 3
        }
        if ($decCode -eq 4) {
            Fail "Backup integrity check failed: the file was tampered with or corrupted (HMAC/tag mismatch). Database and services were NOT modified. [$(($decOut | Select-Object -Last 1))]" 4
        }
        if ($decCode -ne 0) {
            Fail "Could not decrypt the backup (helper exit $decCode). Database and services were NOT modified. [$(($decOut | Select-Object -Last 1))]" 1
        }

        # ---- Parse + verify the decrypted payload ----------------------------
        $bytes = [System.IO.File]::ReadAllBytes($payloadPath)
        $i1 = -1
        for ($i = 0; $i -lt [Math]::Min($bytes.Length, 128); $i++) {
            if ($bytes[$i] -eq 10) { $i1 = $i; break }
        }
        if ($i1 -lt 0) { Fail 'Decrypted payload is malformed (no magic line). Database and services were NOT modified.' 4 }
        $payloadMagic = [System.Text.Encoding]::ASCII.GetString($bytes, 0, $i1)
        if ($payloadMagic -ne 'OPENSMITH-BACKUP-PAYLOAD-V1') {
            Fail 'Decrypted payload has an unexpected format. Database and services were NOT modified.' 4
        }
        $i2 = -1
        $limit = [Math]::Min($bytes.Length, $i1 + 1 + 1048576)
        for ($i = $i1 + 1; $i -lt $limit; $i++) {
            if ($bytes[$i] -eq 10) { $i2 = $i; break }
        }
        if ($i2 -lt 0) { Fail 'Decrypted payload manifest is malformed. Database and services were NOT modified.' 4 }
        $manifestJson = [System.Text.Encoding]::UTF8.GetString($bytes, $i1 + 1, $i2 - $i1 - 1)
        try { $manifest = $manifestJson | ConvertFrom-Json -AsHashtable -Depth 20 }
        catch { Fail 'Decrypted payload manifest is not valid JSON. Database and services were NOT modified.' 4 }
        if ($manifest['format'] -ne 'opensmith-backup-manifest' -or [int]$manifest['manifest_version'] -ne 1) {
            Fail 'Decrypted payload does not contain a supported OpenSmith backup manifest. Database and services were NOT modified.' 4
        }
        $dumpMeta = $manifest['dump']
        $expectedTables = $manifest['tables']
        if ($null -eq $dumpMeta -or $null -eq $expectedTables -or $expectedTables.Count -eq 0) {
            Fail 'Decrypted payload manifest is incomplete (missing dump metadata or table counts). Database and services were NOT modified.' 4
        }
        $dumpOffset = $i2 + 1
        $dumpLen = $bytes.Length - $dumpOffset
        if ($dumpLen -le 0) { Fail 'Decrypted payload contains no dump. Database and services were NOT modified.' 4 }
        if ([long]$dumpMeta['bytes'] -ne [long]$dumpLen) {
            Fail "Decrypted dump size mismatch: manifest says $($dumpMeta['bytes']) bytes, payload has $dumpLen. Database and services were NOT modified." 4
        }
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try { $actualSha = [Convert]::ToHexString($sha.ComputeHash($bytes, $dumpOffset, $dumpLen)).ToLowerInvariant() }
        finally { $sha.Dispose() }
        if ($actualSha -ne "$($dumpMeta['sha256'])") {
            Fail "Decrypted dump SHA-256 mismatch: manifest says $($dumpMeta['sha256']), payload has $actualSha. Database and services were NOT modified." 4
        }
        $dumpStream = [System.IO.File]::Create($dumpPath)
        try { $dumpStream.Write($bytes, $dumpOffset, $dumpLen) } finally { $dumpStream.Dispose() }
        if (-not (Test-DumpMagic -Path $dumpPath)) {
            Fail 'Decrypted payload does not contain a PostgreSQL custom-format dump (missing PGDMP magic). Database and services were NOT modified.' 4
        }
        Write-Host "Encrypted backup authenticated: app_version=$($manifest['app_version']) created_utc=$($manifest['created_utc']) migration=$($manifest['source']['migration']) tables=$($expectedTables.Count) total_rows=$($manifest['total_rows'])"
        Write-Host "  key source: $($keyInfo.Source)"
    }
    else {
        # ---- Legacy plaintext path requires explicit opt-in -------------------
        if (-not $LegacyPlaintext) {
            Fail 'Refusing to restore a plaintext backup without -LegacyPlaintext. Plaintext dumps are unencrypted and carry no integrity manifest; pass -LegacyPlaintext only for v0.1.0 legacy backups or explicit v0.1.1 -Plaintext backups. Nothing was changed.' 2
        }
        if (-not (Test-DumpMagic -Path $src)) {
            Fail 'Legacy plaintext file is not a PostgreSQL custom-format dump (missing PGDMP magic). Nothing was changed.' 4
        }
        Write-Warning 'LEGACY PLAINTEXT RESTORE: the backup is unencrypted and has no manifest. Its integrity and row counts cannot be verified before/after restore.'
        Copy-Item -LiteralPath $src -Destination $dumpPath -Force
    }

    if (-not $Force) {
        Write-Warning "Restore replaces all OpenSmith database data in the current Compose project with: $src"
        $answer = Read-Host 'Type RESTORE to continue'
        if ($answer -ne 'RESTORE') { Fail 'Restore cancelled; nothing was changed.' 1 }
    }

    $pg = Get-OpenSmithPgCreds
    $tmpName = 'opensmith-restore-' + [guid]::NewGuid().ToString('N') + '.dump'

    Write-Host 'Stopping API and Worker to release database connections...'
    & docker compose stop api worker | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail 'Could not stop api/worker.' 1 }
    $script:servicesStopped = $true
    try {
        & docker compose cp "$dumpPath" "postgres:/tmp/$tmpName" | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail 'Could not copy the backup into the PostgreSQL container.' 1 }

        # Capture the dump TOC while it is in the container. Used to (a) cross-check
        # the manifest table list for encrypted backups and (b) find tables that are
        # not in the backup and must be dropped so the restored schema matches it.
        $tocLines = @(& docker compose exec -T postgres pg_restore --list "/tmp/$tmpName" 2>$null)
        if ($LASTEXITCODE -ne 0) {
            & docker compose exec -T postgres rm -f "/tmp/$tmpName" 2>$null | Out-Null
            Fail 'The dump archive could not be listed by pg_restore; the database was left unchanged.' 1
        }
        $tocTables = New-Object System.Collections.Generic.List[string]
        foreach ($line in $tocLines) {
            if ("$line" -match '^\d+;\s+\d+\s+\d+\s+TABLE\s+public\s+(\S+)\s+\S+') { $tocTables.Add($Matches[1]) }
        }
        if ($tocTables.Count -eq 0) {
            & docker compose exec -T postgres rm -f "/tmp/$tmpName" 2>$null | Out-Null
            Fail 'The dump archive contained no tables in schema public; the database was left unchanged.' 1
        }
        if ($manifest) {
            # Manifest row-count tables + explicitly excluded (ephemeral) tables
            # must together equal the dump's table list.
            $manifestTables = @((@($manifest['tables'].Keys) + @($manifest['excluded_tables'])) | Sort-Object -Unique)
            $tocSorted = @($tocTables | Sort-Object -Unique)
            if (($manifestTables -join "`n") -ne ($tocSorted -join "`n")) {
                & docker compose exec -T postgres rm -f "/tmp/$tmpName" 2>$null | Out-Null
                Fail 'Backup manifest table list does not match the pg_dump archive (inconsistent/tampered backup). Database was left unchanged.' 4
            }
        }

        # Remove live tables that are NOT part of the backup BEFORE pg_restore.
        # pg_restore --clean only drops objects that exist in the dump; tables
        # created by later migrations (e.g. 0002's audit_events / rate_limit_buckets
        # when restoring a v0.1.0 dump) would linger AND their foreign keys would
        # make `--clean` fail to drop the 0001 constraints. Restoring replaces all
        # OpenSmith data, so dropping non-backup tables first makes the database
        # match the backup; the API entrypoint then upgrades an older backup to the
        # current migration head.
        $actualTableRows = @(& docker compose exec -T postgres psql -U $pg.User -d $pg.Db -At -c "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename" | ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' })
        $tocSet = @{}
        foreach ($t in $tocTables) { $tocSet[$t] = $true }
        foreach ($t in $actualTableRows) {
            if (-not $tocSet.ContainsKey($t)) {
                Write-Host "Dropping table not present in the backup: public.$t"
                $quoted = $t.Replace('"', '""')
                & docker compose exec -T postgres psql -U $pg.User -d $pg.Db -v ON_ERROR_STOP=1 -c "DROP TABLE IF EXISTS public.`"$quoted`" CASCADE" | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    & docker compose exec -T postgres rm -f "/tmp/$tmpName" 2>$null | Out-Null
                    Fail "Could not drop extra table '$t' before restore; the database was left unchanged." 6
                }
            }
        }

        Write-Host 'Restoring (single transaction, clean existing objects)...'
        & docker compose exec -T postgres sh -c "pg_restore -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" --clean --if-exists --no-owner --single-transaction /tmp/$tmpName"
        $restoreCode = $LASTEXITCODE
        & docker compose exec -T postgres rm -f "/tmp/$tmpName" 2>$null | Out-Null
        if ($restoreCode -ne 0) {
            Fail 'pg_restore failed; the single transaction was rolled back. (Any tables not present in the backup were already dropped; restarting the API re-applies migrations.)' 1
        }
    }
    finally {
        Write-Host 'Restarting API and Worker...'
        & docker compose up -d api worker | Out-Null
        $script:servicesStopped = $false
    }

    if ($manifest) {
        # ---- Verify restored row counts against the manifest -----------------
        $expected = $manifest['tables']
        $excludedSet = @{}
        foreach ($ex in @($manifest['excluded_tables'])) { if ($ex) { $excludedSet["$ex"] = $true } }
        $actual = Get-OpenSmithTableCounts -Pg $pg
        $problems = New-Object System.Collections.Generic.List[string]
        foreach ($key in $expected.Keys) {
            if (-not $actual.Contains($key)) {
                $problems.Add("missing table '$key': expected $($expected[$key]) rows")
            }
            elseif ([long]$actual[$key] -ne [long]$expected[$key]) {
                $problems.Add("table '$key': expected $($expected[$key]) rows, found $($actual[$key])")
            }
        }
        foreach ($key in $actual.Keys) {
            if (-not $expected.ContainsKey($key) -and -not $excludedSet.ContainsKey($key)) {
                $problems.Add("unexpected extra table '$key' with $($actual[$key]) rows (not in backup manifest)")
            }
        }
        if ($problems.Count -gt 0) {
            $detail = ($problems | ForEach-Object { "  - $_" }) -join "`n"
            Fail "Post-restore row-count verification FAILED against the backup manifest:`n$detail`nThe restore was applied and services were restarted, but the database does not match the backup manifest." 6
        }
        Write-Host "Row-count verification passed: $($expected.Count) tables, $($manifest['total_rows']) rows match the backup manifest."
    }

    Write-Host 'Waiting for API readiness (/api/v1/ready: database, migrations, worker heartbeat)...'
    if (-not (Wait-OpenSmithApiReady -TimeoutSeconds 150)) {
        Fail 'API/worker did not become ready after restore (GET /api/v1/ready was not 200). Inspect: docker compose logs --tail=100 api worker' 6
    }
    Write-Host 'Restore complete; API /ready is ok.'
    $exitCode = 0
}
catch {
    $exitCode = 1
    if ($_.Exception.Data.Contains('OpenSmithExitCode')) { $exitCode = [int]$_.Exception.Data['OpenSmithExitCode'] }
    Write-OpenSmithError $_.Exception.Message
    if ($script:servicesStopped) {
        try { & docker compose up -d api worker | Out-Null } catch { }
    }
}
finally {
    if ($script:work -and (Test-Path -LiteralPath $script:work)) {
        Remove-Item -LiteralPath $script:work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
exit $exitCode

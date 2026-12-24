#!/usr/bin/env pwsh
# Generate a random 256-bit OpenSmith backup key (64 hex characters).
#
# The key is written to a user-selected path (default: <repo>/.tmp/backup-key,
# which is ignored by git). The key value is NEVER printed. On Windows the file
# ACL is restricted to the current user; on POSIX systems the file is chmod 600.
# Keys are refused inside backups/, artifacts/ or .git/, and inside the git
# working tree unless the target is ignored.
#
# Keep the key somewhere OTHER than the backup directory and back it up
# separately: losing the key makes encrypted backups unrecoverable; leaking it
# plus a backup exposes the data.
#
# Usage:
#   scripts/generate-backup-key.ps1 [-OutFile .tmp/backup-key] [-Force]
param(
    [string]$OutFile = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Fail([string]$Message, [int]$Code = 1) {
    [Console]::Error.WriteLine("ERROR: $Message")
    exit $Code
}

if (-not $OutFile) { $OutFile = Join-Path $root '.tmp/backup-key' }
# Resolve relative paths against the repository root (the current directory).
$full = [System.IO.Path]::GetFullPath($OutFile)
$fullDir = [System.IO.Path]::GetDirectoryName($full)

function Test-UnderPath([string]$Path, [string]$Dir) {
    $d = [System.IO.Path]::GetFullPath($Dir).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    return $Path.StartsWith($d, [System.StringComparison]::OrdinalIgnoreCase)
}

foreach ($forbidden in @('backups', 'artifacts', '.git')) {
    $dir = Join-Path $root $forbidden
    if (Test-UnderPath $full $dir) {
        Fail "Refusing to write a backup key inside '$forbidden/' (keys must be stored separately from backups and evidence). Choose a path outside the repository, or the default .tmp/backup-key." 2
    }
}

$repoPrefix = [System.IO.Path]::GetFullPath($root).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
if ($full.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    $inTmp = Test-UnderPath $full (Join-Path $root '.tmp')
    if (-not $inTmp) {
        $ignored = $false
        try {
            & git -C $root check-ignore -q -- $full 2>$null
            $ignored = ($LASTEXITCODE -eq 0)
        }
        catch { $ignored = $false }
        if (-not $ignored) {
            Fail "Refusing to write a backup key inside the git working tree at a non-ignored path: $full. Use the ignored .tmp/ directory or a path outside the repository." 2
        }
    }
}

if ((Test-Path -LiteralPath $full) -and -not $Force) {
    Fail "Backup key already exists: $full. Refusing to overwrite it (use -Force only if you intend to rotate the key; old backups will then need the old key)." 1
}
if (-not (Test-Path -LiteralPath $fullDir)) {
    New-Item -ItemType Directory -Path $fullDir -Force | Out-Null
}

$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$keyBytes = New-Object byte[] 32
try { $rng.GetBytes($keyBytes) } finally { $rng.Dispose() }
$hex = [Convert]::ToHexString($keyBytes).ToLowerInvariant()

[System.IO.File]::WriteAllText($full, $hex + "`n", [System.Text.UTF8Encoding]::new($false))

# Non-secret key id: first 16 hex chars of SHA-256(raw key) (same as helper tools).
$sha = [System.Security.Cryptography.SHA256]::Create()
try { $keyId = [Convert]::ToHexString($sha.ComputeHash($keyBytes)).ToLowerInvariant().Substring(0, 16) }
finally { $sha.Dispose() }

$aclNote = ''
if ($IsWindows) {
    try {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        & icacls $full /inheritance:r /grant:r "${identity}:F" *> $null
        if ($LASTEXITCODE -eq 0) { $aclNote = 'ACL restricted to the current user' }
        else { $aclNote = 'WARNING: could not restrict ACL; verify file permissions manually' }
    }
    catch { $aclNote = 'WARNING: could not restrict ACL; verify file permissions manually' }
}
else {
    & chmod 600 $full
    $aclNote = 'mode 600'
}

Write-Host "Backup key generated: $full"
Write-Host "  key_id: $keyId (non-secret fingerprint; printed to help match backups to keys)"
Write-Host "  permissions: $aclNote"
Write-Host '  The key value was not printed and is not stored in the repository or any backup.'
Write-Host '  Store this key separately from your backups (e.g. a password manager / secrets vault). Losing it makes encrypted backups unrecoverable.'

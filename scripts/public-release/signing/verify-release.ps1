#requires -Version 5.1
<#
.SYNOPSIS
  OpenSmith v0.1.1 release verification gate (PowerShell wrapper).

.DESCRIPTION
  Runs scripts/public-release/signing/verify_release.py, which verifies:
    - detached Sigstore cosign bundle over the deterministic release manifest
      (offline; no Rekor / RFC3161 / OIDC / registry attachment);
    - pinned release public-key fingerprint (+ optional out-of-band SHA-256 pin);
    - image tars: SHA-256/size, OCI config digest, docker image ID, RepoTag;
    - SBOMs: SHA-256, component count, canonical hash, Trivy ImageID == OCI
      config digest and RepoTag == image tag (SBOM <-> image binding);
    - per-image detached descriptors + their cosign bundles;
    - image build-input source tree hash, frozen v0.1.1 evidence tree hash,
      EVIDENCE_MANIFEST.sha256 digest, Dockerfile/compose hashes, base images.

  Exit code 0 = PASS -> release gate allows publication.
  Non-zero     = FAIL -> REFUSE PUBLISH (never override this in a release job).

  The release public-key SHA-256 pin is hard-coded below on purpose.  When the
  signing key is rotated, update -ExpectedPublicKeySha256 from
  deploy/release-keys/release-key.json and re-sign the manifest.

.EXAMPLE
  pwsh -File scripts/public-release/signing/verify-release.ps1
  powershell -ExecutionPolicy Bypass -File scripts/public-release/signing/verify-release.ps1 -CheckDocker
#>
param(
  [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path,
  [string]$Manifest = 'artifacts/public-release-hardening/signing/release/release-manifest.json',
  [string]$PublicKey = 'deploy/release-keys/opensmith-release-v0.1.1.pub.pem',
  [string]$Bundle = '',
  [string]$ExpectedPublicKeySha256 = 'bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2',
  [string]$JsonOut = 'artifacts/public-release-hardening/signing/release/verification-result.json',
  [switch]$CheckDocker,
  [switch]$NoCheckSource,
  [switch]$NoCheckEvidence,
  [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
$script = Join-Path $RepoRoot 'scripts\public-release\signing\verify_release.py'
if (-not (Test-Path -LiteralPath $script)) { Write-Error "verifier not found: $script"; exit 2 }

$py = Join-Path $RepoRoot '.tmp\sc-tools\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if (-not $cmd) { Write-Error 'Python 3.10+ not found (".tmp/sc-tools" or PATH)'; exit 2 }
  $py = $cmd.Source
}

$vArgs = @(
  $script,
  '--repo-root', $RepoRoot,
  '--manifest', (Join-Path $RepoRoot $Manifest),
  '--public-key', (Join-Path $RepoRoot $PublicKey),
  '--expected-public-key-sha256', $ExpectedPublicKeySha256,
  '--json-out', (Join-Path $RepoRoot $JsonOut)
)
if ($Bundle) { $vArgs += @('--bundle', (Join-Path $RepoRoot $Bundle)) }
if ($CheckDocker) { $vArgs += '--check-docker' }
if ($NoCheckSource) { $vArgs += '--no-check-source' }
if ($NoCheckEvidence) { $vArgs += '--no-check-evidence' }
if ($Quiet) { $vArgs += '--quiet' }

& $py @vArgs
$code = $LASTEXITCODE
if ($code -eq 0) {
  Write-Host ''
  Write-Host 'RELEASE GATE: PASS - signed manifest, images, SBOM bindings, source/evidence hashes verified. Publish allowed.'
} else {
  Write-Host ''
  Write-Host "RELEASE GATE: FAIL (exit $code) - REFUSE PUBLISH. See $JsonOut and the failing checks above."
}
exit $code

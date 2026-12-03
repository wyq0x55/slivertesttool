#Requires -Version 5.1
[CmdletBinding()]
param([string]$Python)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$npm = (Get-Command npm.cmd -CommandType Application).Source

if ($Python) {
    $Python = (Get-Command $Python -CommandType Application).Source
} else {
    $uv = (Get-Command uv -CommandType Application).Source
    & $uv python install 3.10.18 --no-bin
    if ($LASTEXITCODE -ne 0) { throw 'Could not install CPython 3.10.18.' }
    $Python = & $uv python find 3.10.18 --managed-python --no-project
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate CPython 3.10.18.' }
}

Push-Location -LiteralPath (Join-Path $repoRoot 'frontend')
try {
    & $npm ci
    if ($LASTEXITCODE -ne 0) { throw 'npm ci failed.' }
    & $npm run build
    if ($LASTEXITCODE -ne 0) { throw 'The frontend build failed.' }
} finally {
    Pop-Location
}

& $Python (Join-Path $PSScriptRoot 'build_windows_release.py') preview (Join-Path $repoRoot 'dist')
if ($LASTEXITCODE -ne 0) { throw 'The offline package build or verification failed.' }

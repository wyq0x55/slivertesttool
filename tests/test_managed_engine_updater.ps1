# Portable entry-point/lock test. No elevation, external engine or services.
$ErrorActionPreference = 'Stop'
$fixture = Join-Path ([IO.Path]::GetTempPath()) ("silver-pair-" + [guid]::NewGuid().ToString('N'))
$manage = Join-Path $PSScriptRoot '../deployment/Manage-Silver.ps1'
[IO.Directory]::CreateDirectory($fixture) | Out-Null
function Get-Service { param($Name, $ErrorAction) }  # Never consult real SCM.
try {
    $pin = 'a' * 40
    $state = @{release='v1.0.0';engine=@{commit=$pin}}
    $state | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $fixture 'active.json')
    @{candidate=$state;backup='previous'} | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $fixture 'pending.json')
    $status = (& $manage Status -Root $fixture 6>&1) -join "`n"
    if (!$status.Contains("Pinned engine: $pin") -or !$status.Contains("Pending engine: $pin")) {
        throw 'Status omitted engine identity'
    }
    $caught = $false
    try { & $manage Update -Root $fixture -EngineLock 'lonely-lock.json' }
    catch { if ($_ -notmatch 'Supply -EngineLock and -UtAgentRepository together') { throw }; $caught=$true }
    if (!$caught) { throw 'Update accepted an incomplete pair' }
    # The Status path imports the real updater functions without touching state.
    . $manage Status -Root $fixture 6>$null
    $Package = Join-Path $fixture 'payload.zip'
    $EngineLock = Join-Path $fixture 'pair.json'
    [IO.File]::WriteAllText($Package, 'not a real ZIP; must reject the lock before opening')
    $hash = (Get-FileHash -LiteralPath $Package).Hash
    [IO.File]::WriteAllText("$Package.sha256", $hash)
    $pair = @{schema='silver.engine-lock/1';silver_zip_sha256=('b'*64);engine_commit=$pin}
    $pair | ConvertTo-Json | Set-Content $EngineLock
    $commit = $null
    $caught = $false
    try { Stage-Release $false ([ref]$commit) }
    catch { if ($_ -notmatch 'ZIP digest mismatch') { throw }; $caught=$true }
    if (!$caught -or $commit) { throw 'Did not reject before extraction' }
    $pair.silver_zip_sha256 = $hash
    $pair | ConvertTo-Json | Set-Content $EngineLock
    if ((Read-PairLock $hash) -cne $pin) { throw 'Valid lock did not select exact engine pin' }
    $pair.engine_commit = 'main'
    $pair | ConvertTo-Json | Set-Content $EngineLock
    $caught = $false
    try { Read-PairLock $hash }
    catch { if ($_ -notmatch 'Invalid engine lock') { throw }; $caught=$true }
    if (!$caught) { throw 'Accepted mutable engine reference' }
    Write-Host 'PASS: active/pending status; Update parameter gate; early ZIP digest check; exact pin.'
} finally {
    if ([IO.Directory]::Exists($fixture)) { [IO.Directory]::Delete($fixture, $true) }
}

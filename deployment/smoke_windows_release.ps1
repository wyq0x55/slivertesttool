#Requires -Version 5.1
# Exercise the packaged deployment on a disposable GitHub-hosted Windows runner.
param([Parameter(Mandatory)][string]$Package, [Parameter(Mandatory)][string]$Python)

$ErrorActionPreference = 'Stop'
$env:Path = "$env:PGBIN;$env:Path"
$pg = Get-Service -Name 'postgresql-x64-*' | Select-Object -First 1
Set-Service -Name $pg.Name -StartupType Manual
Start-Service -Name $pg.Name
$env:PGPASSWORD = 'root' # GitHub Windows image's default test database password
foreach ($database in @('silver_deploy', 'silver_rollback')) {
    & createdb.exe -U postgres -h 127.0.0.1 $database
    if ($LASTEXITCODE -ne 0) { throw "Could not create $database." }
}

$root = Join-Path $env:ProgramData 'SilverDeploymentSmoke'
$tools = Join-Path $env:RUNNER_TEMP 'silver-setup'
Expand-Archive -LiteralPath $Package -DestinationPath $tools
$wrapper = Join-Path $tools 'WinSW.exe'
Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW.NET461.exe' -OutFile $wrapper
$manage = Join-Path $tools 'deployment\Manage-Silver.ps1'
$config = "DATABASE_URL=postgresql+psycopg2://postgres:root@127.0.0.1:5432/silver_deploy`n" +
    "SECRET_KEY=$([guid]::NewGuid().ToString('N'))`nRUNNER_BACKEND=mock`nHOST=127.0.0.1`nCOLLAB_HOST=127.0.0.1`n"

try {
    & $manage Initialize -Root $root -WinSWPath $wrapper
    [IO.File]::WriteAllText("$root\config\.env", $config)
    & $manage Install -Root $root -Package $Package -Python $Python -Collab
    $original = Get-Content -LiteralPath "$root\active.json" -Raw | ConvertFrom-Json
    # Adopt a pinned engine for an unchanged Silver ZIP.
    $engineRepo = Join-Path $tools 'test-engine'
    [IO.Directory]::CreateDirectory((Join-Path $engineRepo 'deployment')) | Out-Null
    Copy-Item (Join-Path $PSScriptRoot 'smoke_engine_adapter.ps1') (Join-Path $engineRepo 'deployment\Prepare-WindowsUpgrade.ps1')
    $pairFile = Join-Path $tools 'engine-lock.json'
    $first = 'a' * 40
    $second = 'b' * 40
    function Write-TestLock([string]$zip, [string]$commit) {
        @{schema='silver.engine-lock/1'; silver_zip_sha256=(Get-FileHash -LiteralPath $zip).Hash
          engine_commit=$commit} | ConvertTo-Json | Set-Content -LiteralPath $pairFile -Encoding UTF8
    }
    Write-TestLock $Package $first
    & $manage Update -Root $root -Package $Package -Python $Python -EngineLock $pairFile -UtAgentRepository $engineRepo
    $paired = Get-Content -LiteralPath "$root\active.json" -Raw | ConvertFrom-Json
    if ($paired.engine.commit -ne $first -or !$paired.collab -or $paired.checksum -ne $original.checksum) {
        throw 'Pair adoption did not bind the existing ZIP.'
    }
    [IO.File]::WriteAllText("$root\data\instance\smoke.txt", 'before update')

    # Two distinct packages exercise the version switch without building the wheels twice.
    $candidate = Join-Path $tools 'candidate.zip'
    Copy-Item -LiteralPath $Package -Destination $candidate
    $fixture = "import sys, zipfile; a = zipfile.ZipFile(sys.argv[1], 'a'); a.comment = b'upgrade smoke'; a.close()"
    & $Python -c $fixture $candidate
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the upgrade fixture.' }
    (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash | Set-Content -Encoding Ascii "$candidate.sha256"
    # An invalid pair must be rejected without stopping the old worker.
    $rejected = $false
    try { & $manage Update -Root $root -Package $candidate -Python $Python -EngineLock $pairFile -UtAgentRepository $engineRepo }
    catch {
        if ($_ -notmatch 'ZIP digest mismatch') { throw }
        $rejected = $true
    }
    if (!$rejected -or (Get-Service 'SilverTestPlatform-worker').Status -ne 'Running' -or
        (Test-Path "$root\pending.json") -or @(Get-ChildItem "$root\backups" -Directory).Count -ne 1) {
        throw 'Rejected update disturbed the active deployment.'
    }
    Write-TestLock $candidate $second
    & $manage Update -Root $root -Package $candidate -Python $Python -EngineLock $pairFile -UtAgentRepository $engineRepo
    $updated = Get-Content -LiteralPath "$root\active.json" -Raw | ConvertFrom-Json
    if ($updated.engine.commit -ne $second -or $updated.checksum -eq $original.checksum) { throw 'Upgrade did not switch releases.' }
    [IO.File]::WriteAllText("$root\data\instance\smoke.txt", 'after update')
    & $manage Stop -Root $root
    $snapshots = @(Get-ChildItem -LiteralPath "$root\backups" -Directory)
    $pairSnapshot = @($snapshots | Where-Object {
        $record = Get-Content (Join-Path $_.FullName 'release.json') -Raw | ConvertFrom-Json
        $record.PSObject.Properties['engine'] -and $record.engine.commit -eq $first
    })
    if ($snapshots.Count -ne 2 -or $pairSnapshot.Count -ne 1) { throw 'Expected a paired pre-upgrade snapshot.' }
    [IO.File]::WriteAllText("$root\config\.env", $config.Replace('silver_deploy', 'silver_rollback'))
    & $manage Rollback -Root $root -Backup $pairSnapshot[0].Name
    $restored = Get-Content -LiteralPath "$root\active.json" -Raw | ConvertFrom-Json
    if ($restored.engine.slot -ne $paired.engine.slot -or $restored.checksum -ne $original.checksum -or
        [IO.File]::ReadAllText("$root\data\instance\smoke.txt") -ne 'before update') {
        throw 'Rollback did not restore the original release and data.'
    }
    & $manage Status -Root $root
} catch {
    Get-ChildItem -LiteralPath "$root\logs" -Filter '*.log' -ErrorAction SilentlyContinue | ForEach-Object {
        Write-Host $_.Name
        Get-Content -LiteralPath $_.FullName -Tail 15
    }
    throw
} finally {
    Get-Service -Name 'SilverTestPlatform-*' -ErrorAction SilentlyContinue | Stop-Service -ErrorAction SilentlyContinue
}

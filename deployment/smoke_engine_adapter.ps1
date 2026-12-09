# Synthetic engine adapter for the Windows service smoke test, never shipped.
[CmdletBinding()]
param([string]$Repository, [string]$Commit, [string]$Destination, [string]$ResultPath, [string]$Python)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Destination) { throw 'Expected a fresh slot' }
$module = Join-Path $Destination 'src\ut_agent'
[IO.Directory]::CreateDirectory($module) | Out-Null
$main = @'
import json
import sys
from pathlib import Path

helper = Path(__file__).resolve()
if sys.argv[1:] == ["bridge", "configuration-options"]:
    print(json.dumps({"ok": True, "contract": "ut-agent.bridge/1",
                      "configuration_options": {"contract": "ut-agent.configuration-options/2"}}))
elif sys.argv[1:4] == ["bridge", "export-stubs", "--grouped"]:
    ready = Path(sys.argv[sys.argv.index("--unit-ready") + 1])
    assert ready.is_file() and helper.parents[2] in ready.parents
    print(json.dumps({"ok": True, "contract": "ut-agent.bridge/1",
                      "export": {"contract": "ut-agent.stub-export/2",
                                 "format": "winams-c", "link_scope": "stub-group"}}))
else:
    sys.exit(2)
'@
[IO.File]::WriteAllText((Join-Path $module '__main__.py'), $main)
[IO.File]::WriteAllText((Join-Path $module '__init__.py'), '')
& $Python -m venv --without-pip (Join-Path $Destination '.venv')
if ($LASTEXITCODE) { throw 'Test engine interpreter creation failed' }
$extractor = Join-Path $Destination 'test-extractor.bin'
[IO.File]::WriteAllText($extractor, 'fixture')
$ready = Join-Path $Destination 'ready.json'
[IO.File]::WriteAllText($ready, '{}')
@{commit=$Commit; root=$Destination; python=(Join-Path $Destination '.venv\Scripts\python.exe')
  extractor=$extractor; extractor_sha256=(Get-FileHash $extractor).Hash.ToLowerInvariant()
  smoke_unit_ready=$ready} | ConvertTo-Json | Set-Content -LiteralPath $ResultPath -Encoding UTF8

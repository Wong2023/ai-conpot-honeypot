param([ValidateRange(0,15)][int]$CaseIndex = 0)
$ErrorActionPreference = 'Stop'
$taskRoot = $PSScriptRoot
$pythonExe = Join-Path $taskRoot 'venv/Scripts/python.exe'
$testScript = Join-Path $taskRoot 'gguf_test.py'
& $pythonExe $testScript --case-index $CaseIndex
if ($LASTEXITCODE -ne 0) { throw 'The local GGUF test stopped. See the message above and the saved run folder.' }

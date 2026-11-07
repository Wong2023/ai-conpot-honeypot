param(
    [int]$Count = 1,
    [int]$Start = 0,
    [int]$Threads = 8,
    [int]$MaxNewTokens = 384,
    [int]$MaxSeconds = 300,
    [switch]$BaseOnly
)
$ErrorActionPreference = 'Stop'
$modelPython = Join-Path $PSScriptRoot 'venv/Scripts/python.exe'
$modelRunner = Join-Path $PSScriptRoot 'run_model.py'
$modelArguments = @('-u', $modelRunner, '--count', $Count, '--start', $Start, '--threads', $Threads,
    '--max-new-tokens', $MaxNewTokens, '--max-seconds', $MaxSeconds)
if ($BaseOnly) { $modelArguments += '--base-only' }
& $modelPython @modelArguments
exit $LASTEXITCODE

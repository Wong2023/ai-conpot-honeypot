[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$OutputDirectory, [Parameter(Mandatory=$true)][string]$TokenizerPath)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$output = [IO.Path]::GetFullPath($OutputDirectory)
if (-not $output.StartsWith((Join-Path $root 'data') + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Comparison output must be inside this checkout data directory.'
}
$tokenizer = [IO.Path]::GetFullPath($TokenizerPath)
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tokenizer).Hash.ToLowerInvariant() -ne '6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b') {
    throw 'Pinned tokenizer verification failed.'
}
if (Test-Path -LiteralPath (Join-Path $output 'hosted-budget.json')) { throw 'Refusing to reset/reuse a previous hosted-attempt budget.' }
[IO.Directory]::CreateDirectory($output) | Out-Null
$compose = Join-Path $PSScriptRoot 'compose.process-comparison.yml'
$sampling = $null
function CheckedDocker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed with exit code $LASTEXITCODE" }
}
try {
    & (Join-Path $PSScriptRoot 'stop_development.ps1') -ReportPath (Join-Path $output 'before-shutdown.json')
    CheckedDocker build -f (Join-Path $root 'Dockerfile.process-comparison') -t aihoneypot-process-comparison:20261031 $root
    CheckedDocker compose -f $compose up -d ollama
    $sampling = Start-Job -ArgumentList $output -ScriptBlock {
        param($destination)
        while (-not (Test-Path -LiteralPath (Join-Path $destination 'stop-sampling'))) {
            $sample = & docker stats --no-stream --format '{{json .}}' aiconpot-process-comparison-ollama-1
            @{time=[DateTime]::UtcNow.ToString('o');sample=$sample} | ConvertTo-Json -Compress | Add-Content -LiteralPath (Join-Path $destination 'resources.ndjson')
            Start-Sleep -Seconds 3
        }
    }
    foreach ($provider in @('preflight','openai','ollama')) {
        $arguments = @('run','--rm','--name',"aiconpot-process-$provider-runner",'--network','aiconpot-process-comparison_default',
            '--mount',"type=bind,source=$root,target=/workspace,readonly",'--mount',"type=bind,source=$output,target=/results",'--mount',"type=bind,source=$tokenizer,target=/tokenizer.json,readonly",
            '--mount','type=volume,source=aihoneypot_local_model_downloads,target=/models,readonly',
            '-w','/workspace','-e','PYTHONDONTWRITEBYTECODE=1','-e','CONPOT_DISABLE_PHYSICS_THREAD=1','-e','AI_SESSION_SUMMARIES=0','-e','AI_SIM_AUTOSTART=0')
        if ($provider -in @('preflight','openai')) { $arguments += @('--env-file',(Join-Path $root '.env.api')) }
        else { $arguments += @('-e','OPENAI_API_KEY=') }
        $arguments += @('aihoneypot-process-comparison:20261031','-m','migration.compare_process_models','--provider',$provider,'--output','/results','--tokenizer','/tokenizer.json')
        CheckedDocker @arguments
    }
}
finally {
    foreach ($name in @('aiconpot-process-preflight-runner','aiconpot-process-openai-runner','aiconpot-process-ollama-runner')) {
        $exists = & docker ps -aq --filter "name=^/$name$"
        if ($exists) { & docker stop --time 5 $name | Out-Null }
    }
    New-Item -ItemType File -Path (Join-Path $output 'stop-sampling') -Force | Out-Null
    if ($sampling) { Stop-Job $sampling; Remove-Job $sampling }
    & (Join-Path $PSScriptRoot 'stop_development.ps1') -ReportPath (Join-Path $output 'after-shutdown.json')
    foreach ($port in @(21434,28080,25020,2102)) {
        $client = [Net.Sockets.TcpClient]::new()
        try {
            $task = $client.ConnectAsync('127.0.0.1',$port)
            if ($task.Wait(500) -and $client.Connected) { throw "Comparison/application endpoint still open: $port" }
        } catch [AggregateException] { } finally { $client.Dispose() }
    }
}

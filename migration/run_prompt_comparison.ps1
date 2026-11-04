[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [Parameter(Mandatory=$true)][string]$TokenizerPath,
    [string]$CredentialFile = '',
    [switch]$PreflightOnly,
    [switch]$HostedOnly
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$output = [IO.Path]::GetFullPath($OutputDirectory)
$tokenizer = [IO.Path]::GetFullPath($TokenizerPath)
if (-not $output.StartsWith((Join-Path $root 'data') + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Output must be a new directory inside this checkout data directory.'
}
if (Test-Path -LiteralPath $output) { throw 'Refusing to reuse a run or reset a budget.' }
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tokenizer).Hash.ToLowerInvariant() -ne '6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b') {
    throw 'Pinned tokenizer mismatch.'
}
if (-not $CredentialFile) { $CredentialFile = Join-Path $root '.env.api' }
$image = 'aihoneypot-process-comparison:20261031'
$compose = Join-Path $PSScriptRoot 'compose.prompt-comparison.yml'
$project = 'aiconpot-prompt-' + ([guid]::NewGuid().ToString('N').Substring(0,12))
$createdService = $false
$runnerNames = [Collections.Generic.List[string]]::new()
$sampling = $null
$lock = $null

function Write-Json([string]$Path, $Value) {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $Path)) | Out-Null
    $tempPath = $Path + '.tmp'
    [IO.File]::WriteAllText($tempPath, ($Value | ConvertTo-Json -Depth 25), [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($tempPath, $Path, $true)
}
function Checked-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw 'Docker operation failed; no automatic retry.' }
}
function Read-Memory {
    $os = Get-CimInstance Win32_OperatingSystem
    return [long]$os.FreePhysicalMemory * 1024
}
function Inventory {
    $items = @()
    $ids = @(& docker ps -aq)
    if ($LASTEXITCODE -ne 0) { throw 'Docker inventory failed.' }
    foreach ($id in $ids) {
        $info = & docker inspect --format '{{json .State}}|{{json .HostConfig.RestartPolicy}}|{{.Name}}' $id
        if ($LASTEXITCODE -ne 0) { throw 'Docker state inspection failed.' }
        $items += @{id=$id; state=$info}
    }
    return ,$items
}
function Invoke-Runner([string]$Provider) {
    if ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $deadline) { throw 'Overall deadline reached.' }
    $name = "$project-$Provider"
    $runnerNames.Add($name)
    $network = if ($Provider -eq 'ollama') { "${project}_default" } elseif ($Provider -eq 'openai') { 'bridge' } else { 'none' }
    $arguments = @('run','--rm','--name',$name,'--cpus','2','--network',$network,
        '--mount',"type=bind,source=$root,target=/workspace,readonly",
        '--mount',"type=bind,source=$output,target=/results",
        '--mount',"type=bind,source=$tokenizer,target=/tokenizer.json,readonly",
        '-w','/workspace','-e','PYTHONDONTWRITEBYTECODE=1','-e','CONPOT_DISABLE_PHYSICS_THREAD=1',
        '-e','AI_SESSION_SUMMARIES=0','-e','AI_SIM_AUTOSTART=0')
    if (-not $HostedOnly) { $arguments += @('--mount','type=volume,source=aihoneypot_local_model_downloads,target=/models,readonly') }
    if ($Provider -eq 'openai') { $arguments += @('--env-file',$CredentialFile) }
    else { $arguments += @('-e','OPENAI_API_KEY=') }
    $arguments += @($image,'-m','migration.compare_prompt_models','--provider',$Provider,
        '--output','/results','--tokenizer','/tokenizer.json')
    Checked-Docker @arguments
}

try {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $output)) | Out-Null
    # Kernel-held exclusive study lock survives neither crashes nor reboots.
    $lockPath = Join-Path $root 'data/prompt-comparison.lock'
    $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    [IO.Directory]::CreateDirectory($output) | Out-Null
    $before = Inventory
    Write-Json (Join-Path $output 'containers-before.json') $before
    $imageId = & docker image inspect $image --format '{{.Id}}'
    if ($LASTEXITCODE -ne 0) { throw 'Existing comparison image is required; no implicit pull or install.' }
    $ollamaImage = $null
    if (-not $HostedOnly) {
        $ollamaImage = & docker image inspect 'ollama/ollama:0.40.8' --format '{{.Id}}'
        if ($LASTEXITCODE -ne 0) { throw 'Existing Ollama image is required.' }
    }
    $start = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $deadline = $start + 7200
    $providers = if ($HostedOnly) { @('openai') } else { @('openai','ollama') }
    Write-Json (Join-Path $output 'launch.json') @{start_epoch=$start; deadline_epoch=$deadline; project=$project; runner_image=$imageId; ollama_image=$ollamaImage; preflight_only=[bool]$PreflightOnly; providers=@($providers)}
    if ($HostedOnly) {
        Write-Json (Join-Path $output 'ollama/report.json') @{provider='ollama';status='excluded';stop_reason='hosted_only_requested';qualified=$false;attempts=0;development=@{};confirmation=@{}}
    }
    $available = Read-Memory
    Write-Json (Join-Path $output 'host-memory.json') @{time=$start; available_bytes=$available; low_count=0}
    $sampling = Start-Job -ArgumentList $output -ScriptBlock {
        param($destination)
        $lowCount = 0
        while (-not (Test-Path -LiteralPath (Join-Path $destination 'stop-monitor'))) {
            $available = [long](Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).FreePhysicalMemory * 1024
            $lowCount = if ($available -lt 1GB) { $lowCount + 1 } else { 0 }
            $sample = @{time=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); available_bytes=$available; low_count=$lowCount}
            $path = Join-Path $destination 'host-memory.json'
            [IO.File]::WriteAllText($path + '.sample', ($sample | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
            [IO.File]::Move($path + '.sample', $path, $true)
            Add-Content -LiteralPath (Join-Path $destination 'host-memory.ndjson') -Value ($sample | ConvertTo-Json -Compress)
            Start-Sleep -Seconds 5
        }
    }
    Invoke-Runner 'preflight'
    if (-not $PreflightOnly) {
        Invoke-Runner 'openai'
        $apiReport = Get-Content -Raw -LiteralPath (Join-Path $output 'openai/report.json') | ConvertFrom-Json
        if ($apiReport.status -ne 'complete') {
            if (-not $HostedOnly) { Write-Json (Join-Path $output 'ollama/report.json') @{provider='ollama';status='incomplete';stop_reason='not_started_after_api_stop';qualified=$false;attempts=0;development=@{};confirmation=@{}} }
            Invoke-Runner 'report'
            throw 'API experiment incomplete; stopping the live experiment.'
        }
        if (-not $HostedOnly) {
        $available = Read-Memory
        Write-Json (Join-Path $output 'local-admission.json') @{available_bytes=$available; required_bytes=6GB; admitted=($available -ge 6GB)}
        if ($available -lt 6GB) {
            Write-Json (Join-Path $output 'ollama/report.json') @{provider='ollama';status='incomplete';stop_reason='local_admission_below_6GiB';qualified=$false;attempts=0;development=@{};confirmation=@{}}
        } else {
            # Only the study's service is created; all cached model mounts are read-only.
            $createdService = $true
            Checked-Docker compose -p $project -f $compose up -d --no-build ollama
            $ready = $false
            for ($i=0; $i -lt 12; $i++) {
                $id = & docker compose -p $project -f $compose ps -q ollama
                & docker exec $id ollama list 2>$null | Out-Null
                if ($LASTEXITCODE -eq 0) { $ready=$true; break }
                Start-Sleep -Seconds 2
            }
            if (-not $ready) { throw 'Dedicated Ollama service did not become ready.' }
            Invoke-Runner 'ollama'
        }
        }
    }
    Invoke-Runner 'report'
} catch {
    if (Test-Path -LiteralPath $output) {
        Write-Json (Join-Path $output 'launcher-status.json') @{status='incomplete';error_type=$_.Exception.GetType().Name;message=$_.Exception.Message}
    }
    throw
} finally {
    # Never call stop_development, stop unrelated containers, or remove volumes.
    foreach ($name in $runnerNames) {
        $id = & docker ps -aq --filter "name=^/$name$"
        if ($id) { & docker stop --time 5 $id | Out-Null }
    }
    if ($createdService) { & docker compose -p $project -f $compose down --timeout 5 | Out-Null }
    if ($sampling) { Stop-Job $sampling; Remove-Job $sampling }
    if (Test-Path -LiteralPath $output) {
        $after = Inventory
        Write-Json (Join-Path $output 'containers-after.json') $after
        $preserved = @($before | Where-Object { $old=$_; -not ($after | Where-Object { $_.id -eq $old.id -and $_.state -eq $old.state }) }).Count -eq 0
        Write-Json (Join-Path $output 'cleanup.json') @{existing_containers_unchanged=$preserved; project=$project}
    }
    if ($lock) { $lock.Dispose() }
}

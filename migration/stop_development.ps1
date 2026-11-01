[CmdletBinding()]
param([string]$ReportPath)
$ErrorActionPreference = 'Stop'
$ids = @(& docker ps -aq)
if ($LASTEXITCODE -ne 0) { throw 'Docker is unavailable; shutdown could not be verified.' }
$records = @()
foreach ($id in $ids) {
    $line = & docker inspect --format '{{.Id}}|{{.Name}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.HostConfig.RestartPolicy.Name}}|{{.State.Status}}' $id
    if ($LASTEXITCODE -ne 0) { throw "Cannot inspect container $id" }
    $parts = $line.Split('|')
    $project, $service = $parts[2], $parts[3]
    $owned = $project -eq 'aihoneypot' -or $project -like 'aiconpot-*' -or $project -eq 'conpot1-qualification'
    $app = $service -in @('aiconpot', 'conpot', 'conpot-original', 'original')
    $comparisonModel = $project -eq 'aiconpot-process-comparison' -and $service -eq 'ollama'
    if ($owned -and ($app -or $comparisonModel)) {
        & docker update --restart=no $id | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Cannot disable restart for $($parts[1])" }
        & docker stop --time 10 $id | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Cannot stop $($parts[1])" }
        $after = & docker inspect --format '{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}' $id
        if ($after -ne 'false|no') { throw "Shutdown verification failed: $($parts[1])" }
        $records += [pscustomobject]@{ id=$id; name=$parts[1]; previous_restart=$parts[4]; previous_state=$parts[5]; running=$false; restart='no' }
    }
}
if ($ReportPath) {
    $destination = [IO.Path]::GetFullPath($ReportPath)
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination)) | Out-Null
    @{ verified_at=[DateTime]::UtcNow.ToString('o'); containers=$records } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $destination -Encoding utf8
}
Write-Host "Verified $($records.Count) project application/model containers stopped with restart disabled."

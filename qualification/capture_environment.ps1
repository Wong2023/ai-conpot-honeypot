param([Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference = 'Stop'
$qualificationInfo = docker info --format '{{json .}}' | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Docker information unavailable' }
$qualificationRows = @()
$qualificationIds = @(docker ps -aq --filter 'label=com.docker.compose.project=conpot1-qualification')
$qualificationNormal = @('aiconpot-honeypot','conpot-original','conpot-kibana','conpot-elasticsearch','conpot-logstash','aihoneypot-ollama-1')
foreach ($qualificationIdentity in ($qualificationIds + $qualificationNormal)) {
    $qualificationItem = docker inspect $qualificationIdentity | ConvertFrom-Json | Select-Object -First 1
    if ($LASTEXITCODE -ne 0) { throw "Inspection failed: $qualificationIdentity" }
    $qualificationRows += [ordered]@{
        id = $qualificationItem.Id
        name = $qualificationItem.Name
        image_id = $qualificationItem.Image
        configured_image = $qualificationItem.Config.Image
        compose_project = $qualificationItem.Config.Labels.'com.docker.compose.project'
        compose_service = $qualificationItem.Config.Labels.'com.docker.compose.service'
        state = $qualificationItem.State.Status
        health = $qualificationItem.State.Health.Status
        cpu_set = $qualificationItem.HostConfig.CpusetCpus
        cpu_quota_nano = $qualificationItem.HostConfig.NanoCpus
        memory_limit = $qualificationItem.HostConfig.Memory
        device_requests = $qualificationItem.HostConfig.DeviceRequests
        devices = $qualificationItem.HostConfig.Devices
        mounts = $qualificationItem.Mounts
        ports = $qualificationItem.NetworkSettings.Ports
        networks = @($qualificationItem.NetworkSettings.Networks.PSObject.Properties.Name)
    }
}
$qualificationSnapshot = [ordered]@{
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    docker_version = $qualificationInfo.ServerVersion
    docker_memory_bytes = $qualificationInfo.MemTotal
    docker_logical_cpus = $qualificationInfo.NCPU
    os = $qualificationInfo.OperatingSystem
    containers = $qualificationRows
}
$qualificationSnapshot | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $OutputPath -Encoding utf8
Write-Output "Saved selected resource/identity metadata to $OutputPath (no environment variables)."

[CmdletBinding()]
param(
    [switch]$HoneypotOnly,
    [switch]$WithOriginal,
    [switch]$NoBuild,
    [ValidateRange(1, 86400)][int]$WaitTimeout = 1800
)

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if ($HoneypotOnly -and $WithOriginal) { throw '-HoneypotOnly and -WithOriginal cannot be combined.' }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Install Docker Desktop with Compose 2.24 or newer, then rerun this script.'
    }
    $engine = & docker info --format '{{.OSType}}'
    if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux') {
        throw 'Start Docker Desktop and enable its Linux engine, then rerun this script.'
    }
    $composeVersion = & docker compose version --short
    if ($LASTEXITCODE -ne 0 -or $composeVersion -notmatch '^v?(\d+)\.(\d+)') {
        throw 'Docker Compose 2.24 or newer is required.'
    }
    if ([int]$Matches[1] -lt 2 -or ([int]$Matches[1] -eq 2 -and [int]$Matches[2] -lt 24)) {
        throw "Docker Compose 2.24 or newer is required (found $composeVersion)."
    }
    $composeFiles = @('compose', '-f', 'docker-compose.yml', '-f', 'docker-compose.local.yml')
    function Invoke-LocalCompose {
        & docker @composeFiles @args
        if ($LASTEXITCODE -ne 0) {
            throw "Docker Compose failed (exit $LASTEXITCODE). Existing model files and application data are retained."
        }
    }
    Invoke-LocalCompose config --quiet
    Write-Host 'Starting the local-model honeypot. First run builds images and downloads the 2 GB model.'
    Write-Host 'Model setup progress: docker compose -f docker-compose.yml -f docker-compose.local.yml logs -f model-init'
    $upArguments = @('up', '-d', '--wait', '--wait-timeout', "$WaitTimeout")
    if (-not $NoBuild) { $upArguments += '--build' }
    $upArguments += 'aiconpot'
    if (-not $HoneypotOnly) {
        $upArguments += @('elasticsearch', 'logstash', 'kibana')
    }
    if ($WithOriginal) { $upArguments += 'conpot-original' }
    Invoke-LocalCompose @upArguments
    Invoke-LocalCompose run --rm --no-deps --entrypoint python model-init /opt/local-model/check.py
    if (-not $HoneypotOnly) {
        Invoke-LocalCompose run --rm --no-deps dashboard-importer
    }
    Write-Host 'Local model and honeypot are ready. HMI host address:'
    Invoke-LocalCompose port aiconpot 9999
    if (-not $HoneypotOnly) {
        Write-Host 'Kibana host address (open Dashboards):'
        Invoke-LocalCompose port kibana 5601
    }
    Write-Host 'To stop while keeping data: docker compose -f docker-compose.yml -f docker-compose.local.yml down'
}
catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
finally {
    Pop-Location
}

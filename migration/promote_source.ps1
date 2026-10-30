param(
    [Parameter(Mandatory=$true)][string]$Destination,
    [Parameter(Mandatory=$true)][string]$BackupDirectory,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
$sourceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\')
$destinationRoot = [IO.Path]::GetFullPath($Destination).TrimEnd('\')
$backupRoot = [IO.Path]::GetFullPath($BackupDirectory).TrimEnd('\')
if ($sourceRoot -eq $destinationRoot) { throw 'Source and destination must differ' }
if (-not (Test-Path -LiteralPath (Join-Path $destinationRoot '.git'))) { throw 'Destination is not a Git checkout' }
if (-not (Test-Path -LiteralPath (Join-Path $backupRoot 'primary-source-before.zip'))) { throw 'Source backup is required' }
function Is-Protected([string]$name) {
    return $name -eq 'AGENTS.md' -or $name -eq '.env' -or $name -match '^(data|artifacts|\.git|\.codex|\.agents)(/|$)'
}
function Checked-Target([string]$name) {
    $path = [IO.Path]::GetFullPath((Join-Path $destinationRoot $name))
    if (-not $path.StartsWith($destinationRoot + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Target escaped destination checkout' }
    $ancestor = $path
    while ($ancestor -and $ancestor.StartsWith($destinationRoot, [StringComparison]::OrdinalIgnoreCase)) {
        if ((Test-Path -LiteralPath $ancestor) -and ((Get-Item -LiteralPath $ancestor).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "Refusing reparse point in target ancestry: $name" }
        if ($ancestor -eq $destinationRoot) { break }
        $ancestor = [IO.Path]::GetDirectoryName($ancestor)
    }
    return $path
}
$sourcePaths = @(& git -C $sourceRoot ls-files --cached --others --exclude-standard | Sort-Object -Unique)
if ($LASTEXITCODE -ne 0) { throw 'Cannot inventory source checkout' }
$destinationTracked = @(& git -C $destinationRoot ls-files)
$sourceDeleted = @(& git -C $sourceRoot -c core.autocrlf=false diff --name-only --diff-filter=D)
$copy = @()
foreach ($name in $sourcePaths) {
    if (Is-Protected $name) { continue }
    $src = Join-Path $sourceRoot $name
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { continue }
    $dst = Checked-Target $name
    $sourceHash = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash
    $oldHash = if (Test-Path -LiteralPath $dst -PathType Leaf) { (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash } else { $null }
    if ($sourceHash -ne $oldHash) { $copy += [pscustomobject]@{path=$name; previous_sha256=$oldHash; sha256=$sourceHash} }
}
$remove = @()
foreach ($name in $sourceDeleted) {
    if ((Is-Protected $name) -or ($name -notin $destinationTracked)) { continue }
    $dst = Checked-Target $name
    if (Test-Path -LiteralPath $dst -PathType Leaf) { $remove += [pscustomobject]@{path=$name; previous_sha256=(Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash} }
}
$manifest = [pscustomobject]@{source=$sourceRoot; destination=$destinationRoot; prepared_at=[DateTime]::UtcNow.ToString('o'); applied=$false; copied=$copy; removed=$remove; protected=@('AGENTS.md','.env','data/','artifacts/','.git/','.codex/','.agents/')}
$manifestPath = Join-Path $backupRoot $(if ($Apply) {'source-promotion-applied.json'} else {'source-promotion-preview.json'})
if ($Apply -and (Test-Path -LiteralPath $manifestPath)) { throw 'An applied promotion manifest already exists' }
function Write-ManifestNew([string]$path, [object]$value) {
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes(($value | ConvertTo-Json -Depth 8) + [Environment]::NewLine)
    $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}
function Write-PromotionProgress([string]$operation, [string]$status, [object]$item) {
    $record = [ordered]@{time=[DateTime]::UtcNow.ToString('o'); operation=$operation; status=$status; path=$item.path; previous_sha256=$item.previous_sha256; sha256=$item.sha256}
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes(($record | ConvertTo-Json -Compress) + [Environment]::NewLine)
    $stream = [IO.File]::Open($progressPath, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}
if ($Apply) {
    $intentPath = Join-Path $backupRoot 'source-promotion-intent.json'
    $progressPath = Join-Path $backupRoot 'source-promotion-progress.ndjson'
    if ((Test-Path -LiteralPath $intentPath) -or (Test-Path -LiteralPath $progressPath)) {
        throw 'An earlier promotion intent/progress exists; reconcile it before another apply'
    }
    # Persist the complete recovery plan before any destination file changes.
    Write-ManifestNew $intentPath $manifest
    foreach ($item in $copy) {
        Write-PromotionProgress 'copy' 'started' $item
        try {
            $dst = Checked-Target $item.path
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dst)) | Out-Null
            Copy-Item -LiteralPath (Join-Path $sourceRoot $item.path) -Destination $dst
            if ((Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash -ne $item.sha256) { throw "Copy verification failed: $($item.path)" }
            Write-PromotionProgress 'copy' 'verified' $item
        } catch {
            Write-PromotionProgress 'copy' 'failed' $item
            throw
        }
    }
    foreach ($item in $remove) {
        Write-PromotionProgress 'remove' 'started' $item
        try {
            Remove-Item -LiteralPath (Checked-Target $item.path)
            Write-PromotionProgress 'remove' 'verified' $item
        } catch {
            Write-PromotionProgress 'remove' 'failed' $item
            throw
        }
    }
    $manifest.applied = $true
    Write-ManifestNew $manifestPath $manifest
} else {
    $manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $manifestPath -Encoding utf8
}
[pscustomobject]@{applied=[bool]$Apply; copied=$copy.Count; removed=$remove.Count; manifest=$manifestPath} | ConvertTo-Json

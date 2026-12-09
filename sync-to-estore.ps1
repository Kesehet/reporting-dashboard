# Sync the reporting-dashboard source folders into a local eStore checkout.
[CmdletBinding()]
param(
    [string]$Destination = (Join-Path $env:USERPROFILE 'source\repos\eStore')
)

$ErrorActionPreference = 'Stop'
$Source = $PSScriptRoot
$Folders = @('api-server', 'tests', 'src')

function Invoke-Git {
    param([string]$Repo, [string[]]$Arguments)
    $output = & git -C $Repo @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Git failed in $Repo (exit $LASTEXITCODE): $($Arguments -join ' ')"
    }
    $output
}

try {
    $Source = (Resolve-Path -LiteralPath $Source).Path
    $Destination = (Resolve-Path -LiteralPath $Destination).Path

    foreach ($repo in @($Source, $Destination)) {
        $root = Invoke-Git $repo @('rev-parse', '--show-toplevel')
        if ((Resolve-Path -LiteralPath $root).Path -ne $repo) {
            throw "Expected a Git repository root: $repo"
        }
    }
    if ($Source -eq $Destination -or
        $Destination.StartsWith($Source + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $Source.StartsWith($Destination + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Source and destination must be separate, non-nested repositories.'
    }

    $branch = Invoke-Git $Source @('branch', '--show-current')
    if ($branch -ne 'main') {
        throw 'Switch reporting-dashboard to main before running this script.'
    }
    if (@(Invoke-Git $Source @('status', '--porcelain', '--untracked-files=no')).Count -gt 0) {
        throw 'reporting-dashboard has tracked local changes. Commit or stash them first.'
    }

    Write-Host 'Pulling reporting-dashboard main...'
    Invoke-Git $Source @('pull', '--ff-only', 'origin', 'main') | Out-Host
    $head = Invoke-Git $Source @('rev-parse', 'HEAD')
    $remote = Invoke-Git $Source @('rev-parse', 'FETCH_HEAD')
    if ($head -ne $remote) {
        throw 'Local main does not match the pulled remote commit. Sync aborted.'
    }

    $sourceFiles = @(Invoke-Git $Source (@('-c', 'core.quotepath=false', 'ls-files', '--') + $Folders))
    $destFiles = @(Invoke-Git $Destination (@('-c', 'core.quotepath=false', 'ls-files', '--') + $Folders))
    $sourceSet = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($file in $sourceFiles) {
        [void]$sourceSet.Add($file)
        $path = Join-Path $Source $file
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Expected a source file: $file"
        }
    }
    foreach ($folder in $Folders) {
        if (-not ($sourceFiles | Where-Object { $_.StartsWith("$folder/") } | Select-Object -First 1)) {
            throw "No tracked files found in $folder. Sync aborted."
        }
    }

    # Delete stale tracked files only; leave unrelated untracked files alone.
    $removed = 0
    foreach ($file in ($destFiles | Sort-Object -Unique)) {
        if (-not $sourceSet.Contains($file)) {
            $path = Join-Path $Destination $file
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                Remove-Item -LiteralPath $path -Force
                Write-Host "DELETE $file"
                $removed++
            }
        }
    }

    # Compare actual contents, not timestamps. Overwrite only differing files.
    $copied = 0
    $unchanged = 0
    foreach ($file in $sourceFiles) {
        $from = Join-Path $Source $file
        $to = Join-Path $Destination $file
        if (Test-Path -LiteralPath $to -PathType Container) {
            # Only remove an empty directory when a file replaced it upstream.
            if (@(Get-ChildItem -LiteralPath $to -Force).Count -gt 0) {
                throw "Destination path conflict (nonempty directory): $file"
            }
            Remove-Item -LiteralPath $to -Force
        }
        if ((Test-Path -LiteralPath $to -PathType Leaf) -and
            ((Get-FileHash -LiteralPath $from -Algorithm SHA256).Hash -eq
             (Get-FileHash -LiteralPath $to -Algorithm SHA256).Hash)) {
            $unchanged++
            continue
        }
        $parent = Split-Path -Parent $to
        if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        Copy-Item -LiteralPath $from -Destination $to -Force
        if ((Get-FileHash -LiteralPath $from -Algorithm SHA256).Hash -ne
            (Get-FileHash -LiteralPath $to -Algorithm SHA256).Hash) {
            throw "Copy verification failed: $file"
        }
        Write-Host "COPY   $file"
        $copied++
    }

    Write-Host ""
    Write-Host "Sync complete: $copied copied, $removed deleted, $unchanged unchanged." -ForegroundColor Green
    Write-Host "Source commit: $head"
    Write-Host 'eStore changes are not staged or committed.'
    Invoke-Git $Destination (@('status', '--short', '--') + $Folders) | Out-Host
    exit 0
}
catch {
    Write-Host "Sync failed: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

# Explicit, authenticated Windows deployment. No dashboard login or API key.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ComputerName,
    [Parameter(Mandatory)][string]$Destination,
    [Parameter(Mandatory)][ValidateSet('dev','qa','prod')][string]$Environment
)
$ErrorActionPreference = 'Stop'
$source = Join-Path (Split-Path -Parent $PSScriptRoot) 'dist'
$files = @("${Environment}_serve.exe", "${Environment}_cache_gen.exe", "${Environment}_csvLoader.exe")

# Do not stop a host until all local files and the exact existing share have
# been verified. Never mirror/delete remote content or overwrite configuration.
if ($Destination -notmatch '^\\\\([^\\]+)\\[^\\]+(?:\\.*)?$' -or $Matches[1] -ine $ComputerName) {
    throw 'Destination must be a UNC folder on the specified ComputerName.'
}
if ($Destination -match '[*?]' -or ($Destination -split '\\') -contains '..') {
    throw 'Destination must be a literal UNC folder without traversal.'
}
if (-not (Test-Path -LiteralPath $Destination -PathType Container)) {
    throw "Deployment folder is unavailable: $Destination"
}
foreach ($file in $files) {
    $path = Join-Path $source $file
    if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -le 0) {
        throw "Missing build artifact: $path"
    }
}

Write-Host "Requesting graceful shutdown on $ComputerName..."
Invoke-Command -ComputerName $ComputerName -ErrorAction Stop -ArgumentList $Environment -ScriptBlock {
    param($deploymentEnvironment)
    $ErrorActionPreference = 'Stop'
    $expectedName = "${deploymentEnvironment}_serve"
    $publicPort = 5000
    $managementPort = 5011
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop)
    $public = @($listeners | Where-Object LocalPort -eq $publicPort)
    $management = @($listeners | Where-Object LocalPort -eq $managementPort)
    $processes = @(Get-Process -Name $expectedName -ErrorAction SilentlyContinue)
    if (-not $public -and -not $management -and -not $processes) {
        Write-Host 'Server already stopped.'
        return
    }
    if (-not $public -or -not $management -or -not $processes) {
        throw 'The expected server/control listener is not ready. Stop this build manually before copying.'
    }
    $publicOwners = @($public | Select-Object -ExpandProperty OwningProcess -Unique)
    $controlOwners = @($management | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($publicOwners.Count -ne 1 -or $controlOwners.Count -ne 1 -or
        $publicOwners[0] -ne $controlOwners[0] -or
        $management.LocalAddress -contains '0.0.0.0' -or
        @($management | Where-Object LocalAddress -ne '127.0.0.1').Count -gt 0 -or
        $publicOwners[0] -notin $processes.Id) {
        throw 'Control listener does not belong to the expected dashboard executable.'
    }
    $result = Invoke-WebRequest -Uri "http://127.0.0.1:$managementPort/internal/shutdown" -Method GET -UseBasicParsing -TimeoutSec 10
    if ($result.StatusCode -ne 204) {
        throw "Unexpected shutdown response: $($result.StatusCode)"
    }
    # A PyInstaller one-file executable can have parent and child processes.
    # Wait for the entire expected image to close, not merely the HTTP socket.
    $deadline = (Get-Date).AddSeconds(60)
    do {
        $stillRunning = @(Get-Process -Name $expectedName -ErrorAction SilentlyContinue)
        $remainingListeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
            Where-Object { $_.LocalPort -in @($publicPort, $managementPort) })
        if (-not $stillRunning -and -not $remainingListeners) { return }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $deadline)
    throw 'Server did not fully stop, or was restarted by a supervisor. No deployment copy will be attempted.'
}
Write-Host 'Server stopped. Copying selected executables...'
& robocopy $source $Destination @files /IS /IT /COPY:DAT /NP /R:2 /W:2
$robocopyResult = $LASTEXITCODE
if ($robocopyResult -ge 8) {
    throw "Robocopy failed (exit $robocopyResult). Server may still be stopped."
}
foreach ($file in $files) {
    $destinationFile = Join-Path $Destination $file
    if ((Get-FileHash -LiteralPath (Join-Path $source $file) -Algorithm SHA256).Hash -ne
        (Get-FileHash -LiteralPath $destinationFile -Algorithm SHA256).Hash) {
        throw "Deployment hash verification failed: $file. Server may still be stopped."
    }
}
Write-Host "Deployment copy verified. Start $Environment serve executable when ready."

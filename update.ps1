# Updates this folder to the newest version on GitHub. run.bat calls it at every start.
# It only adds and replaces the macro's own files: config.json, logs and screenshots are not
# on GitHub, so your settings stay. Any problem (no internet, GitHub down) skips the update.
param([string]$Repo)

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
if (-not $Repo) { exit 0 }
# The owner's working copy is a git repository: it is the source, never overwritten.
if (Test-Path (Join-Path $here ".git")) { exit 0 }

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $headers = @{ "User-Agent" = "animon-shiny-hunter-updater" }
    $latest = (Invoke-RestMethod "https://api.github.com/repos/$Repo/commits/main" -Headers $headers -TimeoutSec 10).sha
    $versionFile = Join-Path $here ".version"
    $current = if (Test-Path $versionFile) { (Get-Content $versionFile -Raw).Trim() } else { "" }
    if ($latest -eq $current) { exit 0 }

    Write-Host "Updating to the newest version..."
    $temp = Join-Path $env:TEMP ("animon-update-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $temp | Out-Null
    try {
        $zip = Join-Path $temp "update.zip"
        Invoke-WebRequest "https://github.com/$Repo/archive/$latest.zip" -OutFile $zip -Headers $headers -TimeoutSec 120 -UseBasicParsing
        Expand-Archive $zip -DestinationPath $temp
        $source = Get-ChildItem $temp -Directory | Select-Object -First 1
        if (-not (Test-Path (Join-Path $source.FullName "main.py"))) { throw "the download has no main.py" }
        Copy-Item (Join-Path $source.FullName "*") $here -Recurse -Force
        Set-Content $versionFile $latest -Encoding ascii
        Write-Host "Updated."
        exit 2                                   # run.bat restarts: it may have changed too
    } finally {
        Remove-Item $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
} catch {
    Write-Host "Could not check for updates ($($_.Exception.Message)). Starting the current version."
}
exit 0

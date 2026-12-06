# 3_deploy_to_server.ps1 - STEP 3 of 3: deploy the package from the PC to the server.
#
# On the SERVER (Remote Desktop with the PC's drive C: shared - 2_make_package.ps1 writes
# C:\download\deploy_server.rdp that shares it), in a NORMAL PowerShell window
# (Start > PowerShell - NOT "Run as administrator": an Administrator window cannot read \\tsclient):
#
#   powershell -ExecutionPolicy Bypass -File \\tsclient\C\download\3_deploy_to_server.ps1
#
# What it does:
#   1. checks the window is a normal one and that the server sees the PC's C:\download
#   2. shows the package files and compares the package build with the build running now
#   3. runs server_deploy.ps1 from the package: copy to the server's C:\download\deploy_<time>,
#      Administrator window (answer Yes), backup, deploy, IIS, checks, rollback offer
#
# The deploy log is in the server's C:\download\deploy_<time>\deploy_log.txt.

param([string]$Source = "\\tsclient\C\download",
      [string]$Domain = "app.titaniumanalyses.com",
      [string]$AppDir = "C:\apps\extreme_analytics_lab",
      [switch]$Yes)

$ErrorActionPreference = "Continue"
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Fail($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
function Ok($t)   { Write-Host $t -ForegroundColor Green }

$PackageFiles = @("extreme_server.zip", "server_deploy.ps1", "deploy_windows_server.ps1")
Write-Host "== STEP 3 of 3 - DEPLOY TO THE SERVER ==" -ForegroundColor Cyan
Write-Host "Package: $Source   Site: https://$Domain   Time: $(Get-Date)"

# ---------------------------------------------------------------- 1. window and drive
Step "1. Window and shared drive"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if ($admin) {
    Fail "This is an Administrator window - it cannot read \\tsclient. Close it, open Start > PowerShell (normal) and run the same command."
}
if (-not (Test-Path "\\tsclient\C")) {
    Fail "The server cannot see your PC's drive C:. Reconnect with C:\download\deploy_server.rdp, or in Remote Desktop: Show Options > Local Resources > More... > Drives > tick C:."
}
if (-not (Test-Path $Source)) { Fail "$Source not found - run .\2_make_package.ps1 on the PC first." }
Ok "  Normal window; the server sees $Source"

# ---------------------------------------------------------------- 2. package
Step "2. Package on the PC"
$missing = $PackageFiles | Where-Object { -not (Test-Path (Join-Path $Source $_)) }
Get-ChildItem $Source -File | Where-Object { $PackageFiles -contains $_.Name } |
    Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
if ($missing) { Fail ("Missing in {0}: {1} - run .\2_make_package.ps1 on the PC." -f $Source, ($missing -join ", ")) }

$zipPath = Join-Path $Source "extreme_server.zip"
$zipDate = (Get-Item $zipPath).LastWriteTime
function Get-ZipBuild($zip) {
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $z = [IO.Compression.ZipFile]::OpenRead($zip)
        try {
            $e = $z.Entries | Where-Object { $_.FullName -match 'build_info\.json$' } | Select-Object -First 1
            if (-not $e) { return 0 }
            $r = New-Object IO.StreamReader($e.Open())
            try { return [int](($r.ReadToEnd() | ConvertFrom-Json).build) } finally { $r.Dispose() }
        } finally { $z.Dispose() }
    } catch { return 0 }
}
$newBuild = Get-ZipBuild $zipPath
try { $runBuild = [int]((Get-Content (Join-Path $AppDir "app\static\build_info.json") -Raw | ConvertFrom-Json).build) } catch { $runBuild = 0 }
Write-Host ("  Package build: {0}   (made {1})" -f $newBuild, $zipDate)
Write-Host ("  Running build: {0}" -f $(if ($runBuild) { $runBuild } else { "unknown" }))
if ($zipDate -lt (Get-Date).AddDays(-1)) {
    Write-Host "  The package is more than a day old - did you run .\2_make_package.ps1 today?" -ForegroundColor Yellow
}
if ($newBuild -and $runBuild -and $newBuild -lt $runBuild) {
    Write-Host "  The package is OLDER than the running build." -ForegroundColor Yellow
}
if (-not $Yes) {
    $answer = Read-Host "Deploy build $newBuild now? [Y/n]"
    if ($answer -match '^\s*n') { Write-Host "Cancelled - nothing changed."; exit 0 }
}

# ---------------------------------------------------------------- 3. deploy
Step "3. Deploy (server_deploy.ps1)"
Write-Host "  Copies the package to this server, then opens an Administrator window - answer Yes." -ForegroundColor Yellow
& powershell.exe -ExecutionPolicy Bypass -File (Join-Path $Source "server_deploy.ps1") -Source $Source -Domain $Domain -AppDir $AppDir
if ($LASTEXITCODE -ne 0) { Fail "server_deploy.ps1 stopped - see the messages above." }
Write-Host ""
Ok "STEP 3 started - follow the Administrator window. It ends with ALL CHECKS PASSED (or offers a rollback)."
Write-Host "Then open https://$Domain and check the build number at the bottom right ($newBuild)."

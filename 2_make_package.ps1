# 2_make_package.ps1 - STEP 2 of 3: server deployment package -> deploy_package\ (in the app
# folder), C:\download and C:\deploy on the PC.
#
# Run from the extreme_analytics_lab folder after .\1_full_rebuild.ps1:
#
#   .\2_make_package.ps1                 make the package, check it, copy it to C:\download and C:\deploy
#   .\2_make_package.ps1 -Connect        ...then open Remote Desktop to the server (drive C: shared)
#   .\2_make_package.ps1 -Folder D:\pkg  use another folder instead of C:\download
#   .\2_make_package.ps1 -Also ""        copy only to -Folder (not to C:\deploy)
#
# What it does:
#   1. builds the package (make_server_zip.ps1): extreme_server.zip + server_deploy.ps1
#      + deploy_windows_server.ps1
#   2. checks it: no config.local.ini inside, history code inside, build number = this build
#   3. replaces the old package files in C:\download and C:\deploy with the new ones (dated now),
#      plus 3_deploy_to_server.ps1 and set_email.ps1 for the server; the same files stay in
#      deploy_package\ in the app folder
#   4. writes C:\download\deploy_server.rdp - Remote Desktop to the server with drive C: shared
#
# On the server either folder works:
#   powershell -ExecutionPolicy Bypass -File \\tsclient\C\download\3_deploy_to_server.ps1
#   powershell -ExecutionPolicy Bypass -File \\tsclient\C\deploy\server_deploy.ps1
#
# Next, on the SERVER in a NORMAL PowerShell window (not Administrator):
#   powershell -ExecutionPolicy Bypass -File \\tsclient\C\download\3_deploy_to_server.ps1

param([string]$Folder = "C:\download", [string[]]$Also = @("C:\deploy"), [switch]$Connect,
      [string]$Server = "68.178.205.76", [string]$User = "artak")

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Fail($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; try { Stop-Transcript | Out-Null } catch {}; Write-Host "Log: $LogFile"; exit 1 }
function Ok($t)   { Write-Host $t -ForegroundColor Green }
# everything shown in this window is also saved in logs\step2_make_package_<date-time>.log
New-Item -ItemType Directory -Force (Join-Path $PSScriptRoot "logs") | Out-Null
$LogFile = Join-Path $PSScriptRoot ("logs\step2_make_package_{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))
try { Start-Transcript -Path $LogFile -Force | Out-Null } catch { Write-Host "  (no log file: $($_.Exception.Message))" -ForegroundColor Yellow }

$PackageFiles = @("extreme_server.zip", "server_deploy.ps1", "deploy_windows_server.ps1")
$Helpers      = @("3_deploy_to_server.ps1", "set_email.ps1")      # run on the server; not inside the zip
$Targets      = @($Folder) + @($Also | Where-Object { $_ -and $_.Trim() -and $_ -ne $Folder })
Write-Host ("== STEP 2 of 3 - SERVER PACKAGE -> deploy_package\, {0} ==" -f ($Targets -join ", ")) -ForegroundColor Cyan

# ---------------------------------------------------------------- 1. build the package
Step "1. Build the package (make_server_zip.ps1)"
if (-not (Test-Path ".\make_server_zip.ps1")) { Fail "make_server_zip.ps1 not found - run this from the extreme_analytics_lab folder." }
$started = Get-Date
& .\make_server_zip.ps1
foreach ($f in $PackageFiles) {
    $item = Get-Item (Join-Path ".\deploy_package" $f) -ErrorAction SilentlyContinue
    if (-not $item) { Fail "deploy_package\$f is missing - see the messages above." }
}
if ((Get-Item ".\deploy_package\extreme_server.zip").LastWriteTime -lt $started) { Fail "extreme_server.zip was not rebuilt - see the messages above." }

# ---------------------------------------------------------------- 2. check it
Step "2. Check the package"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z = [IO.Compression.ZipFile]::OpenRead((Resolve-Path ".\deploy_package\extreme_server.zip"))
try {
    $priv  = [bool]($z.Entries | Where-Object { $_.FullName -match 'config\.local\.ini$' })
    $hist  = [bool]($z.Entries | Where-Object { $_.FullName -match 'history_writer\.py$' })
    $count = $z.Entries.Count
    $zipBuild = 0
    $e = $z.Entries | Where-Object { $_.FullName -match 'build_info\.json$' } | Select-Object -First 1
    if ($e) {
        $r = New-Object IO.StreamReader($e.Open())
        try { $zipBuild = [int](($r.ReadToEnd() | ConvertFrom-Json).build) } catch { $zipBuild = 0 } finally { $r.Dispose() }
    }
} finally { $z.Dispose() }
try { $localBuild = [int]((Get-Content ".\app\static\build_info.json" -Raw | ConvertFrom-Json).build) } catch { $localBuild = 0 }
if ($priv) { Fail "config.local.ini is inside the package - do not deploy it." }
if (-not $hist) { Fail "The package has no history code - wrong source folder?" }
if (-not $zipBuild) { Fail "The package has no build_info.json - run .\1_full_rebuild.ps1 first." }
if ($localBuild -and $zipBuild -ne $localBuild) { Fail "Package build $zipBuild differs from this folder's build $localBuild." }
Ok "  $count files, build $zipBuild, history code inside, no config.local.ini"

# ---------------------------------------------------------------- 3. copy to the folders
Step "3. Copy to deploy_package\ and $($Targets -join ', ')"
foreach ($h in $Helpers) {                      # the helpers also go into deploy_package\ in the app folder
    if (Test-Path ".\$h") { Copy-Item ".\$h" ".\deploy_package" -Force }
    else { Write-Host "  $h not found - skipped" -ForegroundColor Yellow }
}
foreach ($t in $Targets) {
    New-Item -ItemType Directory -Force $t | Out-Null
    foreach ($f in $PackageFiles + $Helpers + @("deploy_server.rdp")) {
        Remove-Item (Join-Path $t $f) -Force -ErrorAction SilentlyContinue
    }
    foreach ($f in $PackageFiles + $Helpers) {
        $src = Join-Path ".\deploy_package" $f
        if (Test-Path $src) { Copy-Item $src $t -Force }
    }
    Get-ChildItem $t -File | Where-Object { ($PackageFiles + $Helpers) -contains $_.Name } | ForEach-Object { $_.LastWriteTime = Get-Date }
    Write-Host "  copied to $t"
}
Get-ChildItem ".\deploy_package" -File | ForEach-Object { $_.LastWriteTime = Get-Date }

# ---------------------------------------------------------------- 4. Remote Desktop file
$rdp = Join-Path $Folder "deploy_server.rdp"
@(
    "full address:s:$Server",
    "username:s:$User",
    "drivestoredirect:s:C:\;",
    "redirectdrives:i:1",
    "prompt for credentials:i:1",
    "screen mode id:i:2",
    "authentication level:i:2"
) | Set-Content -Path $rdp -Encoding ASCII

$tsFolder = "\\tsclient\" + $Folder.Substring(0, 1) + $Folder.Substring(2)     # C:\download -> \\tsclient\C\download
Step "Result"
foreach ($t in @((Resolve-Path ".\deploy_package").Path) + $Targets) {
    Write-Host $t -ForegroundColor Cyan
    Get-ChildItem $t -File | Where-Object { ($PackageFiles + $Helpers + @("deploy_server.rdp")) -contains $_.Name } |
        Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize | Out-Host
}
Ok ("STEP 2 DONE - build $zipBuild is in deploy_package\ and " + ($Targets -join ", ") + ".")
Write-Host ""
Write-Host "Next:" -ForegroundColor Cyan
Write-Host "  a. Remote Desktop with drive C: shared:  mstsc `"$rdp`"   (sign in as $User - you type the password)"
Write-Host "  b. On the SERVER, a NORMAL PowerShell window (Start > PowerShell, NOT Run as administrator):"
Write-Host "       powershell -ExecutionPolicy Bypass -File $tsFolder\3_deploy_to_server.ps1" -ForegroundColor Yellow

if ($Connect) { Start-Process mstsc.exe -ArgumentList "`"$rdp`"" }
try { Stop-Transcript | Out-Null } catch {}
Write-Host "Log: $LogFile" -ForegroundColor Cyan

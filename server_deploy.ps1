# server_deploy.ps1 - one command to deploy a new build to the GoDaddy server (or roll back).
#
# On the SERVER (Remote Desktop with your PC's drive C: shared), in a NORMAL PowerShell window:
#
#   powershell -ExecutionPolicy Bypass -File \\tsclient\C\deploy\server_deploy.ps1
#
# It then:
#   1. copies the package from your PC (\\tsclient\C\deploy) to C:\download\deploy_<date-time>
#      (copying needs a normal window: an Administrator window cannot read \\tsclient)
#   2. reopens itself as Administrator (Windows asks "Do you want to allow...": Yes)
#   3. backs up the running app to C:\apps\backups (code + config.local.ini, not .venv / uploads)
#   4. runs deploy_windows_server.ps1 (unpack, packages, task, IIS proxy; keeps config.local.ini)
#   5. makes sure IIS runs and the site forwards to the app (web.config)
#   6. checks: build number, app on 127.0.0.1:5100, website https://<domain>, history database
#   7. on a failed check offers to roll back to the backup
#   Everything is logged to deploy_log.txt in the deploy_<date-time> folder.
#
# Other uses (Administrator window):
#   .\server_deploy.ps1 -Folder C:\download         deploy files already copied to that folder
#   .\server_deploy.ps1 -Rollback                    put the newest backup back
#   .\server_deploy.ps1 -Check                       only run the checks

param(
    [string]$Source   = "\\tsclient\C\deploy",
    [string]$Work     = "C:\download",
    [string]$Folder   = "",
    [string]$Domain   = "app.titaniumanalyses.com",
    [string]$AppDir   = "C:\apps\extreme_analytics_lab",
    [string]$Backups  = "C:\apps\backups",
    [string]$TaskName = "ExtremeAnalyticsLab",
    [int]$Port        = 5100,
    [int]$KeepBackups = 5,
    [switch]$Rollback,
    [switch]$Check,
    [switch]$NoBackup
)

$ErrorActionPreference = "Continue"
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "  OK   $t" -ForegroundColor Green }
function Bad($t)  { Write-Host "  FAIL $t" -ForegroundColor Red }
function Info($t) { Write-Host "       $t" }
function Stop-Here($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"

# ======================================================================= stage 1: normal window
if (-not $admin) {
    Write-Host "== Extreme & Change Analytics Lab - server deploy (copy) ==" -ForegroundColor Cyan
    if (-not $Folder) {
        if (-not (Test-Path (Join-Path $Source "extreme_server.zip"))) {
            Stop-Here "No extreme_server.zip in $Source. Share drive C: in Remote Desktop (Show Options > Local Resources > More > Drives) and run .\full_rebuild.ps1 on the PC first."
        }
        $Folder = Join-Path $Work "deploy_$stamp"
        New-Item -ItemType Directory -Force $Folder | Out-Null
        # only the package files - never everything in the folder (C:\download can hold large .bak files)
        foreach ($f in @("extreme_server.zip", "server_deploy.ps1", "deploy_windows_server.ps1")) {
            if (Test-Path (Join-Path $Source $f)) { Copy-Item (Join-Path $Source $f) $Folder -Force }
        }
        Get-ChildItem $Folder | ForEach-Object { Info ("copied {0,-30} {1,10:N0} bytes  {2}" -f $_.Name, $_.Length, $_.LastWriteTime) }
    }
    $self = Join-Path $Folder "server_deploy.ps1"
    if (-not (Test-Path $self)) { Copy-Item $PSCommandPath $self -Force }
    Write-Host "Opening an Administrator window for the deploy - answer Yes when Windows asks." -ForegroundColor Yellow
    $argsList = "-NoExit -ExecutionPolicy Bypass -File `"$self`" -Folder `"$Folder`" -Domain `"$Domain`" -AppDir `"$AppDir`""
    if ($NoBackup) { $argsList += " -NoBackup" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argsList
    exit 0
}

# ======================================================================= stage 2: Administrator
$logFolder = if ($Folder) { $Folder } else { $Work }
New-Item -ItemType Directory -Force $logFolder | Out-Null
Start-Transcript -Path (Join-Path $logFolder "deploy_log.txt") -Append | Out-Null
Write-Host "== Extreme & Change Analytics Lab - server deploy ==" -ForegroundColor Cyan
Write-Host "App folder: $AppDir   Domain: $Domain   Time: $(Get-Date)"

function Get-InstalledBuild {
    try { return [int]((Get-Content (Join-Path $AppDir "app\static\build_info.json") -Raw | ConvertFrom-Json).build) } catch { return 0 }
}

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

function Restart-App {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
    Start-ScheduledTask -TaskName $TaskName
}

function Ensure-IIS {
    Step "IIS and site forwarding"
    foreach ($svc in "WAS", "W3SVC") {
        $s = Get-Service $svc -ErrorAction SilentlyContinue
        if (-not $s) { Bad "service $svc not found"; continue }
        if ($s.StartType -ne "Automatic") { Set-Service $svc -StartupType Automatic }
        if ($s.Status -ne "Running") { Start-Service $svc; Info "started $svc" }
        Ok "$svc running"
    }
    $site = "C:\Inetpub\vhosts\$Domain\httpdocs\web.config"
    $src  = Join-Path $AppDir "iis\web.config"
    $hasRule = (Test-Path $site) -and (Select-String $site -Pattern "127.0.0.1:$Port" -Quiet)
    if (-not $hasRule -and (Test-Path $src)) {
        Copy-Item $src $site -Force
        Info "web.config put back in the site folder"
        & iisreset | Out-Null
        $hasRule = Select-String $site -Pattern "127.0.0.1:$Port" -Quiet
    }
    if ($hasRule) { Ok "site forwards to 127.0.0.1:$Port" } else { Bad "no forwarding rule in $site" }
}

function Test-All($expectBuild) {
    Step "Checks"
    $pass = $true
    $b = Get-InstalledBuild
    if ($expectBuild -and $b -ne $expectBuild) { Bad "build on disk $b, expected $expectBuild"; $pass = $false } else { Ok "build on disk: $b" }
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t -and $t.State -eq "Running") { Ok "task $TaskName running" } else { Bad "task $TaskName is $($t.State)"; $pass = $false }
    $app = $false
    for ($i = 0; $i -lt 20 -and -not $app; $i++) {
        try { $app = ((Invoke-WebRequest "http://127.0.0.1:$Port/healthz" -UseBasicParsing -TimeoutSec 3).Content -match "ok") } catch { Start-Sleep -Seconds 2 }
    }
    if ($app) { Ok "app answers on 127.0.0.1:$Port" } else { Bad "app does not answer on 127.0.0.1:$Port (see $AppDir\logs\server.log)"; $pass = $false }
    try {
        $code = (Invoke-WebRequest "https://$Domain/healthz" -UseBasicParsing -TimeoutSec 15).StatusCode
        if ($code -eq 200) { Ok "website https://$Domain answers (200)" } else { Bad "website answered $code"; $pass = $false }
    } catch { Bad "website https://$Domain : $($_.Exception.Message)"; $pass = $false }
    # history database (only when [history] enabled = true in config.local.ini)
    $py = Join-Path $AppDir ".venv\Scripts\python.exe"
    if (Test-Path $py) {
        $chk = Join-Path $env:TEMP "tal_hist_check.py"
        @"
import os, sys
sys.path.insert(0, os.getcwd())
try:
    from app.services.history_db import load_history_settings, connect
    s = load_history_settings()
    if not s.enabled:
        print('OFF history is switched off on this server'); raise SystemExit
    cn = connect(s); cur = cn.cursor()
    n = cur.execute("SELECT COUNT(*) FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id WHERE s.name IN ('ta','stg')").fetchone()[0]
    print(('OK' if n >= 12 else 'BAD'), 'history database', s.server, s.database, '-', n, 'of 12 tables')
except SystemExit:
    pass
except Exception as e:
    print('BAD history database:', str(e)[:200])
"@ | Set-Content $chk -Encoding ASCII
        Push-Location $AppDir
        $h = (& $py $chk 2>&1 | Select-Object -Last 1)
        Pop-Location
        Remove-Item $chk -ErrorAction SilentlyContinue
        if ("$h" -like "OK*") { Ok ("$h".Substring(3)) }
        elseif ("$h" -like "OFF*") { Info ("$h".Substring(4)) }
        else { Bad "$h  (checked as $env:USERNAME; the app itself runs as SYSTEM)" }
    }
    return $pass
}

function Restore-Backup {
    $bk = Get-ChildItem (Join-Path $Backups "extreme_analytics_lab_*.zip") -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $bk) { Bad "no backup in $Backups"; return $false }
    Step "Roll back to $($bk.Name)"
    $cfg = Join-Path $AppDir "config.local.ini"
    $keep = if (Test-Path $cfg) { Get-Content $cfg -Raw } else { $null }
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    $appCode = Join-Path $AppDir "app"
    if (Test-Path $appCode) { Remove-Item $appCode -Recurse -Force -ErrorAction SilentlyContinue }   # no new files left behind
    Expand-Archive -Path $bk.FullName -DestinationPath $AppDir -Force
    if ($keep) { [IO.File]::WriteAllText($cfg, $keep) }                                               # keep today's settings
    Start-ScheduledTask -TaskName $TaskName
    Ok "restored build $(Get-InstalledBuild) (config.local.ini kept as it is now)"
    return $true
}

# ---------------------------------------------------------------- only checks / rollback
if ($Check) { Ensure-IIS; $r = Test-All 0; Stop-Transcript | Out-Null; if ($r) { Write-Host "`nALL CHECKS PASSED" -ForegroundColor Green } ; exit 0 }
if ($Rollback) {
    if (Restore-Backup) { Ensure-IIS; Test-All 0 | Out-Null }
    Stop-Transcript | Out-Null; exit 0
}

# ---------------------------------------------------------------- 1. package
Step "1. Package"
if (-not $Folder) { $Folder = $Work }
$zip = Join-Path $Folder "extreme_server.zip"
$deployer = Join-Path $Folder "deploy_windows_server.ps1"
if (-not (Test-Path $zip)) { Stop-Here "extreme_server.zip not found in $Folder" }
if (-not (Test-Path $deployer)) { Stop-Here "deploy_windows_server.ps1 not found in $Folder" }
Get-ChildItem $Folder -File | Unblock-File
$newBuild = Get-ZipBuild $zip
$oldBuild = Get-InstalledBuild
Info ("package : {0}  ({1:N0} bytes, {2})  build {3}" -f $zip, (Get-Item $zip).Length, (Get-Item $zip).LastWriteTime, $newBuild)
Info "running : build $oldBuild"
if (-not $newBuild) { Stop-Here "The package has no build_info.json - not a package made by full_rebuild.ps1 / deploy.ps1." }
if ($newBuild -lt $oldBuild) {
    $a = Read-Host "The package (build $newBuild) is OLDER than the running build $oldBuild. Deploy anyway? [y/N]"
    if ($a -notmatch '^(y|yes)$') { Stop-Here "Cancelled - nothing changed." }
}

# ---------------------------------------------------------------- 2. backup
if (-not $NoBackup -and (Test-Path $AppDir)) {
    Step "2. Backup of the running app (build $oldBuild)"
    New-Item -ItemType Directory -Force $Backups | Out-Null
    $bkZip = Join-Path $Backups ("extreme_analytics_lab_b{0}_{1}.zip" -f $oldBuild, $stamp)
    $items = Get-ChildItem $AppDir -Force | Where-Object { $_.Name -notin @(".venv", "uploads", "logs", "results", "__pycache__") }
    if ($items) {
        Compress-Archive -Path $items.FullName -DestinationPath $bkZip -Force
        Ok ("backup {0} ({1:N0} KB)" -f $bkZip, [math]::Round((Get-Item $bkZip).Length / 1KB))
    }
    Get-ChildItem (Join-Path $Backups "extreme_analytics_lab_*.zip") | Sort-Object LastWriteTime -Descending |
        Select-Object -Skip $KeepBackups | ForEach-Object { Remove-Item $_.FullName -Force; Info "old backup removed: $($_.Name)" }
}

# ---------------------------------------------------------------- 3. deploy
Step "3. Deploy build $newBuild (deploy_windows_server.ps1)"
Remove-Item Env:APP_MODE -ErrorAction SilentlyContinue
Push-Location $Folder
$global:LASTEXITCODE = 0
try {
    & $deployer -Domain $Domain -ZipPath $zip -AppDir $AppDir
    $deployCode = $LASTEXITCODE
} catch {
    Bad "deploy_windows_server.ps1 error: $($_.Exception.Message)"
    $deployCode = 1
}
Pop-Location
if ($deployCode) { Bad "deploy_windows_server.ps1 stopped (exit $deployCode) - see above" }

# ---------------------------------------------------------------- 4. IIS + checks
Ensure-IIS
$checks = Test-All $newBuild
$passed = $checks -and -not $deployCode

if ($passed) {
    Write-Host ""
    Write-Host "DEPLOYED build $newBuild - all checks passed." -ForegroundColor Green
    Write-Host "Open https://$Domain in a private window and press Ctrl+F5; the badge shows Build $newBuild."
} else {
    Write-Host ""
    Write-Host "Some checks FAILED (see above). Log: $(Join-Path $logFolder 'deploy_log.txt')" -ForegroundColor Red
    if (-not $NoBackup) {
        $a = Read-Host "Roll back to the previous build $oldBuild now? [y/N]"
        if ($a -match '^(y|yes)$') { if (Restore-Backup) { Ensure-IIS; Test-All $oldBuild | Out-Null } }
        else { Write-Host "Not rolled back. Later: .\server_deploy.ps1 -Rollback (Administrator window, in $Folder)" }
    }
}
Stop-Transcript | Out-Null

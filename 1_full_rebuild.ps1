# 1_full_rebuild.ps1 - STEP 1 of 3: full rebuild on the PC, start to finish without stopping.
#
# Run from the extreme_analytics_lab folder in a PowerShell window from the Start menu
# (not PyCharm's Terminal):
#
#   .\1_full_rebuild.ps1                                  rebuild (keeps .venv, updates its packages)
#   .\1_full_rebuild.ps1 -Fresh                           rebuild with a brand-new .venv
#   .\1_full_rebuild.ps1 -Commit "Speed-up of reports"    rebuild, then check in (adds "(build NN)")
#
# What it does:
#   1. checks the window (not inside .venv) and warns about PyCharm / Dropbox - it does not stop
#   2. runs full_rebuild.ps1 (stop app, clean, packages, tests, .exe, server package)
#      - keeps the existing .venv unless -Fresh, so a locked .venv never stops the build
#   3. shows the new build number (app\static\build_info.json)
#   4. with -Commit: git status check (config.local.ini must not be listed), add, commit, push
#
# Next: .\2_make_package.ps1

param([switch]$Fresh, [string]$Commit = "", [string]$Branch = "dev")

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Fail($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; try { Stop-Transcript | Out-Null } catch {}; Write-Host "Log: $LogFile"; exit 1 }
function Ok($t)   { Write-Host $t -ForegroundColor Green }
# everything shown in this window is also saved in logs\step1_full_rebuild_<date-time>.log
New-Item -ItemType Directory -Force (Join-Path $PSScriptRoot "logs") | Out-Null
$LogFile = Join-Path $PSScriptRoot ("logs\step1_full_rebuild_{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))
try { Start-Transcript -Path $LogFile -Force | Out-Null } catch { Write-Host "  (no log file: $($_.Exception.Message))" -ForegroundColor Yellow }
function Warn($t) { Write-Host $t -ForegroundColor Yellow }

$started = Get-Date
Write-Host "== STEP 1 of 3 - FULL REBUILD ==" -ForegroundColor Cyan
Write-Host "Folder: $PSScriptRoot"
Write-Host "Started: $started"

# ---------------------------------------------------------------- 1. checks (warn only)
Step "1. Checks"
if ($env:VIRTUAL_ENV) {
    Warn "  This window is inside a virtual environment ($env:VIRTUAL_ENV) - leaving it."
    if (Get-Command deactivate -ErrorAction SilentlyContinue) { deactivate }
}
if (Get-Process -Name "pycharm64", "pycharm" -ErrorAction SilentlyContinue) {
    Warn "  PyCharm is running. The build goes on and keeps the existing .venv if PyCharm holds it."
}
if (Get-Process -Name "Dropbox" -ErrorAction SilentlyContinue) {
    Warn "  Dropbox is running. If pip or a delete fails, pause Dropbox (tray icon > Pause syncing)."
}
if (-not (Test-Path ".\full_rebuild.ps1")) { Fail "full_rebuild.ps1 not found - run this from the extreme_analytics_lab folder." }
Ok "  Checks done."

# ---------------------------------------------------------------- 2. full rebuild
Step "2. Full rebuild (full_rebuild.ps1$(if (-not $Fresh) { ' -KeepVenv' }))"
if ($Fresh) { & .\full_rebuild.ps1 } else { & .\full_rebuild.ps1 -KeepVenv }
$exe = Get-Item ".\dist\ExtremeAnalyticsLab.exe" -ErrorAction SilentlyContinue
$zip = Get-Item ".\deploy_package\extreme_server.zip" -ErrorAction SilentlyContinue
if (-not $zip -or $zip.LastWriteTime -lt $started) { Fail "The rebuild did not finish (no new server package) - see the messages above." }
if (-not $exe -or $exe.LastWriteTime -lt $started) { Warn "  No new .exe in dist\ - the server package was made, but check the messages above." }

# ---------------------------------------------------------------- 3. build number
Step "3. Build"
try {
    $info = Get-Content ".\app\static\build_info.json" -Raw | ConvertFrom-Json
    $build = $info.build
    Write-Host ("  Build {0}   version {1}   built {2}" -f $info.build, $info.version, $info.built_at)
} catch { $build = "?"; Warn "  Could not read app\static\build_info.json" }
$mins = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
Ok "  Rebuild finished in $mins min."

# ---------------------------------------------------------------- 4. check in (optional)
if ($Commit) {
    Step "4. Check in to $Branch"
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "git is not installed or not on PATH." }
    $status = git status --short
    $status | ForEach-Object { Write-Host "  $_" }
    if ($status -match 'config\.local\.ini') { Fail "config.local.ini is listed - it must never be committed. Check .gitignore, then commit by hand." }
    git add -A
    $msg = "$Commit (build $build)"
    git commit -m $msg
    if ($LASTEXITCODE -ne 0) { Warn "  Nothing committed (no changes, or git reported an error above)." }
    git push origin $Branch
    if ($LASTEXITCODE -ne 0) { Fail "git push failed - see the message above (sign-in or network)." }
    git log --oneline -1
    Ok "  Checked in: $msg"
} else {
    Step "4. Check in (not done - add -Commit `"message`" to do it here)"
    Write-Host "  By hand, one line at a time:"
    Write-Host "    git status --short          (config.local.ini must NOT be listed)"
    Write-Host "    git add -A"
    Write-Host "    git commit -m `"Short description (build $build)`""
    Write-Host "    git push origin $Branch"
}

Write-Host ""
Ok "STEP 1 DONE - build $build. Next:  .\2_make_package.ps1"
try { Stop-Transcript | Out-Null } catch {}
Write-Host "Log: $LogFile" -ForegroundColor Cyan

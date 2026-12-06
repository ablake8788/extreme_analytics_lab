# full_rebuild.ps1 - full rebuild from zero, run on the PC from the extreme_analytics_lab folder:
#
#   .\full_rebuild.ps1
#   .\full_rebuild.ps1 -KeepVenv     keep the existing .venv (only adds missing packages)
#
#   If .venv is in use (PyCharm, an open console, Dropbox), the existing .venv is kept
#   automatically instead of stopping - .venv is never half-deleted.
#
#   1. stops the app, deletes .venv, build, dist, deploy_package, caches
#   2. new .venv, installs all packages (requirements.txt + pyinstaller + pytest)
#   3. deploy.ps1: tests -> .exe -> server package (deploy_package\ and unzip\deploy_package_*.zip)
#   4. copies the server package to C:\deploy (dated now) for Remote Desktop
#
# Pause Dropbox first (it can lock files that are being deleted). Never touches config.local.ini.

param([string]$DeployFolder = "C:\deploy", [switch]$KeepVenv)

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Fail($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; exit 1 }
function Ok($t)   { Write-Host $t -ForegroundColor Green }

Write-Host "== Extreme & Change Analytics Lab - FULL REBUILD ==" -ForegroundColor Cyan
Write-Host "Folder: $PSScriptRoot"

# ---------------------------------------------------------------- 1. clean
Step "1. Clean (.venv, build, dist, deploy_package, caches)"
if (Get-Command deactivate -ErrorAction SilentlyContinue) { deactivate }
$venv = Join-Path $PSScriptRoot ".venv"
Get-Process -Name "ExtremeAnalyticsLab" -ErrorAction SilentlyContinue | Stop-Process -Force
Get-Process -Name "python", "pythonw" -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($venv, [System.StringComparison]::OrdinalIgnoreCase) } |
    Stop-Process -Force
Start-Sleep -Seconds 2
# python processes started from this project's .venv (the app, tests, PyCharm consoles)
Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venv, [System.StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Write-Host "  stopping python $($_.ProcessId) ($($_.ExecutablePath))"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
# .venv: rename first (all-or-nothing). Deleting in place removes files one by one and
# leaves a broken, half-deleted .venv when something holds a file open.
$reuseVenv = $false
if (Test-Path ".venv") {
    if ($KeepVenv) {
        $reuseVenv = $true; Write-Host "  keeping .venv (-KeepVenv)"
    } else {
        $aside = ".venv_old_{0}" -f (Get-Date -Format "yyyyMMdd-HHmmss")
        try {
            Rename-Item ".venv" $aside -ErrorAction Stop
            cmd /c rmdir /s /q "$aside" 2>$null
            if (Test-Path $aside) { Write-Host "  old .venv moved aside to $aside (delete it later)" -ForegroundColor Yellow } else { Write-Host "  deleted .venv" }
        } catch {
            if (Test-Path ".\.venv\Scripts\python.exe") {
                $reuseVenv = $true
                Write-Host "  .venv is in use (PyCharm / console / Dropbox) - keeping the existing .venv and updating its packages" -ForegroundColor Yellow
            } else {
                Fail "Could not rename .venv and it has no python.exe - close PyCharm / VS Code and any window running the app, pause Dropbox, open a NEW PowerShell window (not inside .venv) and run again."
            }
        }
    }
}
foreach ($d in @("build", "dist", "deploy_package", ".pytest_cache")) {
    if (-not (Test-Path $d)) { continue }
    Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue
    if (Test-Path $d) {
        # something still has a file open (PyCharm / VS Code indexing, Dropbox, an open console):
        # move it aside instead - .gitignore ignores .venv_old_* - and delete it later
        $aside = "{0}_old_{1}" -f $d, (Get-Date -Format "yyyyMMdd-HHmmss")
        try { Rename-Item $d $aside -ErrorAction Stop; Write-Host "  $d is in use - moved aside to $aside (delete it later)" -ForegroundColor Yellow }
        catch { Fail "Could not delete or rename $d - something has it open. Close PyCharm / VS Code and any window running the app, pause Dropbox, open a NEW PowerShell window (not inside .venv) and run again." }
    } else { Write-Host "  deleted $d" }
}
Get-ChildItem -Recurse -Directory -Filter __pycache__ -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notmatch '\\\.git\\' } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Ok "Clean."

# ---------------------------------------------------------------- 2. environment
Step "2. Python environment and packages"
python --version
if ($LASTEXITCODE -ne 0) { Fail "python is not on PATH." }
if ($reuseVenv) { Write-Host "  using the existing .venv" } else {
# Mark .venv as "ignored by Dropbox" BEFORE anything is written into it, otherwise Dropbox
# starts syncing (and locking) the new files while pip installs them.
New-Item -ItemType Directory -Force ".venv" | Out-Null
try { Set-Content -Path ".venv" -Stream "com.dropbox.ignored" -Value 1 -ErrorAction Stop; Write-Host "  .venv marked as ignored by Dropbox" }
catch { Write-Host "  could not mark .venv for Dropbox - pause Dropbox if pip fails" -ForegroundColor Yellow }
python -m venv .venv
}
if (-not (Test-Path ".\.venv\Scripts\python.exe")) { Fail "Could not create .venv." }
$py = ".\.venv\Scripts\python.exe"
# no "pip install --upgrade pip": replacing pip's own files is what Dropbox / antivirus lock most often
$ok = $false
foreach ($try in 1..3) {
    & $py -m pip install --disable-pip-version-check -r requirements.txt pyinstaller pytest
    if ($LASTEXITCODE -eq 0) { $ok = $true; break }
    Write-Host "  pip install failed (try $try of 3) - a file was probably locked; waiting 10 seconds..." -ForegroundColor Yellow
    Start-Sleep -Seconds 10
}
if (-not $ok) { Fail "pip install failed 3 times - pause Dropbox (tray icon > Pause syncing), then run .\full_rebuild.ps1 again." }
& $py -c "import flask, pandas, numpy, openpyxl, docx, matplotlib, requests, pyodbc; print('packages OK')"
if ($LASTEXITCODE -ne 0) { Fail "A package did not import - see the message above." }

# ---------------------------------------------------------------- 3. tests, exe, package
Step "3. deploy.ps1 (tests -> .exe -> server package)"
$started = Get-Date
& .\deploy.ps1
$zip = Get-Item ".\deploy_package\extreme_server.zip" -ErrorAction SilentlyContinue
if (-not $zip -or $zip.LastWriteTime -lt $started) { Fail "deploy.ps1 stopped before the server package was made - see the message above." }

# ---------------------------------------------------------------- 4. C:\deploy
Step "4. Server package -> $DeployFolder"
New-Item -ItemType Directory -Force $DeployFolder | Out-Null
Get-ChildItem "$DeployFolder\*" -ErrorAction SilentlyContinue | Remove-Item -Force
Copy-Item ".\deploy_package\*" $DeployFolder -Force      # extreme_server.zip, deploy_windows_server.ps1, server_deploy.ps1
Get-ChildItem $DeployFolder | ForEach-Object { $_.LastWriteTime = Get-Date }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z = [IO.Compression.ZipFile]::OpenRead((Join-Path $DeployFolder "extreme_server.zip"))
$hist = [bool]($z.Entries | Where-Object { $_.FullName -match 'history_writer\.py$' })
$priv = [bool]($z.Entries | Where-Object { $_.FullName -match 'config\.local\.ini$' })
$count = $z.Entries.Count
$z.Dispose()
if ($priv) { Fail "config.local.ini is inside the package - do not deploy it." }
if (-not $hist) { Fail "The package has no history code - wrong source folder?" }

# ---------------------------------------------------------------- summary
Step "Result"
Get-ChildItem $DeployFolder, ".\dist" | Select-Object FullName, Length, LastWriteTime | Format-Table -AutoSize
$info = Get-Content ".\app\static\build_info.json" -Raw | ConvertFrom-Json
Write-Host ("Build {0}  version {1}  built {2}  commit {3}" -f $info.build, $info.version, $info.built_at, $info.commit)
Write-Host "Package: $count files, history code: $hist, private ini: $priv"
Ok "FULL REBUILD DONE. Next, on the server (Remote Desktop with drive C: shared), in a normal PowerShell window:"
Write-Host "   powershell -ExecutionPolicy Bypass -File \\tsclient\C\deploy\server_deploy.ps1" -ForegroundColor Yellow

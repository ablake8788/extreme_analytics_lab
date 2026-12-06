# server_config.ps1 - updates the two ini files of the app on the GoDaddy server.
# Run on the SERVER in PowerShell as Administrator:
#
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
#   .\server_config.ps1
#
# config.local.ini (private, this server only):
#   - [history]  server = .\SQLEXPRESS1, database = PBI_Projects, auth = windows, enabled = true
#   - [openai]   model = gpt-4.1-mini (if missing)
#   - optional:  new login password, new secret key, new OpenAI key (asked on screen, never shown)
# config.ini (shared, comes with every deploy): NOT edited - a deploy would overwrite it.
#   The script only checks it. Settings in config.local.ini override config.ini.
#
# Both files are backed up first (*.bak_YYYYMMDD-HHMMSS). Then the app is restarted and
# the SQL Server connection is tested.

param(
    [string]$AppDir     = "C:\apps\extreme_analytics_lab",
    [string]$SqlServer  = ".\SQLEXPRESS1",
    [string]$Database   = "PBI_Projects",
    [string]$Auth       = "windows",
    [switch]$HistoryOff,
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Ok($t)   { Write-Host $t -ForegroundColor Green }
function Warn($t) { Write-Host $t -ForegroundColor Yellow }

$local  = Join-Path $AppDir "config.local.ini"
$shared = Join-Path $AppDir "config.ini"
if (-not (Test-Path $shared)) { throw "Not found: $shared - is the app installed in $AppDir ?" }
if (-not (Test-Path $local))  { Set-Content -Path $local -Value "; config.local.ini - PRIVATE settings on this server only (never in git)" -Encoding UTF8 }

# ------------------------------------------------------------------ ini helpers
function Read-Ini($path) {
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($line in @(Get-Content -Path $path -Encoding UTF8)) { if ($null -ne $line) { $list.Add([string]$line) } }
    return ,$list
}

function Find-Section($lines, $section) {
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i].Trim() -ieq "[$section]") {
            $end = $lines.Count
            for ($j = $i + 1; $j -lt $lines.Count; $j++) { if ($lines[$j].Trim() -match '^\[.+\]$') { $end = $j; break } }
            return @($i, $end)
        }
    }
    return $null
}

function Set-IniValue($lines, $section, $key, $value) {
    $pos = Find-Section $lines $section
    if (-not $pos) {
        if ($lines.Count -and $lines[$lines.Count - 1].Trim() -ne "") { $lines.Add("") }
        $lines.Add("[$section]"); $lines.Add("$key = $value"); return
    }
    for ($k = $pos[0] + 1; $k -lt $pos[1]; $k++) {
        if ($lines[$k] -match "^\s*$([regex]::Escape($key))\s*=") { $lines[$k] = "$key = $value"; return }
    }
    $at = $pos[1]
    while ($at -gt $pos[0] + 1 -and $lines[$at - 1].Trim() -eq "") { $at-- }   # before trailing blank lines
    $lines.Insert($at, "$key = $value")
}

function Get-IniValue($lines, $section, $key) {
    $pos = Find-Section $lines $section
    if (-not $pos) { return $null }
    for ($k = $pos[0] + 1; $k -lt $pos[1]; $k++) {
        if ($lines[$k] -match "^\s*$([regex]::Escape($key))\s*=\s*(.*)$") { return $Matches[1].Trim() }
    }
    return $null
}

function Plain($secure) {
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

# ------------------------------------------------------------------ 1. backup
Step "1. Backup"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item $local  "$local.bak_$stamp"
Copy-Item $shared "$shared.bak_$stamp"
Ok "Saved config.local.ini.bak_$stamp and config.ini.bak_$stamp"

# ------------------------------------------------------------------ 2. config.local.ini
Step "2. config.local.ini"
$L = Read-Ini $local

# history
Set-IniValue $L "history" "server"   $SqlServer
Set-IniValue $L "history" "database" $Database
Set-IniValue $L "history" "auth"     $Auth
Set-IniValue $L "history" "enabled"  ($(if ($HistoryOff) { "false" } else { "true" }))
Ok "[history] server = $SqlServer, database = $Database, auth = $Auth, enabled = $(-not $HistoryOff)"

# openai model
if (-not (Get-IniValue $L "openai" "model")) { Set-IniValue $L "openai" "model" "gpt-4.1-mini"; Ok "[openai] model = gpt-4.1-mini" }

# optional secrets (typed here, never printed)
Write-Host ""
Write-Host "Replace the exposed secrets now? Press Enter on any question to keep the current value." -ForegroundColor Cyan
$pw = Plain (Read-Host "New login password (letters and numbers only)" -AsSecureString)
if ($pw) {
    if ($pw -notmatch '^[A-Za-z0-9]{8,}$') { Warn "Password NOT changed: use at least 8 letters and numbers only." }
    else { Set-IniValue $L "server" "password" $pw; Ok "[server] password changed" }
}
$ans = Read-Host "Make a new secret key? (signs everyone out once) [y/N]"
if ($ans -match '^(y|yes)$') {
    $sk = -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) })
    Set-IniValue $L "server" "secret_key" $sk; Ok "[server] secret_key changed"
}
$key = Plain (Read-Host "New OpenAI API key (sk-...)" -AsSecureString)
if ($key) {
    if ($key -notmatch '^sk-[A-Za-z0-9_\-]{20,}$') { Warn "OpenAI key NOT changed: it should start with sk-." }
    else { Set-IniValue $L "openai" "api_key" $key; Ok "[openai] api_key changed" }
}
$pw = $null; $key = $null; $sk = $null

Set-Content -Path $local -Value $L -Encoding UTF8
Ok "Saved $local"

# ------------------------------------------------------------------ 3. config.ini (check only)
Step "3. config.ini (shared - checked, not edited)"
$S = Read-Ini $shared
"  [history] enabled in config.ini : " + (Get-IniValue $S "history" "enabled") + "   (config.local.ini overrides it)"
"  config.ini SHA256               : " + (Get-FileHash $shared -Algorithm SHA256).Hash
if (Select-String -Path $shared -Pattern '^\s*(password|secret_key|api_key)\s*=\s*\S' -Quiet) {
    Warn "  config.ini contains a password / secret_key / api_key - move it to config.local.ini!"
}

# ------------------------------------------------------------------ 4. show result (secrets hidden)
Step "4. config.local.ini now (secrets hidden)"
Get-Content $local -Encoding UTF8 | ForEach-Object { $_ -replace '^(\s*(password|secret_key|api_key|token)\s*=\s*).+$', '$1***' }

# ------------------------------------------------------------------ 5. restart + test
if (-not $NoRestart) {
    Step "5. Restart the app"
    Stop-ScheduledTask ExtremeAnalyticsLab -ErrorAction SilentlyContinue
    Get-Process python* -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-ScheduledTask ExtremeAnalyticsLab
    Start-Sleep -Seconds 6
    try { "  App answers : " + (Invoke-WebRequest http://127.0.0.1:5100/healthz -UseBasicParsing -TimeoutSec 20).Content }
    catch { Warn "  App does not answer yet - wait a few seconds and run: (Invoke-WebRequest http://127.0.0.1:5100/healthz -UseBasicParsing).Content" }
}

Step "6. SQL Server connection test (as $env:USERNAME)"
$py = Join-Path $AppDir ".venv\Scripts\python.exe"
$test = @'
import os, sys
sys.path.insert(0, os.getcwd())
from app.services.history_db import load_history_settings, connect
s = load_history_settings()
print('  settings   :', 'server=' + s.server, 'database=' + s.database, 'auth=' + s.auth, 'enabled=' + str(s.enabled))
try:
    cn = connect(s)
except Exception as exc:
    print('  CONNECT FAILED:', exc)
    raise SystemExit(1)
cur = cn.cursor()
print('  connected  :', *cur.execute('SELECT @@SERVERNAME, DB_NAME(), SUSER_SNAME()').fetchone())
n = cur.execute("SELECT COUNT(*) FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id WHERE s.name IN ('ta','stg')").fetchone()[0]
print('  history tables (ta + stg):', n, 'of 12', '- OK' if n >= 12 else '- MISSING: run titanium_analytics_history.sql in this database')
'@
$tmp = Join-Path $env:TEMP "tal_history_test.py"
Set-Content -Path $tmp -Value $test -Encoding ASCII
Push-Location $AppDir
try { & $py $tmp } finally { Pop-Location; Remove-Item $tmp -ErrorAction SilentlyContinue }
Write-Host ""
Write-Host "The app itself runs as the scheduled task account: " -NoNewline
Write-Host ((Get-ScheduledTask ExtremeAnalyticsLab).Principal.UserId) -ForegroundColor Yellow
Write-Host "That account also needs access to $Database on $SqlServer (see the SQL steps)."
Ok "Done. Undo: copy the .bak_$stamp files back and restart the app."

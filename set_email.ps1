# set_email.ps1 - write the [email] settings into config.local.ini and send a test email.
#
# Run from the extreme_analytics_lab folder (PowerShell from the Start menu):
#
#   .\set_email.ps1                     uses the password already in config.local.ini (asks, hidden,
#                                       only when there is none), sends a test email with the new
#                                       settings and saves them ONLY if the test works
#   .\set_email.ps1 -AskPassword        type a new password (hidden) instead of the saved one
#   .\set_email.ps1 -NoTest             saves the settings without a test
#   .\set_email.ps1 -SaveAnyway         saves them even if the test fails
#   .\set_email.ps1 -To "a@x.com, b@y.com"
#
# On the server (Administrator window, in C:\apps\extreme_analytics_lab):
#   .\set_email.ps1 -Config C:\apps\extreme_analytics_lab\config.local.ini
#
# The password is typed hidden, written only to config.local.ini (never committed or
# packaged) and never shown. A copy of the old file is kept as config.local.ini.bak.

param(
    [string]$Server   = "mail.sofannas.com",
    [int]$Port        = 587,
    [string]$User     = "ablake@sofannas.com",
    [string]$From     = "",
    [string]$FromName = "Titanium Analytics",
    [string]$To       = "ablake8788@outlook.com",
    [string]$Config   = "",
    [System.Security.SecureString]$Password,
    [switch]$NoTest,
    [switch]$SaveAnyway,
    [switch]$AskPassword
)

$ErrorActionPreference = "Stop"
if (-not $Config) { $Config = Join-Path $PSScriptRoot "config.local.ini" }
if (-not $From) { $From = $User }
function Ok($t)   { Write-Host $t -ForegroundColor Green }
function Fail($t) { Write-Host "STOPPED: $t" -ForegroundColor Red; exit 1 }

Write-Host "== Email settings -> $Config ==" -ForegroundColor Cyan
Write-Host "  server : $Server : $Port"
Write-Host "  user   : $User"
Write-Host "  from   : $FromName <$From>"
Write-Host "  to     : $To"
if ($To -match ';') { Fail "Separate the To addresses with commas, not semicolons." }

# ---------------------------------------------------------------- password
function Get-SavedPassword {
    # smtp_password (or password) from the [email] section of config.local.ini; "" when none
    if (-not (Test-Path $Config)) { return "" }
    $in = $false
    foreach ($line in Get-Content $Config -Encoding UTF8) {
        $t = $line.Trim()
        if ($t -match '^\[(.+)\]$') { $in = ($Matches[1].Trim() -ieq "email"); continue }
        if ($in -and $t -match '^(smtp_password|password)\s*=\s*(.*)$') {
            $v = $Matches[2]
            $c = [regex]::Match($v, '\s[;#]')            # inline comment, as the app reads it
            if ($c.Success) { $v = $v.Substring(0, $c.Index) }
            return $v.Trim()
        }
    }
    return ""
}
$plain = ""
if ($Password) {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
} elseif (-not $AskPassword) {
    $plain = Get-SavedPassword
    if ($plain) { Write-Host "  password: the one saved in config.local.ini (use -AskPassword to type a new one)" }
}
if (-not $plain) {
    $sec = Read-Host "Password for $User (hidden)" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}
if (-not $plain) { Fail "No password typed." }
if ($plain -match '\s[;#]' -or $plain -ne $plain.Trim()) {
    Fail "The password starts or ends with a space, or has a space before ; or # - the settings file cannot hold that. Change the password or tell the developer."
}

# ---------------------------------------------------------------- write [email]
$security = if ($Port -eq 465) { "ssl" } else { "starttls" }
$section = @(
    "[email]",
    "; email for the Email buttons - written by set_email.ps1 (never commit this file)",
    "enabled = true",
    "smtp_server = $Server",
    "smtp_port = $Port",
    "security = $security",
    "smtp_user = $User",
    "smtp_password = $plain",
    "from_email = $From",
    "from_name = $FromName",
    "to_email = $To"
)
$lines = @()
if (Test-Path $Config) {
    $lines = @(Get-Content $Config -Encoding UTF8)
}
$start = -1
for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -ieq "[email]") { $start = $i; break } }
if ($start -ge 0) {
    $end = $lines.Count
    for ($j = $start + 1; $j -lt $lines.Count; $j++) { if ($lines[$j].Trim() -match '^\[.+\]$') { $end = $j; break } }
    $before = if ($start -gt 0) { $lines[0..($start - 1)] } else { @() }
    $after  = if ($end -lt $lines.Count) { @("") + $lines[$end..($lines.Count - 1)] } else { @() }
    $lines = @($before) + $section + @($after)
    $what = "replaced"
} else {
    if ($lines.Count -and $lines[-1].Trim() -ne "") { $lines += "" }
    $lines = @($lines) + $section
    $what = "added"
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$newText = ($lines -join "`r`n") + "`r`n"
$plain = $null
function Save-Settings {
    if (Test-Path $Config) { Copy-Item $Config "$Config.bak" -Force }
    [IO.File]::WriteAllText($Config, $newText, $utf8NoBom)
    Ok "  [email] $what in $Config (old copy: config.local.ini.bak)"
}

if ($NoTest) { Save-Settings; Ok "Done. Restart the app to use the new settings."; exit 0 }

# ---------------------------------------------------------------- test with a temporary copy
$root = Split-Path $Config -Parent
$trial = Join-Path $env:TEMP ("tal_email_trial_{0}.ini" -f [guid]::NewGuid().ToString("N"))
[IO.File]::WriteAllText($trial, $newText, $utf8NoBom)
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
Write-Host ""
Write-Host "== Sending a test email to $To ==" -ForegroundColor Cyan
$test = Join-Path $env:TEMP "tal_email_test.py"
@"
import os, sys
os.chdir(r'$root'); sys.path.insert(0, r'$root')
os.environ['APP_CONFIG_LOCAL'] = r'$trial'
from app.services.emailer import load_email_settings, send, EmailError
s = load_email_settings()
if not s.configured:
    print('FAIL', s.problem()); raise SystemExit(1)
try:
    send(s, s.recipients, 'Test email', 'This is a test from Titanium Analytics: the email settings work.', [])
    print('OK sent to', ', '.join(r.address for r in s.recipients))
except EmailError as e:
    print('FAIL', e); raise SystemExit(1)
"@ | Set-Content -Path $test -Encoding ASCII
# Windows PowerShell 5.1 turns anything Python writes to stderr into a stopping error:
# run it with "Continue" and keep every line, so a Python error is shown, not fatal
$prevEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
$all = @(& $py $test 2>&1 | ForEach-Object { "$_" })
$ErrorActionPreference = $prevEap
Remove-Item $test, $trial -ErrorAction SilentlyContinue
$out = if ($all.Count) { $all[-1] } else { "FAIL no answer from Python ($py)" }
if (($all -join "`n") -match "No module named 'app(\.services(\.emailer)?)?'") {
    $out = "FAIL this app folder has no email support yet - deploy the new build (with app\services\emailer.py) first, then run this again"
} elseif ("$out" -notlike "OK*" -and "$out" -notlike "FAIL*") {
    Write-Host "  Python said:" -ForegroundColor Yellow
    $all | Select-Object -Last 6 | ForEach-Object { Write-Host "    $_" -ForegroundColor Yellow }
    $out = "FAIL Python error (see above)"
}
if ("$out" -like "OK*") {
    Ok "  $out"
    Save-Settings
    Ok "Done. Check the inbox (and Junk), then restart the app to use the new settings."
} else {
    Write-Host "  $out" -ForegroundColor Red
    if ($SaveAnyway) {
        Save-Settings
        Write-Host "  Saved anyway (-SaveAnyway)." -ForegroundColor Yellow
    } else {
        Write-Host "  NOT saved - config.local.ini is unchanged. Fix the problem above and run .\set_email.ps1 again." -ForegroundColor Yellow
    }
    exit 1
}

# 4_deploy_to_aws.ps1 - deploy from this PC to the AWS Linux server (EC2, Ubuntu 24.04) over SSH.
# Run from the extreme_analytics_lab folder in a normal PowerShell window. Uses ssh/scp built into
# Windows 10/11. You never type a password here: the EC2 key file (.pem) signs you in.
#
#   First time (once):
#     .\4_deploy_to_aws.ps1 -Server 3.85.10.20 -Key C:\keys\tal-aws.pem -Setup
#     .\4_deploy_to_aws.ps1 -Server 3.85.10.20 -Key C:\keys\tal-aws.pem -UploadConfig C:\keys\config.local.aws.ini
#   Every new build (after .\1_full_rebuild.ps1 and .\2_make_package.ps1):
#     .\4_deploy_to_aws.ps1 -Server 3.85.10.20 -Key C:\keys\tal-aws.pem
#   Other:
#     -Check       only run the checks on the server
#     -Rollback    put the newest backup back
#     -Setup -Domain app.titaniumanalyses.com -Email you@company.com   setup + HTTPS certificate
#
# Server side: deploy_aws\aws_setup_server.sh and deploy_aws\aws_deploy.sh (copied up each time).

param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$Key = "",
    [string]$User = "ubuntu",
    [string]$Zip = ".\deploy_package\extreme_server.zip",
    [switch]$Setup,
    [string]$Domain = "",
    [string]$Email = "",
    [string]$UploadConfig = "",
    [switch]$Check,
    [switch]$Rollback
)

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
function Step($t) { Write-Host ""; Write-Host "== $t ==" -ForegroundColor Cyan }
function Fail($t) { Write-Host ""; Write-Host "STOPPED: $t" -ForegroundColor Red; exit 1 }
function Ok($t)   { Write-Host $t -ForegroundColor Green }

$Kit = Join-Path $PSScriptRoot "deploy_aws"
if (-not (Test-Path $Kit)) { Fail "deploy_aws folder not found - run this from the extreme_analytics_lab folder." }
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    Fail "ssh is not installed. Settings > System > Optional features > Add 'OpenSSH Client', then try again."
}

$sshOpts = @("-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30")
if ($Key) {
    if (-not (Test-Path $Key)) { Fail "Key file $Key not found." }
    $Key = (Resolve-Path $Key).Path
    # OpenSSH refuses a key that other Windows users can read: keep it readable by you only.
    if (Get-Command icacls -ErrorAction SilentlyContinue) { icacls $Key /inheritance:r /grant:r "$($env:USERNAME):(R)" | Out-Null }
    $sshOpts += @("-i", $Key)
}
$target = "$User@$Server"
$RemoteDir = "tal_deploy"          # upload folder in the server user's home (private, chmod 700)

function Send-Lf($file, $remote) {
    # bash needs LF line endings and no BOM - Git on Windows may have changed them
    $dir = Join-Path ([IO.Path]::GetTempPath()) "tal_lf"
    New-Item -ItemType Directory -Force $dir | Out-Null
    $tmp = Join-Path $dir ([IO.Path]::GetFileName($file))
    $text = [IO.File]::ReadAllText($file) -replace "`r`n", "`n"
    [IO.File]::WriteAllText($tmp, $text, (New-Object Text.UTF8Encoding($false)))
    & scp @sshOpts $tmp "${target}:$remote"
    if ($LASTEXITCODE -ne 0) { Fail "Could not copy $([IO.Path]::GetFileName($file)) to $Server (check -Server, -Key, -User and that the AWS security group allows SSH from your IP)." }
    Remove-Item $tmp -Force
}
function Run-Remote($cmd) {
    # output goes straight to the screen; the caller reads $LASTEXITCODE
    & ssh -t @sshOpts $target $cmd
}

Write-Host "== DEPLOY TO AWS - $target ==" -ForegroundColor Cyan

Step "Connect"
& ssh @sshOpts -o BatchMode=yes $target "mkdir -p $RemoteDir && chmod 700 $RemoteDir && echo connected to `$(hostname) - `$(. /etc/os-release; echo `$PRETTY_NAME)"
if ($LASTEXITCODE -ne 0) { Fail "Cannot sign in to $target. Check the server address, the key file (-Key) and that the security group allows SSH (port 22) from your IP." }

if ($Setup) {
    Step "One-time server setup"
    Send-Lf (Join-Path $Kit "aws_setup_server.sh") "$RemoteDir/aws_setup_server.sh"
    $args2 = ""
    if ($Domain) { $args2 += " --domain $Domain" }
    if ($Email)  { $args2 += " --email $Email" }
    Run-Remote "sudo bash ~/$RemoteDir/aws_setup_server.sh$args2"
    if ($LASTEXITCODE -ne 0) { Fail "Setup did not finish - see the messages above." }
    Ok "Setup done. Next: send the server settings with -UploadConfig, then deploy."
    exit 0
}

if ($UploadConfig) {
    Step "Server settings (config.local.ini)"
    if (-not (Test-Path $UploadConfig)) { Fail "$UploadConfig not found." }
    $tmpName = "$RemoteDir/config_upload.ini"
    & scp @sshOpts $UploadConfig "${target}:$tmpName"
    if ($LASTEXITCODE -ne 0) { Fail "Could not copy the settings file." }
    $cmd = "f=/opt/extreme_analytics_lab/config.local.ini; chmod 600 $tmpName; " +
           "sudo sed -i 's/\r`$//' $tmpName; " +
           "if sudo test -f `$f; then sudo cp -p `$f /opt/tal_backups/config.local.ini.bak_`$(date +%Y%m%d-%H%M%S); fi; " +
           "sudo install -o tal -g tal -m 600 $tmpName `$f && rm -f $tmpName && " +
           "(sudo systemctl restart extreme-analytics 2>/dev/null; echo 'config.local.ini installed (owner tal, chmod 600), app restarted')"
    Run-Remote $cmd
    if ($LASTEXITCODE -ne 0) { Fail "Could not install the settings file." }
    Ok "Settings installed. Delete the local copy if it holds passwords you do not need on this PC."
    exit 0
}

Send-Lf (Join-Path $Kit "aws_deploy.sh") "$RemoteDir/aws_deploy.sh"

if ($Check)    { Run-Remote "sudo bash ~/$RemoteDir/aws_deploy.sh --check"; exit $LASTEXITCODE }
if ($Rollback) { Run-Remote "sudo bash ~/$RemoteDir/aws_deploy.sh --rollback"; exit $LASTEXITCODE }

Step "Package"
if (-not (Test-Path $Zip)) { Fail "$Zip not found - run .\2_make_package.ps1 first." }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z = [IO.Compression.ZipFile]::OpenRead((Resolve-Path $Zip))
try {
    if ($z.Entries | Where-Object { $_.FullName -match 'config\.local\.ini$' }) { Fail "config.local.ini is inside the package - not deployed." }
    $e = $z.Entries | Where-Object { $_.FullName -match 'build_info\.json$' } | Select-Object -First 1
    $build = 0
    if ($e) { $r = New-Object IO.StreamReader($e.Open()); try { $build = [int](($r.ReadToEnd() | ConvertFrom-Json).build) } finally { $r.Dispose() } }
} finally { $z.Dispose() }
if (-not $build) { Fail "The package has no build number - run .\1_full_rebuild.ps1 and .\2_make_package.ps1." }
$item = Get-Item $Zip
Write-Host ("  build {0}, {1:N0} KB, made {2}" -f $build, ($item.Length / 1KB), $item.LastWriteTime)

Step "Upload"
& scp @sshOpts $item.FullName "${target}:$RemoteDir/extreme_server.zip"
if ($LASTEXITCODE -ne 0) { Fail "Upload failed." }
Ok "  uploaded"

Step "Deploy on the server"
Run-Remote "sudo bash ~/$RemoteDir/aws_deploy.sh ~/$RemoteDir/extreme_server.zip; rc=`$?; rm -f ~/$RemoteDir/extreme_server.zip; exit `$rc"
if ($LASTEXITCODE -eq 0) {
    Ok "DEPLOYED build $build to $Server."
    Write-Host "Open http://$Server (or https://your-domain) and press Ctrl+F5."
} else {
    Write-Host "Deploy reported problems - see above. The server log is in /opt/tal_backups/deploy_<time>.log" -ForegroundColor Yellow
    exit 1
}

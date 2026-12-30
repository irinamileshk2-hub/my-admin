param([switch]$PauseAiTeam, [switch]$VerifyOnly, [switch]$PauseN8n, [switch]$OpenNpm)
$ErrorActionPreference = "Stop"
$Target = "root@95.140.152.161"
$Domain = "https://productionai.ru"
$Installer = Join-Path $PSScriptRoot "install-ai-admin.ps1"
$Check = Join-Path $PSScriptRoot "check-vps.ps1"
if ($VerifyOnly) {
    & $Check
    & ssh $Target "cd /opt/my-admin && python3 app/public_probe.py productionai.ru"
    if ($LASTEXITCODE -ne 0) { throw "Check HTTPS and the proxy host in NPM" }
    return
}
$Mode = if ($PauseAiTeam) { "pause" } else { "keep" }
$N8nMode = if ($PauseN8n) { "pause-n8n" } else { "keep" }
$Script = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "prepare-production.sh")).Replace("`r","")
$Encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Script))
& ssh -T $Target "echo $Encoded | base64 -d | bash -s -- $Mode $N8nMode"
if ($LASTEXITCODE -ne 0) { throw "VPS precheck stopped before upgrade. Check output above." }
& $Installer -PublicUrl $Domain -DemoAiDaily 0 -SkipExternalProbe -HidePassword
& ssh -T $Target "cd /opt/my-admin && bash scripts/publish-public.sh productionai.ru 95.140.152.161 npm-only"
if ($LASTEXITCODE -ne 0) { throw "NPM network setup failed" }
& ssh -T $Target "cd /opt/my-admin && bash scripts/check-upstream.sh"
if ($LASTEXITCODE -ne 0) { throw "Check public container and NPM network" }
& ssh -T $Target "cd /opt/my-admin && python3 app/public_probe.py productionai.ru"
if ($LASTEXITCODE -ne 0) { Write-Host "HTTPS_PENDING - check NPM and SSL" }
& $Check
if (-not $OpenNpm) { return }
Write-Host "NPM panel via SSH: http://127.0.0.1:8181/ (keep this terminal open)"
& ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -L 127.0.0.1:8181:127.0.0.1:81 $Target

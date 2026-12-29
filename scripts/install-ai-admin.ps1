param(
    [string]$Server = "95.140.152.161",
    [string]$SshUser = "root",
    [switch]$TunnelOnly,
    [switch]$ConfigureVk
)
$ErrorActionPreference = "Stop"
$Target = "$SshUser@$Server"
$SshOptions = @("-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")
function Run-Native {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed: $LASTEXITCODE" }
}
if ($TunnelOnly) {
    Write-Host "Open http://127.0.0.1:8790 (login admin). Keep this window open."
    Run-Native ssh ($SshOptions + @("-o", "ExitOnForwardFailure=yes", "-N", "-L", "8790:127.0.0.1:8790", $Target))
    return
}
$Repo = Split-Path $PSScriptRoot -Parent
$Tmp = Join-Path $env:TEMP ("my-admin-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $Tmp | Out-Null
$Release = Join-Path $Tmp "release.tar.gz"
$EnvFile = Join-Path $Tmp "settings.env"
$VkFile = Join-Path $Tmp "vk.key"
function Read-Secret([string]$Prompt) {
    $Secure = Read-Host $Prompt -AsSecureString
    $Ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($Ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Ptr) }
}
function Env-Value([string]$Value) {
    if ($Value -match "[\r\n'\\]") { throw "Unsupported character in configuration value." }
    return "'" + $Value + "'"
}
try {
    Run-Native git @("-C", $Repo, "archive", "--format=tar.gz", "-o", $Release, "HEAD")
    $RemoteTmp = (& ssh @SshOptions $Target "umask 077; mktemp -d /tmp/my-admin.XXXXXXXX").Trim()
    if ($LASTEXITCODE -ne 0 -or $RemoteTmp -notmatch '^/tmp/my-admin\.[a-zA-Z0-9]+$') { throw "Cannot create remote temporary directory" }
    & ssh @SshOptions $Target "test -s /opt/my-admin/.env"
    $ExistsCode = $LASTEXITCODE
    if ($ExistsCode -notin @(0,1)) { throw "SSH failed: $ExistsCode" }
    if ($ExistsCode -eq 1) {
        $Key = Read-Secret "DeepSeek API key"
        if ([string]::IsNullOrWhiteSpace($Key)) { throw "API key required" }
        $VkKey = Read-Secret "VK community access key (Enter = configure later in web)"
        $Owner = Read-Host "Your personal numeric VK ID (Enter = later)"
        if ([string]::IsNullOrWhiteSpace($Owner)) { $Owner = "0" }
        if ($Owner -notmatch '^\d+$') { throw "VK ID must be numeric" }
        $Bytes = New-Object byte[] 24
        $Rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
        $Password = -join ($Bytes | ForEach-Object { $_.ToString("x2") })
        $Lines = @("ADMIN_PASSWORD=$Password", "LLM_BASE_URL=https://api.deepseek.com", "LLM_MODEL=deepseek-flash",
            ("LLM_API_KEY=" + (Env-Value $Key)), "DEMO_GROUP_ID=244643963", ("DEMO_VK_TOKEN=" + (Env-Value $VkKey)), "DEMO_OWNER_ID=$Owner")
        [IO.File]::WriteAllText($EnvFile, (($Lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
        Run-Native scp ($SshOptions + @($EnvFile, "${Target}:${RemoteTmp}/settings.env"))
    }
    if ($ConfigureVk -and $ExistsCode -eq 0) {
        $VkKey = (Read-Secret "New VK community access key").Trim()
        if ([string]::IsNullOrWhiteSpace($VkKey) -or $VkKey -match "\s") { throw "VK key must be non-empty and contain no spaces" }
        [IO.File]::WriteAllText($VkFile, $VkKey, (New-Object Text.UTF8Encoding($false)))
        Run-Native scp ($SshOptions + @($VkFile, "${Target}:${RemoteTmp}/vk.key"))
    }
    Run-Native scp ($SshOptions + @($Release, "${Target}:${RemoteTmp}/release.tar.gz"))
    $Remote = "set -eu; umask 077; mkdir -p /opt/my-admin; cd /opt/my-admin; if [ ! -s .env ]; then install -m 600 $RemoteTmp/settings.env .env; fi; tar -xzf $RemoteTmp/release.tar.gz; if [ -s $RemoteTmp/vk.key ]; then bash scripts/deploy.sh $RemoteTmp/vk.key; else bash scripts/deploy.sh; fi; rm -rf $RemoteTmp"
    Run-Native ssh ($SshOptions + @($Target, $Remote))
    $RemoteTmp = $null
    Write-Host "Login: admin. Password is shown below (do not share):"
    Run-Native ssh ($SshOptions + @($Target, "grep '^ADMIN_PASSWORD=' /opt/my-admin/.env"))
    Write-Host "To open console: & '$PSCommandPath' -TunnelOnly"
} finally {
    if ($RemoteTmp -match '^/tmp/my-admin\.[a-zA-Z0-9]+$') { & ssh @SshOptions $Target "rm -rf $RemoteTmp" | Out-Null }
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}

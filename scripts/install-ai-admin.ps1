param(
    [string]$Server = "95.140.152.161",
    [string]$SshUser = "root",
    [switch]$TunnelOnly,
    [switch]$ConfigureVk,
    [switch]$ConfigureLlm,
    [switch]$ConfigureReporter,
    [switch]$LiveTest,
    [switch]$SkipExternalProbe,
    [switch]$HidePassword,
    [ValidateRange(-1,1000000)][int]$DemoAiDaily = -1,
    [string]$PublicUrl = "",
    [switch]$Publish,
    [switch]$PublishOnly
)
$ErrorActionPreference = "Stop"
$Target = "$SshUser@$Server"
$SshOptions = @("-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")
function Run-Native {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed: $LASTEXITCODE" }
}
if (($Publish -or $PublishOnly) -and $Server -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "Publish requires VPS IPv4 address" }
if (($Publish -or $PublishOnly) -and $PublicUrl -notmatch '^https://[a-zA-Z0-9.-]+\.[a-zA-Z0-9-]+/?$') {
    throw "Specify -PublicUrl https://your-domain"
}
function Publish-Master {
    $PublicDomain = ([uri]$PublicUrl).Host
    Run-Native ssh ($SshOptions + @($Target, "cd /opt/my-admin && bash scripts/publish-public.sh $PublicDomain $Server"))
    try {
        $Health = Invoke-RestMethod -Uri "$($PublicUrl.TrimEnd('/'))/health" -TimeoutSec 10
        if ($Health.service -ne "my-admin-public" -or $Health.db -ne $true) { throw "Wrong public service" }
        $Blocked = $false
        try { Invoke-WebRequest -Uri "$($PublicUrl.TrimEnd('/'))/master-admin/invites" -UseBasicParsing -TimeoutSec 10 | Out-Null }
        catch { if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 404) { $Blocked = $true } }
        if (-not $Blocked) { throw "Operator route is not blocked" }
        Write-Host "MY_ADMIN_PUBLIC_EXTERNAL_OK $PublicUrl"
    } catch {
        Write-Host "MY_ADMIN_PUBLIC_EXTERNAL_PENDING - DNS, HTTPS or proxy not ready yet."
    }
}
if ($PublishOnly) {
    Publish-Master
    return
}
if ($TunnelOnly) {
    Write-Host "Open http://127.0.0.1:8790 (login admin). Master website: http://127.0.0.1:8791 (HTTPS proxy needed for actual invites). Keep this window open."
    Run-Native ssh ($SshOptions + @("-o", "ExitOnForwardFailure=yes", "-N", "-L", "8790:127.0.0.1:8790", "-L", "8791:127.0.0.1:8791", $Target))
    return
}
$Repo = Split-Path $PSScriptRoot -Parent
$Tmp = Join-Path $env:TEMP ("my-admin-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $Tmp | Out-Null
$Release = Join-Path $Tmp "release.tar.gz"
$EnvFile = Join-Path $Tmp "settings.env"
$VkFile = Join-Path $Tmp "vk.key"
$PatchFile = Join-Path $Tmp "update.env"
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
    $Patch = @()
    if ($DemoAiDaily -ge 0) { $Patch += ("DEMO_AI_DAILY=" + $DemoAiDaily) }
    if ($PublicUrl) {
        if ($PublicUrl -notmatch '^https://[a-zA-Z0-9.-]+\.[a-zA-Z0-9-]+/?$') { throw "PublicUrl must be an HTTPS domain without path" }
        $Patch += ("PUBLIC_BASE_URL=" + $PublicUrl.TrimEnd('/'))
    }
    if ($ConfigureLlm) {
        $Provider = Read-Host "Provider: 1 DeepSeek, 2 Yandex AI Studio, 3 OpenAI (Enter = DeepSeek)"
        if ($Provider -eq "2") {
            $Folder = Read-Host "Yandex Cloud folder ID"
            if ($Folder -notmatch '^[a-zA-Z0-9-]+$') { throw "Invalid folder ID" }
            $Base = "https://ai.api.cloud.yandex.net/v1"
            $Model = "gpt://$Folder/yandexgpt-5.1"
            $Project = $Folder
        } elseif ($Provider -eq "3") {
            $Base = "https://api.openai.com/v1"
            $Model = "gpt-4o-mini"
            $Project = ""
        } elseif ($Provider -eq "1" -or $Provider -eq "") {
            $Base = "https://api.deepseek.com"
            $Model = "deepseek-flash"
            $Project = ""
        } else { throw "Unknown provider" }
        $NewKey = (Read-Secret "API key for selected provider").Trim()
        if ([string]::IsNullOrWhiteSpace($NewKey)) { throw "API key required" }
        $Patch += @("LLM_BASE_URL=$Base", "LLM_MODEL=$Model", "LLM_PROJECT=$Project", ("LLM_API_KEY=" + (Env-Value $NewKey)))
    }
    if ($ConfigureReporter) {
        $Reporter = (Read-Secret "GitHub reporter token (Enter = reuse existing VPS token or skip)").Trim()
        if (-not [string]::IsNullOrWhiteSpace($Reporter)) {
            $Patch += ("GITHUB_REPORTER_TOKEN=" + (Env-Value $Reporter))
        } else { Write-Host "Will try the existing reporter token on VPS; update continues regardless." }
    }
    if ($Patch.Count -gt 0) {
        [IO.File]::WriteAllText($PatchFile, (($Patch -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
        Run-Native scp ($SshOptions + @($PatchFile, "${Target}:${RemoteTmp}/update.env"))
    }
    Run-Native scp ($SshOptions + @($Release, "${Target}:${RemoteTmp}/release.tar.gz"))
    $ReleaseSha = (& git -C $Repo rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $ReleaseSha -notmatch '^[0-9a-f]{40}$') { throw "Cannot identify release commit" }
    $LiveFlag = if ($LiveTest) { "1" } else { "0" }
    $SkipProbeFlag = if ($SkipExternalProbe) { "1" } else { "0" }
    $Remote = "set -eu; export MY_ADMIN_SKIP_EXTERNAL_PROBE=$SkipProbeFlag MY_ADMIN_LIVE_TEST=$LiveFlag MY_ADMIN_RELEASE_SHA=$ReleaseSha; umask 077; mkdir -p /opt/my-admin; cd /opt/my-admin; exec 8>/opt/my-admin-deploy.lock; flock -n 8 || { echo MY_ADMIN_DEPLOY_ALREADY_RUNNING; exit 1; }; if [ -s .env ]; then install -m 600 .env $RemoteTmp/previous.env; export MY_ADMIN_PREVIOUS_ENV=$RemoteTmp/previous.env; fi; if [ ! -s .env ]; then install -m 600 $RemoteTmp/settings.env .env; fi; tar -xzf $RemoteTmp/release.tar.gz; if [ -s $RemoteTmp/update.env ]; then python3 scripts/merge_env.py /opt/my-admin/.env $RemoteTmp/update.env; fi; python3 scripts/reuse_reporter.py /opt/my-admin/.env /opt/ai-team-verify.token || echo GITHUB_REPORTER_CHECK_FAILED; if [ -s $RemoteTmp/vk.key ]; then bash scripts/deploy.sh $RemoteTmp/vk.key || { if [ -s $RemoteTmp/previous.env ]; then install -m 600 $RemoteTmp/previous.env .env; fi; exit 1; }; else bash scripts/deploy.sh || { if [ -s $RemoteTmp/previous.env ]; then install -m 600 $RemoteTmp/previous.env .env; fi; exit 1; }; fi; rm -rf $RemoteTmp"
    Run-Native ssh ($SshOptions + @($Target, $Remote))
    $RemoteTmp = $null
    if ($Publish) { Publish-Master }
    if (-not $HidePassword) {
    Write-Host "Login: admin. Password is shown below (do not share):"
    Run-Native ssh ($SshOptions + @($Target, "grep '^ADMIN_PASSWORD=' /opt/my-admin/.env"))
    }
    Write-Host "To open console: & '$PSCommandPath' -TunnelOnly"
} finally {
    if ($RemoteTmp -match '^/tmp/my-admin\.[a-zA-Z0-9]+$') { & ssh @SshOptions $Target "rm -rf $RemoteTmp" | Out-Null }
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}

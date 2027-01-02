param([switch]$OpenNpm)
$ErrorActionPreference = "Stop"
$Target = "root@95.140.152.161"
$Domain = "productionai.ru"
$Options = @("-o","ConnectTimeout=15","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=4")
$Source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "vps-audit.py"))
$Source = $Source.Replace("`r","")
Write-Host "Checking VPS via SSH (read only)..."
$Raw = $Source | & ssh @Options -T $Target "python3 -"
if ($LASTEXITCODE -ne 0) { throw "SSH audit failed - check SSH and python3" }
$Report = ($Raw | Select-Object -Last 1) | ConvertFrom-Json
if ($Report.version -ne 1) { throw "Invalid VPS report" }
$External = [ordered]@{}
foreach ($Record in @("A","AAAA")) {
    $External[$Record] = @(Resolve-DnsName $Domain -Type $Record -DnsOnly -ErrorAction SilentlyContinue | Where-Object IPAddress | ForEach-Object IPAddress)
}
Add-Type -AssemblyName System.Net.Http
$Handler = New-Object System.Net.Http.HttpClientHandler
$Handler.AllowAutoRedirect = $false
$Client = New-Object System.Net.Http.HttpClient($Handler)
$Client.Timeout = [TimeSpan]::FromSeconds(8)
try {
    foreach ($Url in @("http://$Domain/","https://$Domain/health","https://$Domain/","https://$Domain/master/login","https://$Domain/master-admin/invites")) {
        try {
            $Response = $Client.GetAsync($Url).GetAwaiter().GetResult()
            $Body = $Response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            $Entry = [ordered]@{status=[int]$Response.StatusCode}
            if ($Url -eq "http://$Domain/") { $Entry.redirect_ok = [string]$Response.Headers.Location -eq "https://$Domain/" }
            if ($Url -like "*/health") {
                $Entry.public_ok = $false
                if ($Entry.status -eq 200) {
                    try {
                        $Health = $Body | ConvertFrom-Json -ErrorAction Stop
                        $Entry.public_ok = ($Health.service -eq "my-admin-public" -and $Health.db -eq $true -and $Health.status -eq "ok")
                    } catch { $Entry.invalid_json = $true }
                }
            }
            if ($Url -eq "https://$Domain/") { $Entry.demo = $Body.Contains('id="quick"') }
            if ($Url -like "*/master/login") { $Entry.password_form = $Body.Contains('type="password"') }
            $External[$Url] = $Entry
            $Response.Dispose()
        } catch { $External[$Url] = $_.Exception.GetBaseException().GetType().Name }
    }
} finally { $Client.Dispose() }
$Routes = @($Report.containers | Where-Object { $_.status -eq "running" -and $_.image -match "nginx-proxy-manager|npmplus" } | ForEach-Object { $_.proxy_hosts } | Where-Object { $_.domains -contains $Domain })
$Report | Add-Member -NotePropertyName root_routes -NotePropertyValue $Routes
if ($Routes.Count -ne 1) { Write-Host "NPM_ROOT_ROUTE_COUNT=$($Routes.Count)" }
elseif ($Routes[0].target.server -ne "my-admin-master-web" -or $Routes[0].target.port -ne "8080" -or $Routes[0].target.forward_scheme -ne "http") { Write-Host "NPM_ROOT_TARGET_MISMATCH" }
$Report | Add-Member -NotePropertyName external -NotePropertyValue $External
$Checks = [ordered]@{
    dns = ($External["A"].Count -eq 1 -and $External["A"][0] -eq "95.140.152.161" -and $External["AAAA"].Count -eq 0)
    local_public = ($Report.public.service -eq "my-admin-public" -and $Report.public.db -eq $true)
    local_operator = ($Report.operator.service -eq "my-admin-operator" -and $Report.operator.db -eq $true)
    configured = $Report.public_url_configured
    backup = ($Report.backup_timer -eq "active" -and $Report.verified_backup)
    watchdog = ($Report.watch_timer -eq "active" -and $Report.watch_result -eq "success")
    redirect = ($External["http://$Domain/"].status -in @(301,302,307,308) -and $External["http://$Domain/"].redirect_ok)
    https = ($External["https://$Domain/health"].status -eq 200 -and $External["https://$Domain/health"].public_ok)
    demo = ($External["https://$Domain/"].status -eq 200 -and $External["https://$Domain/"].demo)
    login = ($External["https://$Domain/master/login"].status -eq 200 -and $External["https://$Domain/master/login"].password_form)
    operator_route_blocked = ($External["https://$Domain/master-admin/invites"].status -eq 404)
}
$Report | Add-Member -NotePropertyName checks -NotePropertyValue $Checks
$Missing = @($Checks.Keys | Where-Object { $Checks[$_] -ne $true })
if ($Missing.Count -eq 0) { Write-Host "MY_ADMIN_SITE_CHECKS_OK" }
else { Write-Host ("MY_ADMIN_REVIEW=" + ($Missing -join ",")) }
$File = Join-Path $env:USERPROFILE "my-admin-audit.json"
$Report | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $File -Encoding UTF8
Write-Host "REPORT_SAVED=$File"
$Report.containers | Format-Table name,status,health,restarts -AutoSize
$External | ConvertTo-Json -Depth 4
$Proxies = @($Report.containers | Where-Object { $_.status -eq "running" -and $_.image -match "nginx-proxy-manager|npmplus" })
if ($Proxies.Count -eq 1) {
    $Npm = $Proxies[0]
    $Npm.proxy_hosts | ConvertTo-Json -Depth 6
    $Ports = @($Npm.admin_bindings | Where-Object { $_.address -in @("0.0.0.0","127.0.0.1") } | ForEach-Object { $_.port } | Sort-Object -Unique)
    if ($Ports.Count -eq 1 -and $Ports[0] -match '^\d{1,5}$') {
        Write-Host "NPM_HOST_PORT=$($Ports[0])"
        if ($OpenNpm) {
            Write-Host "Open http://127.0.0.1:8181/ after SSH connects. Ctrl+C closes the tunnel."
            & ssh @Options -N -o ExitOnForwardFailure=yes -L "127.0.0.1:8181:127.0.0.1:$($Ports[0])" $Target
            if ($LASTEXITCODE -ne 0) { throw "NPM tunnel closed" }
        }
    } else { Write-Host "NPM_ADMIN_PORT_UNRESOLVED" }
} else { Write-Host "NPM_RUNNING_COUNT=$($Proxies.Count)" }

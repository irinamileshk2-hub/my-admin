$ErrorActionPreference = "Stop"
$Domain = "productionai.ru"
$File = Join-Path $env:USERPROFILE "my-admin-https.txt"
$Report = @("UTC $([DateTime]::UtcNow.ToString('s'))")
foreach ($Scheme in @("http","https")) {
    $Report += "PC $Scheme"
    $Report += & curl.exe -q -sS --max-time 12 -o NUL -w "status=%{http_code} ip=%{remote_ip} redirect=%{redirect_url} verify=%{ssl_verify_result}" "${Scheme}://$Domain/"
    $Report += "curl_exit=$LASTEXITCODE"
}
$Tcp = New-Object Net.Sockets.TcpClient
try {
    if (-not $Tcp.ConnectAsync($Domain,443).Wait(8000)) { throw "Connection timeout" }
    $Tcp.ReceiveTimeout = 8000
    $Tls = [Net.Security.SslStream]::new($Tcp.GetStream(),$false)
    $Tls.AuthenticateAsClient($Domain)
    $Cert = [Security.Cryptography.X509Certificates.X509Certificate2]::new($Tls.RemoteCertificate)
    $Hash = [Security.Cryptography.SHA256]::Create()
    $Digest = [BitConverter]::ToString($Hash.ComputeHash($Cert.RawData)).Replace("-","")
    $Hash.Dispose()
    $Report += "PC TLS OK issuer=$($Cert.Issuer) expires=$($Cert.NotAfter.ToUniversalTime().ToString('s')) fingerprint=$Digest"
} catch { $Report += "PC TLS ERROR $($_.Exception.GetBaseException().Message)" }
finally { $Tcp.Dispose() }
$Code = @'
import http.client,ssl,socket,hashlib
name="productionai.ru"
for address in ("127.0.0.1",name):
    try:
        c=http.client.HTTPConnection(address,80,timeout=7)
        c.request("GET","/",headers={"Host":name})
        r=c.getresponse()
        print("VPS",address,"HTTP",r.status,"location",r.getheader("Location"))
        c.close()
    except Exception as e: print("VPS HTTP",address,str(e))
    try:
        with socket.create_connection((address,443),timeout=7) as raw:
            with ssl.create_default_context().wrap_socket(raw,server_hostname=name) as s:
                cert=s.getpeercert()
                print("VPS",address,"TLS OK",cert["subjectAltName"],cert["notAfter"],"fingerprint",hashlib.sha256(s.getpeercert(True)).hexdigest().upper())
    except Exception as e: print("VPS TLS",address,str(e))
'@
$Report += $Code | & ssh -T -o ConnectTimeout=10 root@95.140.152.161 "python3 -"
$Report | Set-Content -LiteralPath $File -Encoding UTF8
$Report
Write-Host "REPORT_SAVED=$File"

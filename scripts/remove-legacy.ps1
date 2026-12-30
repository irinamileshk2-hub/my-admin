param([switch]$Apply)
$ErrorActionPreference = "Stop"
$Mode = if ($Apply) { "--apply" } else { "--preview" }
$Script = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "remove-legacy.py")).Replace("`r","")
$Script | & ssh -T -o ServerAliveInterval=15 root@95.140.152.161 "python3 - $Mode"
if ($LASTEXITCODE -ne 0) { throw "Cleanup incomplete. See status above." }

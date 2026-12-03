# Start InvoiceIQ on this laptop and publish it through a free Cloudflare quick tunnel (no account, no card).
#
#   $env:GEMINI_API_KEY="..."; $env:INVOICEIQ_ACCESS_PASSWORD="..."
#   powershell -ExecutionPolicy Bypass -File scripts\start_public.ps1
#
# Prints a https://<random>.trycloudflare.com link (login: user "demo" + your password).
# The link works while this window stays open and the laptop is awake; it changes on every start.
# Ctrl+C stops both. Secrets come from the environment and are never written to disk.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $env:INVOICEIQ_ACCESS_PASSWORD) { Write-Host "Set `$env:INVOICEIQ_ACCESS_PASSWORD first (protects the public link)." -ForegroundColor Red; exit 1 }
if (-not $env:GEMINI_API_KEY) { Write-Host "No GEMINI_API_KEY: extraction will use the rules fallback (not AI)." -ForegroundColor Yellow }

$cf = Join-Path $root ".tools\cloudflared.exe"
if (-not (Test-Path $cf)) {
    New-Item -ItemType Directory -Force (Join-Path $root ".tools") | Out-Null
    Write-Host "Downloading cloudflared ..."
    Invoke-WebRequest "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile $cf
}
if (-not (Test-Path (Join-Path $root "frontend\dist\index.html"))) {
    Write-Host "Building the UI ..."
    Push-Location frontend; npm ci; npm run build; Pop-Location
}

$env:INVOICEIQ_ENVIRONMENT = "production"
if (-not $env:INVOICEIQ_LLM_PROVIDER) { $env:INVOICEIQ_LLM_PROVIDER = "auto" }
python scripts/init_db.py | Out-Null

$server = Start-Process python -PassThru -NoNewWindow -ArgumentList @(
    "-m", "uvicorn", "app.main:create_app", "--factory", "--app-dir", "backend",
    "--host", "127.0.0.1", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*")
$log = Join-Path $env:TEMP "invoiceiq-tunnel.log"
if (Test-Path $log) { Remove-Item $log -Force }
$tunnel = Start-Process $cf -PassThru -NoNewWindow -RedirectStandardError $log -ArgumentList @(
    "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8000")

try {
    $url = $null
    for ($i = 0; $i -lt 60 -and -not $url; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Path $log) { $m = Select-String -Path $log -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
                              if ($m) { $url = $m.Matches[0].Value } }
    }
    if (-not $url) { throw "Tunnel did not start; see $log" }
    Write-Host ""
    Write-Host "  InvoiceIQ is live:  $url" -ForegroundColor Green
    Write-Host "  Login: demo / (your INVOICEIQ_ACCESS_PASSWORD)   - give it ~30 s for the link to resolve"
    Write-Host "  Keep this window open. Ctrl+C to stop."
    Write-Host ""
    Wait-Process -Id $server.Id
} finally {
    foreach ($p in @($tunnel, $server)) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force } }
}

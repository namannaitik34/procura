# Runs both real-model evaluations for one test set. Asks for the Anthropic API key with a hidden prompt
# (never echoed, never written to disk) unless ANTHROPIC_API_KEY is already set.
#   .\run_eval.ps1              # Project Alpha (development set)
#   .\run_eval.ps1 -Set beta    # Project Beta (held-out set)
#   .\run_eval.ps1 -Set real_swbd   # real public switchboard documents (practice set; compliance only)
#   .\run_eval.ps1 -Set real_gen    # real public generator documents (blind set; compliance only)
#   .\run_eval.ps1 -Set real_xfmr   # real public transformer documents (blind set; compliance only)
#   .\run_eval.ps1 -Set real_ups    # real public UPS documents (blind set; compliance only)
# Results are saved to eval/results/ so they can be read later.

param([ValidateSet("alpha", "beta", "real_swbd", "real_gen", "real_xfmr", "real_ups")][string]$Set = "alpha")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Some host apps set ANTHROPIC_BASE_URL to their own proxy,
# which rejects a normal API key with 401 "Invalid bearer token". Talk to the Anthropic API directly.
if ($env:ANTHROPIC_BASE_URL) {
    Write-Host "Ignoring ANTHROPIC_BASE_URL set by the host shell; using the Anthropic API directly." -ForegroundColor Yellow
    Remove-Item Env:ANTHROPIC_BASE_URL
}
if ($env:ANTHROPIC_AUTH_TOKEN) { Remove-Item Env:ANTHROPIC_AUTH_TOKEN }

if (-not $env:ANTHROPIC_API_KEY) {
    $secure = Read-Host "Paste your Anthropic API key (input hidden)" -AsSecureString
    $env:ANTHROPIC_API_KEY = [Net.NetworkCredential]::new('', $secure).Password
}
if (-not $env:ANTHROPIC_API_KEY) { Write-Error "No API key given."; exit 1 }

# Check the format before spending anything. Prints only the shared prefix and the length, never the key.
$k = $env:ANTHROPIC_API_KEY.Trim().Trim('"').Trim("'")
$env:ANTHROPIC_API_KEY = $k
$kind = if ($k.StartsWith("sk-ant-api") -or $k.StartsWith("sk-ant-usr")) { "ok" }
        elseif ($k.StartsWith("apikey_")) { "That is the key's ID from the Console list, not the key itself." }
        elseif ($k.StartsWith("sk-ant-oat")) { "That is an OAuth token, not an API key." }
        elseif ($k.StartsWith("sk-ant-admin")) { "That is an Admin API key; it cannot call models." }
        else { "That does not look like an Anthropic API key." }
$prefix = @("sk-ant-api", "sk-ant-usr", "sk-ant-oat", "sk-ant-admin", "apikey_") | Where-Object { $k.StartsWith($_) } | Select-Object -First 1
if (-not $prefix) { $prefix = "(unrecognised - not shown)" }
Write-Host ("Key check: starts with '{0}', {1} characters." -f $prefix, $k.Length)
if ($kind -ne "ok") { Write-Host "Note: $kind Testing it with Anthropic anyway (free call)..." -ForegroundColor Yellow }

$deps = Join-Path $env:USERPROFILE ".procura\deps"
$env:PYTHONPATH = "$deps;$PSScriptRoot"

# Free authentication test: listing models costs nothing. Stop here unless Anthropic accepts the key.
$auth = python -c "import anthropic`ntry:`n    anthropic.Anthropic().models.list(limit=1); print('OK')`nexcept anthropic.APIStatusError as e:`n    print(f'HTTP {e.status_code}: {e.message}')`nexcept Exception as e:`n    print(type(e).__name__ + ': ' + str(e)[:200])" 2>&1 | Select-Object -Last 1
if ("$auth" -ne "OK") {
    Remove-Item Env:ANTHROPIC_API_KEY
    Write-Host "Anthropic did not accept this key (free test, nothing billed): $auth" -ForegroundColor Red
    Write-Host "Use a key from console.anthropic.com > Settings > API Keys > Create Key, copied from the dialog shown right after creation." -ForegroundColor Red
    exit 1
}
Write-Host "Key accepted by Anthropic (free test). Starting the evaluation." -ForegroundColor Green
$env:PYTHONIOENCODING = "utf-8"
New-Item -ItemType Directory -Force eval\results | Out-Null
if ($Set -like "real_*") {
    python eval/fetch_real_docs.py
    if ($LASTEXITCODE -ne 0) { Write-Host "The real documents are missing or changed; not scoring." -ForegroundColor Red; exit 1 }
    $stamp = Get-Date -Format "yyyyMMdd_HHmm"
    Write-Host "`n=== [$Set] Compliance accuracy on real public documents ===" -ForegroundColor Cyan
    python eval/run_compliance_eval.py --gold "eval/gold/${Set}_compliance.json" 2>&1 | Tee-Object -FilePath "eval\results\${Set}_compliance_${stamp}.txt"
    Write-Host "`nDone. Results saved in eval\results\. You can close this tab; the key goes with it." -ForegroundColor Green
    exit 0
}
$prefix = if ($Set -eq "alpha") { "" } else { "beta_" }

Write-Host "`n=== [$Set] Compliance accuracy (4 model calls) ===" -ForegroundColor Cyan
python eval/run_compliance_eval.py --gold "eval/gold/project_${Set}_compliance.json" 2>&1 | Tee-Object -FilePath "eval\results\${prefix}compliance.txt"

Write-Host "`n=== [$Set] Full chain: compliance -> bid leveling -> gold check (about 7 model calls) ===" -ForegroundColor Cyan
python eval/run_pipeline_eval.py --gold "eval/gold/project_${Set}_bids.json" 2>&1 | Tee-Object -FilePath "eval\results\${prefix}pipeline.txt"

Write-Host "`nDone. Results saved in eval\results\. You can close this tab; the key goes with it." -ForegroundColor Green

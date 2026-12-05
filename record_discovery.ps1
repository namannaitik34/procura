# Records the two discovery specialists (equivalent products, new suppliers) on the demo project with the real model,
# so "Load recorded run" shows them. Searches the sample library, not the web.
# About 11 model calls, roughly $0.50. Writes demo/snapshot/products.json and suppliers.json.
# The key is read with a hidden prompt, kept only in this process, and never written to disk.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Some host apps set ANTHROPIC_BASE_URL to their own proxy, which rejects a normal API key (401). Use the API directly.
if ($env:ANTHROPIC_BASE_URL) { Remove-Item Env:ANTHROPIC_BASE_URL }
if ($env:ANTHROPIC_AUTH_TOKEN) { Remove-Item Env:ANTHROPIC_AUTH_TOKEN }
if (-not $env:ANTHROPIC_API_KEY) {
    $secure = Read-Host "Anthropic API key (input hidden)" -AsSecureString
    $env:ANTHROPIC_API_KEY = [Net.NetworkCredential]::new('', $secure).Password
}
$deps = Join-Path $env:USERPROFILE ".procura\deps"
if (Test-Path $deps) { $env:PYTHONPATH = "$deps;$PSScriptRoot" } else { $env:PYTHONPATH = "$PSScriptRoot" }

$env:PYTHONIOENCODING = "utf-8"
python demo/record_discovery.py

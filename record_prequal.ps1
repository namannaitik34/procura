# Records the vendor pre-qualification step for a demo project with the real model, so "Load recorded run" shows it.
# One model call per seller (3 calls, about $0.20). Writes prequal_<vendor_id>.json into that project's snapshot folder.
# Usage: .\record_prequal.ps1          (Project Alpha)
#        .\record_prequal.ps1 beta     (Project Beta)
param([string]$Project = "alpha")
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

python demo/record_prequal.py $Project

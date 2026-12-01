# Starts the Procura demo UI at http://127.0.0.1:8765
# Press Enter at the key prompt to skip it: the recorded run still works, live runs are disabled.
# The key is read with a hidden prompt, kept only in this process, and never written to disk.

param([int]$Port = 8765, [switch]$NoKey)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Some host apps set ANTHROPIC_BASE_URL to their own proxy, which rejects a normal API key (401). Use the API directly.
if ($env:ANTHROPIC_BASE_URL) { Remove-Item Env:ANTHROPIC_BASE_URL }
if ($env:ANTHROPIC_AUTH_TOKEN) { Remove-Item Env:ANTHROPIC_AUTH_TOKEN }

if (-not $NoKey -and -not $env:ANTHROPIC_API_KEY) {
    $secure = Read-Host "Anthropic API key for live runs (input hidden, Enter to skip)" -AsSecureString
    $plain = [Net.NetworkCredential]::new('', $secure).Password
    if ($plain) { $env:ANTHROPIC_API_KEY = $plain }
}

$deps = Join-Path $env:USERPROFILE ".procura\deps"
if (Test-Path $deps) { $env:PYTHONPATH = "$deps;$PSScriptRoot" } else { $env:PYTHONPATH = "$PSScriptRoot" }
Start-Process "http://127.0.0.1:$Port"
python -m procura.ui --port $Port

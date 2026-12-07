# Private deployment in one command: Procura on this machine with an open-weight model served locally by Ollama.
# No API key, no cloud: every connection that is not to this machine is blocked inside Procura (offline mode),
# discovery searches the local library (data\library) instead of the web.
#
#   .\run_private.ps1                  # start the web app at http://127.0.0.1:8765
#   .\run_private.ps1 -Mcp             # start the MCP server (stdio) for Amber instead
#   .\run_private.ps1 -Eval            # score the local model on the same gold answers as the cloud model
#   .\run_private.ps1 -Eval -Set beta  # the same on Project Beta (the held-out set)
#   .\run_private.ps1 -Model qwen3:4b  # pick the model (default: chosen from your GPU memory)
#
# Needs Ollama (https://ollama.com/download) installed once. The first run downloads the model (a few GB);
# after that it works with the network unplugged.

param([string]$Model = "", [int]$Port = 8765, [int]$Ctx = 32768, [switch]$Mcp, [switch]$Eval,
      [ValidateSet("alpha", "beta")][string]$Set = "alpha")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Ollama is not installed. Install it once from https://ollama.com/download, then run this again." -ForegroundColor Red
    exit 1
}

# Pick a model that fits the GPU: 8B parameters needs about 6 GB of GPU memory, 4B about 3 GB.
if (-not $Model) { $Model = $env:PROCURA_LOCAL_MODEL }
if (-not $Model) {
    $vramMb = 0
    try { $vramMb = [int]((nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1).Trim()) } catch {}
    $Model = if ($vramMb -ge 7000) { "qwen3:8b" } else { "qwen3:4b" }
    Write-Host ("GPU memory: {0} MB -> model {1}" -f $vramMb, $Model)
}

# Start the local model server if it is not running yet (it listens on this machine only).
$api = "http://127.0.0.1:11434"
function Test-Ollama { try { Invoke-RestMethod "$api/api/tags" -TimeoutSec 2 | Out-Null; $true } catch { $false } }
if (-not (Test-Ollama)) {
    Write-Host "Starting the local model server..."
    Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 30 -and -not (Test-Ollama); $i++) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-Ollama)) { Write-Host "The local model server did not start." -ForegroundColor Red; exit 1 }
}
$have = (Invoke-RestMethod "$api/api/tags").models | ForEach-Object { $_.name }
if ($have -notcontains $Model -and $have -notcontains "${Model}:latest") {
    Write-Host "Downloading $Model once (a few GB)..."
    ollama pull $Model
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not download $Model." -ForegroundColor Red; exit 1 }
}

# Private mode for this process only: local model, local library, no cloud credentials, outside connections blocked.
$env:PROCURA_OFFLINE = "1"
$env:PROCURA_BACKEND = "local"
$env:PROCURA_LOCAL_MODEL = $Model
$env:PROCURA_NUM_CTX = "$Ctx"
$env:OLLAMA_HOST = $api
foreach ($v in "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL") {
    if (Test-Path "Env:$v") { Remove-Item "Env:$v" }
}
$deps = Join-Path $env:USERPROFILE ".procura\deps"
if (Test-Path $deps) { $env:PYTHONPATH = "$deps;$PSScriptRoot" } else { $env:PYTHONPATH = "$PSScriptRoot" }
$env:PYTHONIOENCODING = "utf-8"

if ($Eval) {
    New-Item -ItemType Directory -Force eval\results | Out-Null
    $tag = $Model -replace "[^A-Za-z0-9]+", "_"
    $out = if ($Set -eq "alpha") { "local_${tag}_compliance.txt" } else { "local_${Set}_${tag}_compliance.txt" }
    Write-Host "`n=== [$Set] Compliance accuracy, local model $Model (same gold answers as the cloud run) ===" -ForegroundColor Cyan
    python eval/run_compliance_eval.py --gold "eval/gold/project_${Set}_compliance.json" 2>&1 | Tee-Object -FilePath "eval\results\$out"
    exit $LASTEXITCODE
}
if ($Mcp) {
    python -m procura.server
    exit $LASTEXITCODE
}
Write-Host "Private mode: model $Model on this machine, nothing leaves it. Open http://127.0.0.1:$Port" -ForegroundColor Green
Start-Process "http://127.0.0.1:$Port"
python -m procura.ui --host 127.0.0.1 --port $Port

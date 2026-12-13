<#
.SYNOPSIS
    CHIMERA S11B T1 Local GPU Micro-Subagent Launcher (win-desktop GTX 1650 4 GiB GDDR6).
.DESCRIPTION
    Starts a zero-cloud-quota OpenAI-compatible local SLM (`Qwen2.5-Coder-3B-Instruct` Q4_K_M,
    ~2.2 GiB VRAM, ~50-70 tok/s) via `llama-server` or `ollama` bound to Tailscale + loopback on
    port 11435 so DaoChienThang and win-desktop route T1 trace compression & micro-patches locally.
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File E:\DEV\chimera-tp\scripts\start_win_desktop_t1_slm.ps1 -CheckOnly
    powershell -NoProfile -ExecutionPolicy Bypass -File E:\DEV\chimera-tp\scripts\start_win_desktop_t1_slm.ps1 -ModelPath D:\Models\qwen2.5-coder-3b-instruct-q4_k_m.gguf
#>
[CmdletBinding()]
param(
    [string]$ModelPath = "",
    [int]$Port = 11435,
    [int]$CtxSize = 4096,
    [int]$GpuLayers = 99,
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
Write-Host "[CHIMERA-S11B-T1-SLM] Probing GTX 1650 & local inference runtimes..."

$llamaSrv = Get-Command "llama-server" -ErrorAction SilentlyContinue
$ollama   = Get-Command "ollama" -ErrorAction SilentlyContinue

Write-Host ("  llama-server: " + $(if ($llamaSrv) { $llamaSrv.Source } else { "NOT FOUND (install: winget install ggml.llama.cpp)" }))
Write-Host ("  ollama:       " + $(if ($ollama)   { $ollama.Source }   else { "NOT FOUND (install: winget install Ollama.Ollama)" }))

if ($CheckOnly) {
    Write-Host "  Target endpoint for CHIMERA T1: http://100.72.186.41:$Port/v1"
    exit 0
}

if ($llamaSrv -and $ModelPath -and (Test-Path -LiteralPath $ModelPath)) {
    Write-Host "[CHIMERA-S11B-T1-SLM] Starting llama-server on 0.0.0.0:$Port (n-gpu-layers=$GpuLayers ctx=$CtxSize)..."
    & $llamaSrv.Source -m $ModelPath --host 0.0.0.0 --port $Port -ngl $GpuLayers -c $CtxSize --parallel 2 --flash-attn
    exit $LASTEXITCODE
}

if ($ollama) {
    Write-Host "[CHIMERA-S11B-T1-SLM] Starting Ollama with qwen2.5-coder:3b on 0.0.0.0:$Port..."
    $env:OLLAMA_HOST = "0.0.0.0:$Port"
    $env:OLLAMA_KEEP_ALIVE = "15m"
    & $ollama.Source pull qwen2.5-coder:3b
    & $ollama.Source serve
    exit $LASTEXITCODE
}

Write-Warning "Install llama.cpp (`winget install ggml.llama.cpp`) or Ollama (`winget install Ollama.Ollama`) on win-desktop, then re-run."
exit 0

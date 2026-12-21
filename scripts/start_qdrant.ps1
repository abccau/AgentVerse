<#
.SYNOPSIS
    Starts the persistent AgentVerse Qdrant container via Docker Compose.
.DESCRIPTION
    Intended for manual startup or a Windows Scheduled Task running at user sign-in.
    Waits a bounded number of retries for Docker Engine to become ready, then runs
    `docker compose -f docker-compose.rag.yml up -d`.
    Never deletes or resets the named Qdrant volume.
#>
param(
    [int]$MaxRetries = 12,
    [int]$RetryDelaySeconds = 10
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $RepoRoot "docker-compose.rag.yml"

if (-not (Test-Path $ComposeFile)) {
    Write-Error "Compose file not found: $ComposeFile"
    exit 1
}

Write-Host "[AgentVerse] Waiting for Docker Engine to be ready (max $MaxRetries attempts)..."
$ready = $false
for ($i = 1; $i -le $MaxRetries; $i++) {
    docker info --format '{{.ServerVersion}}' *> $null
    if ($LASTEXITCODE -eq 0) {
        $ready = $true
        break
    }
    Write-Host "[AgentVerse] Docker Engine not ready yet (attempt $i/$MaxRetries). Retrying in ${RetryDelaySeconds}s..."
    Start-Sleep -Seconds $RetryDelaySeconds
}

if (-not $ready) {
    Write-Warning "[AgentVerse] Docker Engine did not become ready in time. Ensure Docker Desktop is installed and started (auto-start at sign-in recommended). Normal chat will still run; Knowledge Base will report Qdrant unavailable."
    exit 1
}

Write-Host "[AgentVerse] Starting Qdrant service via docker compose..."
docker compose -f $ComposeFile up -d
if ($LASTEXITCODE -ne 0) {
    Write-Error "[AgentVerse] Failed to start Qdrant container."
    exit $LASTEXITCODE
}

Write-Host "[AgentVerse] Qdrant startup requested. Check health at http://127.0.0.1:6333/readyz or http://localhost:8000/rag/health."


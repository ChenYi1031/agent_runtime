# Agent Runtime 一键启动：Postgres/Redis (docker) + 后端 8000 + 前端 5173
# 用法：在仓库根目录执行  powershell -ExecutionPolicy Bypass -File scripts\start_dev.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "== 1/3 容器 (postgres 15433 + redis 16379)" -ForegroundColor Cyan
# Docker daemon 未运行时给出明确提示并退出（避免半启动状态）
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker daemon 未运行，尝试启动 Docker Desktop..." -ForegroundColor Yellow
    $dd = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $dd) { Start-Process $dd; "Docker Desktop launching..." }
    else { Write-Host "未找到 Docker Desktop，请手动启动 Docker 后重试" -ForegroundColor Red; exit 1 }
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep 5
        docker info *> $null
        if ($LASTEXITCODE -eq 0) { break }
    }
    if ($LASTEXITCODE -ne 0) { Write-Host "Docker 120s 内未就绪，请手动启动后重试" -ForegroundColor Red; exit 1 }
}
docker compose up -d
docker compose ps --format "table {{.Name}}\t{{.Status}}"

Write-Host "== 2/3 后端 uvicorn :8000（真实 LLM 来自 .env）" -ForegroundColor Cyan
if (-not (Test-NetConnection localhost -Port 8000 -InformationLevel Quiet -WarningAction SilentlyContinue)) {
    Start-Process -FilePath "$root\.venv\Scripts\python.exe" -ArgumentList "-m","uvicorn","runtime.api.app:app","--port","8000" `
      -WorkingDirectory $root -WindowStyle Normal
} else {
    Write-Host "8000 已有后端在跑，跳过启动"
}

Write-Host "== 3/3 前端 vite :5173" -ForegroundColor Cyan
if (-not (Test-NetConnection localhost -Port 5173 -InformationLevel Quiet -WarningAction SilentlyContinue)) {
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k","npm run dev" -WorkingDirectory "$root\frontend" -WindowStyle Normal
} else {
    Write-Host "5173 已有前端在跑，跳过启动"
}

Start-Sleep 6
$ok = try { (Invoke-WebRequest -UseBasicParsing http://localhost:8000/api/v1/scenarios -Headers @{"X-Tenant-Id"="t1"}).StatusCode } catch { 0 }
Write-Host "后端 http://localhost:8000 -> $ok"
Write-Host "前端 http://localhost:5173  （浏览器打开）"
Write-Host "提示：右上角切换 demo 身份（risk_approver 审批 / analyst 建任务 / intern 看越权拦截）"

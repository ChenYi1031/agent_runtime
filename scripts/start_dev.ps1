# Agent Runtime 一键启动：Postgres/Redis (docker) + 后端 8000 + 前端 5173
# 用法：在仓库根目录执行  powershell -ExecutionPolicy Bypass -File scripts\start_dev.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "== 1/3 容器 (postgres 15433 + redis 16379)" -ForegroundColor Cyan
docker compose up -d
docker compose ps --format "table {{.Name}}\t{{.Status}}"

Write-Host "== 2/3 后端 uvicorn :8000（真实 LLM 来自 .env）" -ForegroundColor Cyan
Start-Process -FilePath "$root\.venv\Scripts\python.exe" -ArgumentList "-m","uvicorn","runtime.api.app:app","--port","8000" `
  -WorkingDirectory $root -WindowStyle Normal

Write-Host "== 3/3 前端 vite :5173" -ForegroundColor Cyan
Start-Process -FilePath "cmd.exe" -ArgumentList "/k","npm run dev" -WorkingDirectory "$root\frontend" -WindowStyle Normal

Start-Sleep 6
$ok = try { (Invoke-WebRequest -UseBasicParsing http://localhost:8000/api/v1/scenarios -Headers @{"X-Tenant-Id"="t1"}).StatusCode } catch { 0 }
Write-Host "后端 http://localhost:8000 -> $ok"
Write-Host "前端 http://localhost:5173  （浏览器打开）"
Write-Host "提示：右上角切换 demo 身份（risk_approver 审批 / analyst 建任务 / intern 看越权拦截）"

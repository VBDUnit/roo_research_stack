$ErrorActionPreference = "Stop"

# Корневой путь — там где лежит этот скрипт
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Install-Mcp([string]$folderName) {
    $mcpPath = Join-Path $root $folderName
    if (-not (Test-Path $mcpPath)) {
        Write-Error "Не найдена папка $folderName в $root"
        return
    }

    Write-Host ""
    Write-Host "==> Устанавливаю $folderName" -ForegroundColor Cyan

    $venv = Join-Path $mcpPath ".venv"
    if (Test-Path $venv) {
        Write-Host "  venv уже существует, обновляю зависимости" -ForegroundColor Yellow
    } else {
        Write-Host "  создаю venv..." -ForegroundColor Gray
        python -m venv $venv
    }

    $pyExe  = Join-Path $venv "Scripts\python.exe"
    $pipExe = Join-Path $venv "Scripts\pip.exe"
    $reqs   = Join-Path $mcpPath "requirements.txt"

    & $pyExe -m pip install --upgrade pip --quiet
    & $pipExe install -r $reqs

    Write-Host "  готово." -ForegroundColor Green
}

Install-Mcp "websearch-mcp"
Install-Mcp "webfetch-mcp"
Install-Mcp "recyclebin-mcp"
Install-Mcp "parallel-web-invoke-mcp"

# Рабочая папка для исследований — recyclebin сможет удалять ТОЛЬКО внутри неё.
# По умолчанию кладём в Documents текущего пользователя.
$researchRoot = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "research-tmp"
if (-not (Test-Path $researchRoot)) {
    New-Item -ItemType Directory -Path $researchRoot -Force | Out-Null
}

$webSearchPython = Join-Path $root "websearch-mcp\.venv\Scripts\python.exe"
$webSearchScript = Join-Path $root "websearch-mcp\websearch_tool.py"
$webFetchPython  = Join-Path $root "webfetch-mcp\.venv\Scripts\python.exe"
$webFetchScript  = Join-Path $root "webfetch-mcp\webfetch_tool.py"
$recycleBinPython = Join-Path $root "recyclebin-mcp\.venv\Scripts\python.exe"
$recycleBinScript = Join-Path $root "recyclebin-mcp\recyclebin_tool.py"
$pwInvokePython   = Join-Path $root "parallel-web-invoke-mcp\.venv\Scripts\python.exe"
$pwInvokeScript   = Join-Path $root "parallel-web-invoke-mcp\parallel_web_invoke_tool.py"

Write-Host ""
Write-Host "============================================" -ForegroundColor Green
Write-Host "Установка завершена. Пути для mcp_settings.json:" -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Green
Write-Host ""
Write-Host "websearch:" -ForegroundColor Yellow
Write-Host "  command: $webSearchPython"
Write-Host "  args:    $webSearchScript"
Write-Host ""
Write-Host "webfetch:" -ForegroundColor Yellow
Write-Host "  command: $webFetchPython"
Write-Host "  args:    $webFetchScript"
Write-Host ""
Write-Host "recyclebin:" -ForegroundColor Yellow
Write-Host "  command: $recycleBinPython"
Write-Host "  args:    $recycleBinScript"
Write-Host "  RECYCLEBIN_ROOT: $researchRoot"
Write-Host ""
Write-Host "parallel_web_invoke:" -ForegroundColor Yellow
Write-Host "  command: $pwInvokePython"
Write-Host "  args:    $pwInvokeScript"
Write-Host ""

$webSearchPyEsc = $webSearchPython -replace '\\','\\\\'
$webSearchScEsc = $webSearchScript -replace '\\','\\\\'
$webFetchPyEsc  = $webFetchPython  -replace '\\','\\\\'
$webFetchScEsc  = $webFetchScript  -replace '\\','\\\\'
$recycleBinPyEsc = $recycleBinPython -replace '\\','\\\\'
$recycleBinScEsc = $recycleBinScript -replace '\\','\\\\'
$pwInvokePyEsc   = $pwInvokePython   -replace '\\','\\\\'
$pwInvokeScEsc   = $pwInvokeScript   -replace '\\','\\\\'
$researchRootEsc = $researchRoot   -replace '\\','\\\\'

$jsonTemplate = @"
{
  "mcpServers": {
    "websearch": {
      "command": "$webSearchPyEsc",
      "args": ["$webSearchScEsc"],
      "alwaysAllow": ["web_search"],
      "disabled": false
    },
    "webfetch": {
      "command": "$webFetchPyEsc",
      "args": ["$webFetchScEsc"],
      "alwaysAllow": ["fetch_url"],
      "disabled": false
    },
    "recyclebin": {
      "command": "$recycleBinPyEsc",
      "args": ["$recycleBinScEsc"],
      "env": { "RECYCLEBIN_ROOT": "$researchRootEsc" },
      "alwaysAllow": ["move_to_trash"],
      "disabled": false
    },
    "parallel_web_invoke": {
      "command": "$pwInvokePyEsc",
      "args": ["$pwInvokeScEsc"],
      "alwaysAllow": ["fetch"],
      "disabled": false
    }
  }
}
"@

$templatePath = Join-Path $root "mcp_settings_template.json"
[System.IO.File]::WriteAllText($templatePath, $jsonTemplate, (New-Object System.Text.UTF8Encoding $false))
Write-Host "Создан файл с готовыми путями: $templatePath" -ForegroundColor Cyan
Write-Host ""
Write-Host "ВАЖНО: research-tmp создана в $researchRoot" -ForegroundColor Cyan
Write-Host "recyclebin может удалять ТОЛЬКО внутри этой папки." -ForegroundColor Cyan

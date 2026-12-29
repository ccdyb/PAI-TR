param(
    [switch]$DryRun,
    [switch]$SkipGpu,
    [switch]$SkipPdf
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$Root = Split-Path -Parent $PSScriptRoot
$LlamaDir = Join-Path $Root "PAI-R\llama"
$LlamaCudaDir = Join-Path $Root "PAI-R\llama-cuda"
$ModelsDir = Join-Path $Root "PAI-R\models"
$TempDir = Join-Path $Root ".setup-tmp"
$ExtDir = Join-Path $Root "PAI-TR\extension"

$CpuZipUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13753/llama-b13753-bin-win-cpu-x64.zip"
$CpuZipSha = "497db552506fef476baed254a461ad7c5d2979d437202d23b1ab2cb7b0887d59"

$ModelUrl = "https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/main/Hy-MT3-1.8B-Q4_K_M.gguf"
$ModelSha = "bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942"
$ModelFile = Join-Path $ModelsDir "Hy-MT3-1.8B-Q4_K_M.gguf"

$CudaZipUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13753/llama-b13753-bin-win-cuda-13.5-x64.zip"
$CudaRtZipUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13753/cudart-llama-bin-win-cuda-13.5-x64.zip"

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "=== $Msg ===" -ForegroundColor Cyan
}

function Download-File([string]$Url, [string]$Dest) {
    if ($DryRun) {
        Write-Host "[DryRun] Would download: $Url -> $Dest" -ForegroundColor DarkGray
        return
    }
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        & curl.exe -L --fail --retry 3 --retry-delay 2 -C - -o $Dest $Url
        if ($LASTEXITCODE -ne 0) {
            throw "下载失败 ($LASTEXITCODE): $Url"
        }
    } else {
        Invoke-WebRequest -Uri $Url -OutFile $Dest -UseBasicParsing
    }
}

function Verify-Sha256([string]$Path, [string]$Expected) {
    if ($DryRun -or -not $Expected) { return }
    Write-Host "校验 SHA-256: $(Split-Path -Leaf $Path) ..." -ForegroundColor Gray
    $actual = (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected.ToLowerInvariant()) {
        throw "文件校验失败: $Path`n期望: $Expected`n实际: $actual"
    }
    Write-Host "校验通过。" -ForegroundColor Green
}

Write-Host "PAI-TR v0.9.0-beta 一键部署向导" -ForegroundColor White
Write-Host "项目目录: $Root" -ForegroundColor Gray

# 1. Check Python 3.12
Write-Step "1/5 检查 Python 3.12"
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
$pyVer = if ($pyCmd) { (& python --version 2>&1) -join " " } else { "" }
if ($pyVer -match "Python 3\.12") {
    Write-Host "已检测到: $pyVer" -ForegroundColor Green
} else {
    Write-Host "未检测到 Python 3.12（当前: '$pyVer'）。" -ForegroundColor Yellow
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget -and -not $DryRun) {
        $ans = Read-Host "是否使用 winget 自动安装 Python 3.12? [Y/n]"
        if ($ans -eq "" -or $ans -match "^[Yy]") {
            & winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
            Write-Host "安装完成后，请关闭本窗口并重新双击 Setup-PAI-TR.cmd。" -ForegroundColor Yellow
            exit 0
        }
    }
    Write-Host "请先安装 Python 3.12 并勾选 Add python.exe to PATH: https://www.python.org/downloads/release/python-3120/" -ForegroundColor Yellow
}

if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $LlamaDir, $ModelsDir, $TempDir | Out-Null
}

# 2. Download llama.cpp CPU
Write-Step "2/5 准备推理引擎 (llama.cpp b13753 CPU)"
$llamaExe = Join-Path $LlamaDir "llama-server.exe"
if (Test-Path $llamaExe) {
    Write-Host "已存在，跳过下载: $llamaExe" -ForegroundColor Green
} else {
    $cpuZip = Join-Path $TempDir "llama-cpu.zip"
    Download-File $CpuZipUrl $cpuZip
    Verify-Sha256 $cpuZip $CpuZipSha
    if (-not $DryRun) {
        Write-Host "解压到 $LlamaDir ..." -ForegroundColor Gray
        Expand-Archive -Path $cpuZip -DestinationPath $LlamaDir -Force
        Remove-Item $cpuZip -Force -ErrorAction SilentlyContinue
    }
    Write-Host "CPU 推理引擎就绪。" -ForegroundColor Green
}

# 3. Optional NVIDIA CUDA acceleration
Write-Step "3/5 检查 NVIDIA GPU 加速（可选）"
$hasNvidia = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
$cudaExe = Join-Path $LlamaCudaDir "llama-server.exe"
if ($SkipGpu) {
    Write-Host "已按参数跳过 GPU 加速。" -ForegroundColor Gray
} elseif (Test-Path $cudaExe) {
    Write-Host "已检测到 CUDA 加速包，跳过下载: $cudaExe" -ForegroundColor Green
} elseif ($hasNvidia) {
    Write-Host "检测到 NVIDIA 显卡，启用 CUDA 加速可将首段翻译从 ~1.3s 降至 ~0.25s。" -ForegroundColor Green
    $ans = if ($DryRun) { "n" } else { Read-Host "是否现在下载 CUDA 13.5 加速包? [Y/n]" }
    if ($ans -eq "" -or $ans -match "^[Yy]") {
        New-Item -ItemType Directory -Force -Path $LlamaCudaDir | Out-Null
        $cZip = Join-Path $TempDir "llama-cuda.zip"
        $rtZip = Join-Path $TempDir "cudart-cuda.zip"
        try {
            Download-File $CudaZipUrl $cZip
            Download-File $CudaRtZipUrl $rtZip
            Expand-Archive -Path $cZip -DestinationPath $LlamaCudaDir -Force
            Expand-Archive -Path $rtZip -DestinationPath $LlamaCudaDir -Force
            Remove-Item $cZip, $rtZip -Force -ErrorAction SilentlyContinue
            Write-Host "CUDA 加速包就绪（若启动失败，PAI-R 会自动回退 CPU）。" -ForegroundColor Green
        } catch {
            Write-Host "CUDA 包下载或解压失败，将使用 CPU 模式运行: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    } else {
        Write-Host "已跳过 CUDA 加速，后续可随时重跑本脚本安装。" -ForegroundColor Gray
    }
} else {
    Write-Host "未检测到 NVIDIA 显卡，默认使用 CPU 模式。" -ForegroundColor Gray
}

# 4. Download Hy-MT3 1.8B model
Write-Step "4/5 准备默认翻译模型 (Hy-MT3 1.8B Q4_K_M, ~1.35 GB)"
if (Test-Path $ModelFile) {
    Write-Host "已存在，跳过下载: $ModelFile" -ForegroundColor Green
} else {
    Download-File $ModelUrl $ModelFile
    Verify-Sha256 $ModelFile $ModelSha
    Write-Host "翻译模型就绪。" -ForegroundColor Green
}

# 5. Optional PDF dependencies
Write-Step "5/5 可选：文本 PDF 文档翻译依赖"
if (-not $SkipPdf -and -not $DryRun) {
    $ans = Read-Host "是否顺便安装文本 PDF 解析依赖? [y/N]"
    if ($ans -match "^[Yy]") {
        & python -m pip install --target (Join-Path $Root "PAI-TR\documents\.packages") -r (Join-Path $Root "PAI-TR\documents\requirements.txt")
    } else {
        Write-Host "已跳过 PDF 依赖（DOCX / EPUB 不受影响）。" -ForegroundColor Gray
    }
} else {
    Write-Host "已跳过 PDF 依赖安装。" -ForegroundColor Gray
}

if (-not $DryRun) {
    Remove-Item $TempDir -Recurse -Force -ErrorAction SilentlyContinue
}

# Copy Chrome extension path for zero-friction paste
try {
    if (-not $DryRun) {
        Set-Clipboard -Value $ExtDir
        $clipNote = "（已自动复制到剪贴板，直接 Ctrl+V 粘贴即可！）"
    } else {
        $clipNote = "[DryRun]"
    }
} catch {
    $clipNote = ""
}

Write-Host ""
Write-Host "=====================================================" -ForegroundColor Green
Write-Host "部署完成！接下来只需在 Chrome 添加插件（约 10 秒）：" -ForegroundColor Green
Write-Host "1. 打开 Chrome 地址栏输入: chrome://extensions" -ForegroundColor White
Write-Host "2. 打开右上角「开发者模式」开关" -ForegroundColor White
Write-Host "3. 点左上角「加载已解压的扩展程序」，选择目录：" -ForegroundColor White
Write-Host "   $ExtDir $clipNote" -ForegroundColor Cyan
Write-Host "4. 双击 Start-PAI-TR.cmd 启动服务，刷新网页点 TR！" -ForegroundColor White
Write-Host "=====================================================" -ForegroundColor Green

if (-not $DryRun) {
    $startNow = Read-Host "是否现在启动 PAI-TR 本地服务? [Y/n]"
    if ($startNow -eq "" -or $startNow -match "^[Yy]") {
        Start-Process -FilePath (Join-Path $Root "Start-PAI-TR.cmd") -WorkingDirectory $Root
    }
}

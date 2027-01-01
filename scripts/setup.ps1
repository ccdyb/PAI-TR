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

$ModelHost = if ($env:HF_ENDPOINT) { $env:HF_ENDPOINT.TrimEnd('/') } else { 'https://huggingface.co' }
$ModelUrl = "$ModelHost/tencent/Hy-MT3-1.8B-GGUF/resolve/main/Hy-MT3-1.8B-Q4_K_M.gguf"
$ModelSha = "bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942"
$ModelFile = Join-Path $ModelsDir "Hy-MT3-1.8B-Q4_K_M.gguf"

$CudaZipUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13753/llama-b13753-bin-win-cuda-13.5-x64.zip"
$CudaRtZipUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13753/cudart-llama-bin-win-cuda-13.5-x64.zip"

$CudaZipSha = "564f1c511ed94d4443b422e3132364a8a01cd5cd2c7a437f2a514778b93d1e65"
$CudaRtZipSha = "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba"
$CpuFiles = @('llama-server.exe', 'llama-server-impl.dll', 'llama.dll', 'llama-common.dll',
    'ggml.dll', 'ggml-base.dll', 'ggml-cpu-x64.dll', 'libomp.dll', 'mtmd.dll')
$CudaFiles = $CpuFiles + @('ggml-cuda.dll', 'cublas64_13.dll', 'cublasLt64_13.dll', 'cudart64_13.dll')

function Write-Step([string]$Msg) {
    Write-Host ""
    Write-Host "=== $Msg ===" -ForegroundColor Cyan
}

function Test-Digest([string]$Path, [string]$Expected) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    Write-Host "校验 SHA-256: $(Split-Path -Leaf $Path) ..." -ForegroundColor Gray
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Expected
}

function Get-VerifiedFile([string]$Url, [string]$Dest, [string]$Expected) {
    if ($DryRun) {
        Write-Host "[DryRun] 检查并按需下载、校验: $Url -> $Dest"
        return
    }
    if (Test-Digest $Dest $Expected) { return }
    $part = Join-Path $TempDir ((Split-Path -Leaf $Dest) + '.part')
    # Older installers wrote partial downloads directly to the final path.
    if (Test-Path -LiteralPath $Dest -PathType Leaf) {
        Write-Warning "已有文件校验失败，正在修复: $Dest"
        if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $Dest -Force }
        else { Move-Item -LiteralPath $Dest -Destination $part }
    }
    if (Test-Digest $part $Expected) {
        Move-Item -LiteralPath $part -Destination $Dest -Force
        return
    }
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    # curl does not automatically use the Windows proxy configured for the browser.
    $proxyArgs = @()
    if ($curl -and !$env:HTTPS_PROXY -and !$env:ALL_PROXY -and $Url.StartsWith('https://')) {
        $proxy = [Net.WebRequest]::GetSystemWebProxy().GetProxy([uri]$Url)
        if ($proxy -and $proxy -ne [uri]$Url) { $proxyArgs = @('--proxy', $proxy.AbsoluteUri) }
    }
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        $restart = $false
        if ($curl) {
            $resume = Test-Path -LiteralPath $part -PathType Leaf
            $range = @()
            if ($resume) { $range = @('-C', '-') }
            & curl.exe -L --fail --retry 3 --retry-delay 2 --connect-timeout 20 --speed-limit 1024 --speed-time 90 @proxyArgs @range -o $part $Url
            $code = $LASTEXITCODE
            $restart = $resume -and $code -in @(22, 33, 36)
            if ($code -ne 0 -and !$restart) {
                throw "下载中断 ($code)，请检查网络后重新运行安装程序以续传: $Url"
            }
        } else {
            Invoke-WebRequest -Uri $Url -OutFile $part -UseBasicParsing -TimeoutSec 1800
        }
        if (!$restart -and (Test-Digest $part $Expected)) {
            Move-Item -LiteralPath $part -Destination $Dest -Force
            return
        }
        if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }
        if ($attempt -eq 1) { Write-Warning '无法续传或 SHA-256 不匹配，已清理残留，将重新下载一次。' }
    }
    throw "SHA-256 校验失败，已清理损坏文件。请检查网络或下载源后重试: $Url"
}

function Test-Engine([string]$Dir, [string[]]$Files) {
    if (Test-Path -LiteralPath (Join-Path $Dir '.installing')) { return $false }
    foreach ($name in $Files) {
        $file = Get-Item -LiteralPath (Join-Path $Dir $name) -ErrorAction SilentlyContinue
        if (!$file -or !$file.Length) { return $false }
    }
    return $true
}

function Install-Engine([string]$Dir, [string[]]$Files, [string[]]$Archives) {
    if ($DryRun) { return }
    $stage = Join-Path $TempDir ([guid]::NewGuid().ToString())
    try {
        foreach ($zip in $Archives) {
            Expand-Archive -LiteralPath $zip -DestinationPath $stage -Force
        }
        if (!(Test-Engine $stage $Files)) { throw "解压后缺少运行文件: $Dir" }
        if (!(Test-Path -LiteralPath $Dir)) {
            [IO.Directory]::Move($stage, $Dir)
        } else {
            # Repair an interrupted install while preserving user-added files.
            $marker = Join-Path $Dir '.installing'
            [IO.File]::WriteAllText($marker, 'b13753')
            Get-ChildItem -LiteralPath $stage | Copy-Item -Destination $Dir -Recurse -Force
            Remove-Item -LiteralPath $marker
        }
        Remove-Item -LiteralPath $Archives -Force
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    }
}

function Invoke-PythonProbe([string]$FilePath, [string[]]$Arguments) {
    # Windows PowerShell 5.1 can turn a native command's stderr into a terminating error under EAP=Stop.
    $ErrorActionPreference = 'Continue'
    try {
        $raw = & $FilePath @Arguments 2>$null
        $exitCode = $LASTEXITCODE
        $lines = @($raw | Where-Object { $null -ne $_ } | ForEach-Object { $_.ToString().Trim() } | Where-Object { $_ -ne '' })
        return [pscustomobject]@{
            ExitCode = $exitCode
            Output   = ($lines -join "`n")
            LastLine = if ($lines.Count -gt 0) { $lines[$lines.Count - 1] } else { '' }
        }
    } catch {
        return [pscustomobject]@{
            ExitCode = -1
            Output   = ''
            LastLine = ''
        }
    }
}

function Find-Python312 {
    $otherVersions = New-Object System.Collections.Generic.List[string]
    $seenOther = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $sawStoreAlias = $false

    $addOther = {
        param([string]$Label)
        if ($Label -and $seenOther.Add($Label)) { $otherVersions.Add($Label) }
    }

    # 1. Prefer py launcher with explicit -3.12 (avoids being shadowed by Python 3.14 or another default python)
    $pyLaunchers = New-Object System.Collections.Generic.List[string]
    $seenLaunchers = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($cmd in @(Get-Command py -CommandType Application -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source -and $seenLaunchers.Add($cmd.Source)) { $pyLaunchers.Add($cmd.Source) }
    }
    foreach ($fallbackLauncher in @(
        $(if ($env:LocalAppData) { Join-Path $env:LocalAppData 'Programs\Python\Launcher\py.exe' }),
        $(if ($env:SystemRoot) { Join-Path $env:SystemRoot 'py.exe' })
    )) {
        if ($fallbackLauncher -and (Test-Path -LiteralPath $fallbackLauncher -PathType Leaf) -and $seenLaunchers.Add($fallbackLauncher)) {
            $pyLaunchers.Add($fallbackLauncher)
        }
    }

    foreach ($launcher in $pyLaunchers) {
        $verProbe = Invoke-PythonProbe $launcher @('-3.12', '--version')
        if ($verProbe.ExitCode -eq 0 -and $verProbe.Output -match '^Python 3\.12(\.|\s|$)') {
            $exeProbe = Invoke-PythonProbe $launcher @('-3.12', '-S', '-c', 'import sys; print(sys.executable)')
            if ($exeProbe.ExitCode -eq 0 -and $exeProbe.LastLine -and (Test-Path -LiteralPath $exeProbe.LastLine -PathType Leaf)) {
                return [pscustomobject]@{
                    Found         = $true
                    Path          = $exeProbe.LastLine
                    Version       = $verProbe.Output
                    Source        = 'py -3.12'
                    OtherVersions = @()
                    SawStoreAlias = $sawStoreAlias
                }
            }
        }
    }

    # 2. Next check python on PATH (verify 3.12 and skip WindowsApps Store placeholder alias)
    foreach ($cmd in @(Get-Command python -CommandType Application -All -ErrorAction SilentlyContinue)) {
        $cand = $cmd.Source
        if (!$cand) { continue }
        if ($cand -match '(?i)\\Microsoft\\WindowsApps\\python(\.exe)?$') {
            $sawStoreAlias = $true
            continue
        }
        $verProbe = Invoke-PythonProbe $cand @('--version')
        if ($verProbe.ExitCode -eq 0 -and $verProbe.Output -match '^Python 3\.12(\.|\s|$)') {
            $exeProbe = Invoke-PythonProbe $cand @('-S', '-c', 'import sys; print(sys.executable)')
            $resolved = if ($exeProbe.ExitCode -eq 0 -and $exeProbe.LastLine -and (Test-Path -LiteralPath $exeProbe.LastLine -PathType Leaf)) {
                $exeProbe.LastLine
            } else {
                $cand
            }
            return [pscustomobject]@{
                Found         = $true
                Path          = $resolved
                Version       = $verProbe.Output
                Source        = 'PATH'
                OtherVersions = @()
                SawStoreAlias = $sawStoreAlias
            }
        } elseif ($verProbe.ExitCode -eq 0 -and $verProbe.Output -match '^Python \d+\.\d+') {
            & $addOther "$($verProbe.Output) ($cand)"
        }
    }

    # 3. Fallback to common Python 3.12 installation paths (works even if PATH is not refreshed yet)
    $seenCommon = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $commonPaths = @(
        $(if ($env:LocalAppData) { Join-Path $env:LocalAppData 'Programs\Python\Python312\python.exe' }),
        $(if ($env:ProgramFiles) { Join-Path $env:ProgramFiles 'Python312\python.exe' }),
        'C:\Program Files\Python312\python.exe',
        'C:\Python312\python.exe'
    )
    foreach ($cand in $commonPaths) {
        if (!$cand -or !$seenCommon.Add($cand)) { continue }
        if (!(Test-Path -LiteralPath $cand -PathType Leaf)) { continue }
        $verProbe = Invoke-PythonProbe $cand @('--version')
        if ($verProbe.ExitCode -eq 0 -and $verProbe.Output -match '^Python 3\.12(\.|\s|$)') {
            return [pscustomobject]@{
                Found         = $true
                Path          = $cand
                Version       = $verProbe.Output
                Source        = 'common-path'
                OtherVersions = @()
                SawStoreAlias = $sawStoreAlias
            }
        } elseif ($verProbe.ExitCode -eq 0 -and $verProbe.Output -match '^Python \d+\.\d+') {
            & $addOther "$($verProbe.Output) ($cand)"
        }
    }

    # If no other version was seen on PATH, check default py launcher version for clearer diagnostics.
    if ($otherVersions.Count -eq 0 -and $pyLaunchers.Count -gt 0) {
        $defaultPy = Invoke-PythonProbe $pyLaunchers[0] @('--version')
        if ($defaultPy.ExitCode -eq 0 -and $defaultPy.Output -match '^Python \d+\.\d+') {
            & $addOther $defaultPy.Output
        }
    }

    return [pscustomobject]@{
        Found         = $false
        Path          = ''
        Version       = ''
        Source        = ''
        OtherVersions = @($otherVersions)
        SawStoreAlias = $sawStoreAlias
    }
}

function Read-YesNo([string]$Prompt, [bool]$DefaultYes = $true) {
    $hint = if ($DefaultYes) { "[Y/n]（仅输入 y 或 n，直接回车默认 y）" } else { "[y/N]（仅输入 y 或 n，直接回车默认 n）" }
    while ($true) {
        $raw = Read-Host "$Prompt $hint"
        if ($null -eq $raw) { return $DefaultYes }
        $ans = $raw.Trim()
        if ($ans -eq "") { return $DefaultYes }
        if ($ans -match '^(?i)y(es)?$') { return $true }
        if ($ans -match '^(?i)n(o)?$') { return $false }
        Write-Host "输入无效：请仅输入 y 或 n 后回车。" -ForegroundColor Yellow
    }
}

Write-Host "PAI-TR v0.9.2-beta 一键部署向导" -ForegroundColor White
Write-Host "项目目录: $Root" -ForegroundColor Gray

Write-Step "1/5 检查 Python 3.12"
$pyInfo = Find-Python312
$PythonExe = $null
if ($pyInfo.Found) {
    $PythonExe = $pyInfo.Path
    Write-Host "已检测到: $($pyInfo.Version) ($PythonExe)" -ForegroundColor Green
} else {
    if ($pyInfo.OtherVersions.Count -gt 0) {
        $otherDesc = $pyInfo.OtherVersions -join '; '
        Write-Host "未检测到 Python 3.12（已找到其他版本: $otherDesc，但需要 Python 3.12）。" -ForegroundColor Yellow
    } elseif ($pyInfo.SawStoreAlias) {
        Write-Host "未检测到 Python 3.12（仅发现 Windows 应用商店 python 占位别名，尚未安装可用的 Python）。" -ForegroundColor Yellow
    } else {
        Write-Host "未检测到 Python 3.12（未找到可用的 python 可执行文件）。" -ForegroundColor Yellow
    }

    if (!$DryRun -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        if (Read-YesNo "是否使用 winget 自动安装 Python 3.12?" $true) {
            Write-Host "正在通过 winget 源安装 Python 3.12 ..." -ForegroundColor Gray
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                & winget install --id Python.Python.3.12 -e -s winget --accept-package-agreements --accept-source-agreements
                $wingetExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEap
            }
            if ($wingetExit -eq 0) {
                Write-Host "Python 3.12 安装完成。请关闭当前脚本窗口，并重新双击 Setup-PAI-TR.cmd 继续安装。" -ForegroundColor Yellow
                exit 0
            }
            Write-Host ""
            Write-Host "winget 自动安装 Python 3.12 失败（退出码: $wingetExit）。" -ForegroundColor Red
            Write-Host "请尝试以下任一方式解决：" -ForegroundColor Yellow
            Write-Host "  1. 关闭系统代理后，重新双击 Setup-PAI-TR.cmd 重试；" -ForegroundColor Yellow
            Write-Host "  2. 或前往官网手动下载安装 Python 3.12（安装时务必勾选 Add python.exe to PATH）：" -ForegroundColor Yellow
            Write-Host "     https://www.python.org/downloads/windows/" -ForegroundColor Cyan
            Write-Host "安装完成后，请关闭当前窗口并重新双击 Setup-PAI-TR.cmd 继续安装。" -ForegroundColor Yellow
            exit 1
        }
    }
    Write-Host "请前往官网手动下载安装 Python 3.12（安装时务必勾选 Add python.exe to PATH）：" -ForegroundColor Yellow
    Write-Host "  https://www.python.org/downloads/windows/" -ForegroundColor Cyan
    Write-Host "安装完成后，请关闭当前窗口并重新双击 Setup-PAI-TR.cmd 继续安装。" -ForegroundColor Yellow
    if (!$DryRun) { exit 1 }
}

if (!$DryRun) {
    New-Item -ItemType Directory -Force -Path $ModelsDir, $TempDir | Out-Null
    $lock = [IO.File]::Open((Join-Path $TempDir 'setup.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
}
try {
    Write-Step "2/5 准备推理引擎 (llama.cpp b13753 CPU)"
    if (Test-Engine $LlamaDir $CpuFiles) {
        Write-Host "已检测到 CPU 引擎: $LlamaDir" -ForegroundColor Green
    } else {
        $cpuZip = Join-Path $TempDir "llama-cpu.zip"
        Get-VerifiedFile $CpuZipUrl $cpuZip $CpuZipSha
        Install-Engine $LlamaDir $CpuFiles @($cpuZip)
    }

    Write-Step "3/5 检查 NVIDIA GPU 加速（可选）"
    if ($SkipGpu) {
        Write-Host "已按参数跳过 GPU 加速。" -ForegroundColor Gray
    } elseif (Test-Engine $LlamaCudaDir $CudaFiles) {
        Write-Host "已检测到 CUDA 加速包: $LlamaCudaDir" -ForegroundColor Green
    } elseif (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $installCuda = if ($DryRun) { $true } else { Read-YesNo "是否现在下载 CUDA 13.5 加速包（约 657 MB）?" $true }
        if ($installCuda) {
            $cZip = Join-Path $TempDir "llama-cuda.zip"
            $rtZip = Join-Path $TempDir "cudart-cuda.zip"
            try {
                Get-VerifiedFile $CudaZipUrl $cZip $CudaZipSha
                Get-VerifiedFile $CudaRtZipUrl $rtZip $CudaRtZipSha
                Install-Engine $LlamaCudaDir $CudaFiles @($cZip, $rtZip)
            } catch {
                Write-Warning "CUDA 安装失败，将使用 CPU 模式运行: $($_.Exception.Message)"
            }
        }
    } else {
        Write-Host "未检测到 NVIDIA 显卡，默认使用 CPU 模式。" -ForegroundColor Gray
    }

    Write-Step "4/5 准备默认翻译模型 (Hy-MT3 1.8B Q4_K_M, ~1.35 GB)"
    Get-VerifiedFile $ModelUrl $ModelFile $ModelSha
} finally {
    if (!$DryRun) { $lock.Dispose() }
}

Write-Step "5/5 可选：文本 PDF 文档翻译依赖"
if ($DryRun) {
    Write-Host '[DryRun] 预览结束。'
    return
}
if (!$SkipPdf) {
    if (Read-YesNo "是否顺便安装文本 PDF 解析依赖?" $false) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $PythonExe -m pip install --target (Join-Path $Root "PAI-TR\documents\.packages") -r (Join-Path $Root "PAI-TR\documents\requirements.txt")
            $pipExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($pipExit -ne 0) { Write-Warning "PDF 依赖安装失败，可稍后重新安装。网页翻译仍可用。" }
    }
}

try {
    Set-Clipboard -Value $ExtDir
    $clipNote = "（已复制到剪贴板，可粘贴到文件夹选择窗口的地址栏。）"
} catch {
    $clipNote = ""
}

Write-Host "部署完成！接下来请在 Chrome 添加插件：" -ForegroundColor Green
Write-Host "1. 打开 Chrome 地址栏输入: chrome://extensions"
Write-Host "2. 打开右上角「开发者模式」开关"
Write-Host "3. 点「加载已解压的扩展程序」，选择目录："
Write-Host "   $ExtDir $clipNote" -ForegroundColor Cyan
Write-Host "4. 服务就绪后保持窗口打开，刷新网页点 TR。以后双击 Start-PAI-TR.cmd 启动。"

if (Read-YesNo "是否现在启动 PAI-TR 本地服务?" $true) {
    Start-Process -FilePath (Join-Path $Root "Start-PAI-TR.cmd") -WorkingDirectory $Root
}

# PAI-TR · 0.9.0-beta

Built after watching open-source translation tools and browser extensions turn into closed-source, subscription-gated products. PAI-TR is a **local-first, zero-subscription** bilingual translator for Windows and Chrome—designed for lower latency, stronger terminology accuracy, and multi-scenario reading across **academic papers, entertainment/live streams (YouTube, Twitch, CS2), and daily news or forums**.

起因是我受够了不少原本开源的翻译工具和插件逐步转向闭源盈利订阅制，所以决定自己做一个**完全本地、免订阅**的翻译插件：在保持隐私与离线可用的同时，做到更低延迟、更准的术语保护，并覆盖**学术论文、娱乐与直播（YouTube / Twitch / CS2）、日常新闻与论坛**等多场景。

![PAI-TR floating button guide](docs/screenshots/06-tr-button-guide.png)

## Screenshots · 实测效果

### 1. 学术论文正文与图表翻译（arXiv · Hippocam 引言与 Figure 1）
长段落双语对照、保留文献引用与图表原貌，并同步翻译图注；底部实时显示进度（`163/494`），右侧可见 **TR** 浮钮。

![arXiv Hippocam introduction and Figure 1 bilingual translation](docs/screenshots/01-paper-intro-fig.png)

### 2. arXiv 论文摘要页与侧栏全元素翻译（MUSE-Autoskill）
标题、摘要、Subjects、Cite as、右侧 `Access Paper` 侧栏全部同步对照，可直接快速筛选论文。

![arXiv MUSE-Autoskill abstract page bilingual translation](docs/screenshots/09-arxiv-muse-abstract.jpg)

### 3. arXiv 学科分类目录（Physics 物理学）
多层级分类列表与链接说明逐项对照，保留原有 `new / recent / search` 跳转。

![arXiv Physics category index bilingual translation](docs/screenshots/10-arxiv-physics-index.jpg)

### 4. YouTube 视频双语字幕
支持自定义背景透明度（100% 仅保留文字阴影）、自由拖动并记住位置、切换双语/仅译文，本地 GPU 推理首段中位耗时 0.25s。

![YouTube video bilingual captions with transparent background](docs/screenshots/02-youtube-captions.jpg)

### 5. CS2 直播实时翻译
自动识别 CS2 语境，保留 `kyousuke` 等强队选手 ID 与战术术语，并自动避让下方选手栏（预留约 22% 高度）。

![CS2 live match translation avoiding player HUD](docs/screenshots/03-cs2-live.jpg)

### 6. Twitch 直播 · xQc（无字幕本地 ASR）
即使是没有内嵌字幕的高语速/重口音直播流，也能通过本地 ASR 识别并实时翻译成中文。

![Twitch xQc live stream ASR and bilingual translation](docs/screenshots/04-twitch-xqc.jpg)

### 7. 4chan 多栏论坛浏览
密集短语与多栏板块逐项对照翻译。

![4chan boards multi-column bilingual translation](docs/screenshots/05-4chan-boards.png)

### 8. 多人彩色字幕保留（YouTube · Dream 示例）
像 Dream 这类多人说话的彩色字幕，会按原字幕窗口和行位置**保留每个人的颜色**并生成对应的彩色中文译文，同时可以看到视频下方原生的蓝色 **TR 视频翻译** 开关（注：此类头部频道通常已有官方人工翻译，这里主要用于演示多色多行字幕的双语适配效果）。

![Dream Minecraft Manhunt colored bilingual captions with TR toggle](docs/screenshots/08-dream-color-captions.jpg)

[中文使用说明](PAI-TR-使用说明.md) · [Chrome 扩展](PAI-TR/extension/README.md) · [文档与样例](PAI-TR/README.md) · [PAI-R](PAI-R/README.md)

## Windows quick start · 首次安装（两步即用）

Use Windows x64 and Chrome. Download and extract the release ZIP, then follow just **2 steps** (downloads happen once; translation runs offline forever after):

1. **双击 [Setup-PAI-TR.cmd](Setup-PAI-TR.cmd) 一键部署**
   自动检测 Python 3.12（缺失时可一键通过 `winget` 安装），下载并校验 **SHA-256** 的 `llama.cpp b13753` 与默认翻译模型 `Hy-MT3 1.8B Q4_K_M`（约 1.35 GB）；检测到 NVIDIA 显卡时可顺手启用 CUDA 加速；可选安装文本 PDF 依赖。完成后会自动把扩展路径复制到剪贴板，并可直接启动本地服务。
2. **在 Chrome 添加插件（约 10 秒）**
   打开 `chrome://extensions` → 打开右上角「开发者模式」→ 点「加载已解压的扩展程序」→ 直接 `Ctrl+V` 粘贴路径并确认。刷新任意英文或日文网页，点击右下角蓝色 **TR** 即可使用。用完双击 [Stop-PAI-TR.cmd](Stop-PAI-TR.cmd)。

> 访问 [本机状态](http://127.0.0.1:18761/health) 可随时查看当前模型与运行设备（GPU / CPU）。

<details>
<summary>手动安装 / 高级选项（不跑一键脚本时展开）</summary>

1. 解压本项目。在 PowerShell 中运行 `python --version`，确认能调用 Python 3.12。
2. 下载 [llama.cpp b13753 Windows x64 CPU](https://github.com/ggml-org/llama.cpp/releases/download/b13753/llama-b13753-bin-win-cpu-x64.zip)，将压缩包内的程序和 DLL 一起解压至 `PAI-R/llama/`。
3. 从 [Tencent Hy-MT3 1.8B](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF) 下载 [Q4_K_M 权重](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/main/Hy-MT3-1.8B-Q4_K_M.gguf)（约 1.35 GB），放入 `PAI-R/models/`。两个目录都可手动新建。确认文件路径如下：

~~~text
Start-PAI-TR.cmd
PAI-R/llama/llama-server.exe
PAI-R/models/Hy-MT3-1.8B-Q4_K_M.gguf
PAI-TR/extension/manifest.json
~~~

4. 双击 [Start-PAI-TR.cmd](Start-PAI-TR.cmd)，窗口显示“就绪”后保持打开。
5. 在 Chrome 打开 `chrome://extensions`，启用开发者模式，点击“加载已解压的扩展程序”，选择 `PAI-TR/extension`。

</details>

## Documents, video and acceleration · 可选功能

| 用途 | 准备与操作 |
| --- | --- |
| DOCX、EPUB | 启动服务后把文件拖到 [Translate-Document.cmd](Translate-Document.cmd) 上。双击选文件需要 Tk。 |
| 文本 PDF | 在项目根目录执行 `python -m pip install --target PAI-TR/documents/.packages -r PAI-TR/documents/requirements.txt`。扫描图像和画面内的硬字幕需要另行 OCR。 |
| 已有字幕 | 在 YouTube、B 站或 Twitch 开启视频翻译，优先使用播放器可读的外语字幕。 |
| 英日语音识别（实验性） | 执行 `python -m pip install transcribe-cpp==0.6.0`，按 [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp) 的说明获取对应 GGUF，放入 `PAI-R/models/asr/`。英语用 `parakeet-unified-en-0.6b-Q8_0.gguf`，日语用 `cohere-transcribe-2.0-nano-Q8_0.gguf`。默认 Vulkan，CPU 可设置 `PAI_R_ASR_BACKEND=cpu`。 |
| NVIDIA GPU | 按 [PAI-R 运行说明](PAI-R/README.md) 将 b13753 CUDA 程序和运行库一起解压到 `PAI-R/llama-cuda/`。启动失败时自动回退 CPU。 |
| 切换翻译模型 | 将 [HY-MT1.5 1.8B](https://huggingface.co/tencent/HY-MT1.5-1.8B-GGUF) 的 `HY-MT1.5-1.8B-Q4_K_M.gguf` 放到 `PAI-R/models/`，再在扩展中切换。 |

## Privacy and limits · 隐私与限制

The extension runs on HTTP(S) pages to display the TR button. Translations inserted into a page are visible to that page's scripts. Video translation can capture the current tab's audio when captions are unavailable. Audio is processed in memory. The translator uses loopback ports 18761 and 18762.

术语表、浮钮和字幕偏好保存在本机。通用术语表同步到 `PAI-R/data/glossary.txt`，导出的 HTML 包含原文和译文。扩展的语音识别只处理当前播放内容，标签页采集可能包括其中的其他声音。翻译目标固定为简体中文。多栏论文、公式、数字和否定句建议对照原文阅读。

## Benchmarks & accuracy · 低延迟与准确度实测

![PAI-TR local benchmark KPIs: 0.25s first paragraph median GPU, 185ms 72-case median, 94.4% auto pass rate](docs/screenshots/07-benchmark-strip.png)

Tested locally on Windows (RTX 5060 Laptop GPU, CUDA `llama.cpp` b13753, `-ngl 99`, 33/33 layers offloaded, temperature 0) across **72 quality test cases**, plus **18 independent holdout cases** (`h01`–`h18`) and **216 supervision review ratings** (over 100+ evaluated text items covering numbers, preserved identifiers, and negations).

### 1. Model speed & automated quality checks (72 cases)

| 模型（Q4_K_M） | 72 题中位 | P95 | 自动通过率 | 自动未通过 | GPU 显存 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Hy-MT3 1.8B（默认）** | **185 ms** | **239 ms** | **94.4%** | **4 / 72** | ~7.2 GiB（含环境） |
| HY-MT1.5 1.8B | 157 ms | 197 ms | 66.7% | 24 / 72 | ~7.1 GiB（含环境） |
| Hy-MT2 1.8B | 128 ms | 178 ms | 79.2% | 15 / 72 | ~3.1 GiB |
| Hy-MT3 7B（高质量候选） | 428 ms | 589 ms | 91.7% | 6 / 72 | ~7.1 GiB |

> 自动检查核对数字、保留标识符与指定否定词。`Hy-MT3 7B` 的 6 项未通过多为同义中文表达，但显存余量较小，因此默认仍为 `Hy-MT3 1.8B`。

### 2. End-to-end reading & selection latency (Hy-MT3 1.8B, 5-round warm median)

| 场景 | RTX 5060 Laptop GPU | CPU | 提升 |
| --- | ---: | ---: | ---: |
| 视野首段 | **0.25 s** | 1.27 s | ~5.1× |
| 视野四段 | **0.75 s** | 3.72 s | ~5.0× |
| 全页 12 段 | **2.29 s** | 11.48 s | ~5.0× |
| `/v1/translate`（72 题中位） | **159 ms** | 852 ms | ~5.4× |
| 划词样本（英 / 日悬停） | **188 ms / 625 ms** | 406 ms / 797 ms | 1.3–2.2× |

## Verification · 离线回归

From the repository root, run the offline checks with Python 3.12.

~~~powershell
python -B -X utf8 -m unittest discover -s PAI-R
python -B -X utf8 -m unittest discover -s PAI-TR
python -B -X utf8 -m unittest discover -s PAI-TR/documents
python -B -X utf8 PAI-TR/test_extension_asr.py
~~~

另有隔离网页 28 项、控件 16 项、划词回显 40 项与真实模型联调 18 项回归全部通过。数据来自原开发环境测试，实际速度随硬件与文本长度变化。

<details>
<summary>SHA-256 · 可用 PowerShell 的 Get-FileHash 核对首次下载</summary>

~~~text
497db552506fef476baed254a461ad7c5d2979d437202d23b1ab2cb7b0887d59  llama-b13753-bin-win-cpu-x64.zip
bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942  Hy-MT3-1.8B-Q4_K_M.gguf
~~~
</details>

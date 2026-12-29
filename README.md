# PAI-TR · 0.9.0-beta

Read English and Japanese alongside Simplified Chinese in Chrome. PAI-TR translates pages, selected text, documents and video captions on your Windows PC. A small local model runs through the included PAI-R adapter.

在 Chrome 里读英文技术文档、日文新闻或论文时，点击蓝色 **TR**，译文会出现在原文旁。也可以单独翻译选中的句子、纠正专业术语，或将本地文档导出为双语 HTML。

![PAI-TR translating three AI continual learning arXiv papers with semantic terminology protection, local model info, YouTube/Twitch/CS2 adaptation, and annotated TR button guide](reading.png)

[中文使用说明](PAI-TR-使用说明.md) · [Chrome 扩展](PAI-TR/extension/README.md) · [文档与样例](PAI-TR/README.md) · [PAI-R](PAI-R/README.md)

## Windows quick start · 首次安装

Use Windows x64, Python 3.12 on PATH and Chrome. Download and extract the source ZIP. The CPU build and one model are required even if you plan to enable CUDA. Download them once, then translation runs offline.

1. 解压本项目。在 PowerShell 中运行 `python --version`，确认能调用 Python 3.12。
2. 下载 [llama.cpp b13753 Windows x64 CPU](https://github.com/ggml-org/llama.cpp/releases/download/b13753/llama-b13753-bin-win-cpu-x64.zip)，将压缩包内的程序和 DLL 一起解压至 `PAI-R/llama/`。
3. 从 [Tencent Hy-MT3 1.8B](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF) 下载 [Q4_K_M 权重](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/main/Hy-MT3-1.8B-Q4_K_M.gguf)（约 1.35 GB），放入 `PAI-R/models/`。两个目录都可手动新建。确认文件路径如下。

~~~text
Start-PAI-TR.cmd
PAI-R/llama/llama-server.exe
PAI-R/models/Hy-MT3-1.8B-Q4_K_M.gguf
PAI-TR/extension/manifest.json
~~~

4. 双击 [Start-PAI-TR.cmd](Start-PAI-TR.cmd)，窗口显示“就绪”后保持打开。访问 [本机状态](http://127.0.0.1:18761/health) 可查看当前模型和设备。
5. 在 Chrome 打开 `chrome://extensions`，启用开发者模式，点击“加载已解压的扩展程序”，选择 `PAI-TR/extension`。在普通网页上刷新后点 **TR**。用完双击 [Stop-PAI-TR.cmd](Stop-PAI-TR.cmd)。

**Try it.** Run `Start-PAI-TR.cmd`, wait for the local service, then load `PAI-TR/extension` as an unpacked extension in Chrome developer mode. Refresh an English or Japanese page and click **TR**. Use `Stop-PAI-TR.cmd` to release the model.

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

## Verification · 验证

From the repository root, run the offline checks with Python 3.12.

~~~powershell
python -B -X utf8 -m unittest discover -s PAI-R
python -B -X utf8 -m unittest discover -s PAI-TR
python -B -X utf8 -m unittest discover -s PAI-TR/documents
python -B -X utf8 PAI-TR/test_extension_asr.py
~~~

在已预热的同一台 Windows 笔记本上，Hy-MT3 1.8B 翻译测试页首个可见段落的中位耗时为 CPU 1.27 秒、RTX 5060 Laptop GPU 0.25 秒。全页 12 段分别为 11.48 秒和 2.29 秒。数据来自原开发环境各 5 轮测试，实际速度随硬件与文本长度变化。

<details>
<summary>SHA-256 · 可用 PowerShell 的 Get-FileHash 核对首次下载</summary>

~~~text
497db552506fef476baed254a461ad7c5d2979d437202d23b1ab2cb7b0887d59  llama-b13753-bin-win-cpu-x64.zip
bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942  Hy-MT3-1.8B-Q4_K_M.gguf
~~~
</details>

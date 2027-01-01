# PAI-R 本机翻译适配服务

只依赖 Python 3.12 标准库的本机翻译 HTTP 适配服务：监听 `127.0.0.1`，把请求转发给本机 llama.cpp 的 OpenAI 兼容接口，并只返回翻译结果。支持固定白名单的双模型切换、启动就绪校验和失败回滚。默认模型为 Hy-MT3 1.8B，并保存与扩展、文档共用的本机术语表。

先按 [安装说明](../README.md) 准备模型和运行文件。以下命令在 PAI-R 目录中执行。

## 一键启动（正式模式）

```powershell
python run.py
# 或指定模型与端口，便于独立测试：
python run.py --model Hy-MT3-1.8B-Q4_K_M --port 18761 --llama-port 18762
# 强制 CPU（对照/回退）：
python run.py --force-cpu
# 或：$env:PAI_R_DEVICE = "cpu"; python run.py
```

`run.py` 只使用 Python 标准库，所有路径都基于脚本所在目录的绝对路径，不使用 shell，不访问外部网络，不安装/注册任何系统服务或自启动项，不打开新窗口，也不写浏览器内容。

- 固定白名单只有两个模型 stem（不允许自定义路径）：
  - `Hy-MT3-1.8B-Q4_K_M`（默认）
  - `HY-MT1.5-1.8B-Q4_K_M`（回退）
- 模型文件固定为 `models\<stem>.gguf`。
- `run.py` 在本进程内启动 `AdapterServer`，并挂载 `ModelManager` 管理**唯一一个** llama-server 子进程。
- llama-server 参数保持离线、无界面、仅回环：
  `--offline --no-ui --host 127.0.0.1 --port <llama-port> -a hy-mt -t 6 -np 1 -c 4096 -ngl <层数> -lv 4 --log-file <日志>`
  GPU 后端 `-ngl 99`（全部层卸载到 GPU；对 Hy-MT 1.8B 实际为 33/33 层），CPU 后端保持 `-ngl 0`。
  日志级别固定为 4，因为默认级别 3 不会写出 `offloaded N/N layers to GPU`，无法确认是否真正用上 GPU。

## GPU 加速（默认）与 CPU 回退

- **默认优先 GPU（CUDA → Vulkan → CPU）**：优先尝试 `llama-cuda\llama-server.exe`（官方 b13753 Windows x64 **CUDA 13.5** 构建，需驱动支持 CUDA 13.x），其次尝试 `llama-vulkan\llama-server.exe`（官方 b13753 Windows x64 **Vulkan** 构建，约 30 MB，通吃 NVIDIA / AMD / Intel 显卡及较旧驱动）。
  CUDA 13.5 运行库（`cudart64_13.dll`、`cublas64_13.dll`、`cublasLt64_13.dll`）与
  `llama-server.exe`、`ggml-cuda.dll` 等同处 `llama-cuda\` 目录，无需安装系统级 CUDA。
  - 来源：`llama-b13753-bin-win-cuda-13.5-x64.zip`、`cudart-llama-bin-win-cuda-13.5-x64.zip` 与 `llama-b13753-bin-win-vulkan-x64.zip`，均按 GitHub Release 资产 SHA256 校验。
  - 验证：`llama-cuda\llama-server.exe --list-devices` 应列出 CUDA 设备，`llama-vulkan\llama-server.exe --list-devices` 应列出硬件 Vulkan 设备。
- **自动回退 CPU**：以下任一情况都会自动改用原有 `llama\llama-server.exe`（CPU，`-ngl 0`），服务仍可翻译：
  - `llama-cuda\` 目录缺失或 CUDA 版可执行文件无法启动（如缺少 CUDA 13.5 运行库）；
  - `llama-server.exe --list-devices` 失败或没有列出 CUDA 设备；
  - GPU 进程提前退出、在 `health_timeout` 内未就绪；
  - 启动日志中没有 `offloaded N/N layers to GPU`（即并没有真正用上 GPU）。
  回退原因记录在启动日志与 `ModelManager.last_gpu_error` 中。
- **强制 CPU**（对照或回退用）：
  - 启动参数：`python run.py --force-cpu`
  - 或环境变量：`$env:PAI_R_DEVICE = "cpu"`（`1`/`true`/`cpu` 等同义；`--gpu` 或 `PAI_R_DEVICE=gpu`/`0` 可忽略环境覆盖）
  - 强制 CPU 时不尝试 GPU，直接使用 `llama\llama-server.exe` 与 `-ngl 0`。
- **后端可见**：`GET /health` 新增字段 `device`（`"gpu"` 或 `"cpu"`，实际生效的后端）与
  `llama_exe`（实际运行的 llama-server 可执行文件路径）；原有 `status`/`backend`/`model`/`models`/`revision` 不变。
  启动日志会打印 `llama后端: GPU(CUDA)` 或 `CPU`、可执行文件路径、是否强制 CPU、回退原因以及本次 llama 启动日志路径
  （llama-server 的日志写入 `%TEMP%\pai-r-llama-*.log`，避免占用 stderr 管道；正常退出时删除）。
- 启动时实际等待 `GET http://127.0.0.1:<llama-port>/health` 返回 `200` 后才报告就绪；不会在加载完成前对外服务。
- 切换模型时先校验新模型文件存在，再停止旧 llama 进程、启动新进程并等待就绪；任何时刻最多驻留一个模型进程。
- 若新模型文件缺失，保留原进程。新模型启动失败时停止失败进程并尝试重载旧模型。恢复成功后保留旧 `revision`，同时向调用方报告切换失败。若两者均无法启动，服务报告回退失败并退出。
- `POST /v1/model` 的切换与 `/v1/translate` 的翻译由同一把锁串行互斥保护，不会串模型；切换期间的翻译会等待切换结果，过期 `revision` 请求返回 `409`。
- Windows 下，同一目录、同一对端口只允许一个启动器。重复启动会提示已有实例，适配器就绪时还会显示当前模型。遇到未知端口占用时保留报错，不接管或停止现有进程。
- Windows 下，每个新模型进程先挂起，绑定到当前启动器独占的 Job Object（`KILL_ON_JOB_CLOSE`），再恢复执行。启动器异常退出时由系统回收已绑定的模型。切换和回滚时重新绑定新进程。若绑定失败，停止该子进程并报告错误。
- 在窗口按 Ctrl+C，或双击上级目录的 [Stop-PAI-TR.cmd](../Stop-PAI-TR.cmd) 即可停止。后台运行时也可使用停止脚本。它通过当前 Windows 会话的命名事件通知对应的启动器，不开放 HTTP 停止接口，不按端口或进程名结束程序。正在加载模型或翻译时，退出可能需要等当前操作完成。
- 如果 llama 子进程意外退出，适配服务会停止并返回非零退出码。单独启动的旧式服务和其他软件不受停止脚本控制。

不传参数时兼容旧用法：默认端口 `18761`，llama 端口 `18762`，默认模型 `Hy-MT3-1.8B-Q4_K_M`。

## 单独启动（M0 兼容）

不使用 `run.py` 时，先启动 llama-server 再启动独立适配服务：

```powershell
llama\llama-server.exe -m models\HY-MT1.5-1.8B-Q4_K_M.gguf --offline --no-ui --log-disable --host 127.0.0.1 --port 18762 -a hy-mt -t 6 -np 1 -c 4096 -ngl 0
python server.py --port 18761 --llama-port 18762
# 可选：显式指定响应中的模型标签（仅标签，不改变路径）
python server.py --port 18761 --llama-port 18762 --model Hy-MT2-1.8B-Q4_K_M
```

- `AdapterServer(port, llama_port)`、`call_upstream(port, text)` 与独立 `server.py` 用法保持兼容。
- 独立模式保持原翻译响应结构（`/health` 与 `/v1/translate` 不强制增加 `revision`/`models`；`/health` 另含本机 ASR 状态 `asr`）。
- 独立模式不支持模型切换：`POST /v1/model` 返回 `503 {"error":{"code":"model_control_unavailable",...}}`。
- 独立模式仍可 `GET /v1/models`，原样读取上游 llama-server 的 `/v1/models` 实际模型信息。
- 独立模式 `--model` 仅作为响应标签；也可通过 `GET /v1/models` 查询上游实际模型。

## 接口

### `GET /health`

正式托管模式返回：

```json
{
  "status": "ok",
  "backend": "real",
  "model": "Hy-MT3-1.8B-Q4_K_M",
  "models": ["Hy-MT3-1.8B-Q4_K_M", "HY-MT1.5-1.8B-Q4_K_M"],
  "revision": "不透明字符串",
  "device": "gpu",
  "llama_exe": "C:\\PAI-TR\\PAI-R\\llama-cuda\\llama-server.exe",
  "asr": {
    "available": true,
    "state": "idle",
    "languages": ["en", "ja"],
    "default_language": "en",
    "model": "parakeet-unified-en-0.6b-Q8_0",
    "backend": "vulkan",
    "warmed": false,
    "session_active": false,
    "error": null
  }
}
```

- `device`：当前实际后端，`gpu`（CUDA 版 llama-server，模型层卸载到 GPU）或 `cpu`（CPU 回退/强制 CPU）。
- `llama_exe`：当前运行的 llama-server 可执行文件的绝对路径。
- `model` 为当前实际运行的模型文件 stem。
- `models` 为固定白名单顺序。
- 每次启动成功或切换成功都会生成新的不透明 `revision`；切换失败回滚时 `revision` 不变。
- 独立模式返回 `status`/`model`/`backend` 原字段，并同样附带 `asr` 状态；原有翻译健康检查字段不变。
- `asr.available` 表示本机 `transcribe_cpp` 与至少一个模型文件可用；`state` 为 `idle`/`loading`/`ready`/`active`/`error`/`unavailable`。`asr.models` 还按语言列出模型、是否已加载/预热和是否支持原生流式。

### `POST /v1/model`

请求头必须同时满足：

- `Host` 必须为 `127.0.0.1:<本端口>`。
- 无 `Origin` 或 `Origin` 以 `chrome-extension://` 开头。
- `Content-Type` 为 `application/json`（可带 `charset`）。
- 额外要求 `X-PAI-TR: 1`。

请求体（JSON，仅允许 `model` 字段）：

```json
{"model": "Hy-MT3-1.8B-Q4_K_M"}
```

- `model` 只能是白名单中的已知 stem；未知值、路径或额外字段返回 `400`。
- 成功（`200`）返回与 `GET /health` 完全相同的 JSON，并生成新的 `revision`。
- 切换到当前模型也会确认可用后生成新的 `revision`。

### `POST /v1/translate`

正式托管模式在原请求基础上接受可选的字符串 `revision`：

```json
{"text": "Hello world", "source": "en", "target": "zh-CN", "revision": "上次 /health 返回的值"}
```

- `text` 接受 1–1500 个字符，`source` 可选 `en`、`ja` 或 `auto`，`target` 固定为 `zh-CN`。多语种字幕可通过 `auto` 让当前翻译模型自行判断原文。语音识别仍使用已安装的英语、日语模型。
- 提供 `revision` 且与当前值不符时返回 `409`，不会调用上游，避免过期请求使用新模型。
- 未提供 `revision` 时使用当前活动模型（翻译与切换仍串行互斥）。

成功（`200`，正式托管模式）：

```json
{
  "translation": "你好",
  "model": "Hy-MT3-1.8B-Q4_K_M",
  "backend": "real",
  "revision": "与当前 /health 相同"
}
```

独立模式成功响应保持 M0 结构，不含 `revision`：

```json
{"translation": "你好", "model": "HY-MT1.5-1.8B-Q4_K_M", "backend": "real"}
```

仅当上游 `finish_reason` 为 `stop` 且返回内容非空时才返回成功。

### `GET /v1/models`

- 独立模式：代理读取本机上游 `GET /v1/models` 的实际模型信息。
- 正式托管模式：返回白名单模型列表、当前活动模型与 `revision`。

### 本机语音识别：`/v1/asr/start`、`/v1/asr/chunk`、`/v1/asr/stop`

这是供 Chrome 扩展测试接入的本机 ASR 接口，只接受 16 kHz 单声道 PCM16（小端）音频，不接收文件路径，不写入磁盘，不记录音频或识别文本。变更类请求必须同时满足：`Host: 127.0.0.1:<port>`、无 `Origin` 或 `chrome-extension://` 开头、`Content-Type: application/json`、`X-PAI-TR: 1`。音频块请求体上限单独放宽到 256 KiB JSON（`start`/`stop` 与普通翻译接口仍为 64 KiB）；单个音频块原始 PCM16 上限 128 KiB（约 4.096 秒）。

- `POST /v1/asr/start`：请求体 `{"language":"en"}`（`en` 或 `ja`，默认 `en`）。返回 `session_id`、`language`、`model`、`backend`、`supports_streaming`、`warmed`、`load_ms`、`warmup_ms`。同一时间只保留一个会话，新的 start 会先结束旧会话。
- `POST /v1/asr/chunk`：请求体 `{"session_id":"...","audio":"<base64 PCM16LE>"}`。返回 `session_id`、`language`、`text`、`committed`、`tentative`、`final:false`。`committed` 为较稳定前缀，`tentative` 为未稳定后缀。
- `POST /v1/asr/stop`：请求体 `{"session_id":"..."}`，结束对应会话并返回最终文本（`final:true`、`tentative:""`）。

模型与运行方式：

- 英语默认加载 Parakeet Unified EN 0.6B（`parakeet-unified-en-0.6b-Q8_0.gguf`），使用原生流式；日语映射 Cohere Transcribe Nano（`cohere-transcribe-2.0-nano-Q8_0.gguf`），非流式模型以有界内存滚动窗口驱动。接口按 `language` 选择模型，不写死为英语。
- 默认 `backend=vulkan`；首次加载模型后先在 1 秒静音上执行一次预热推理，`load_ms`/`warmup_ms` 单独返回，不把冷启动混入稳定延迟。模型只在首次 `/v1/asr/start` 时加载，不影响翻译服务启动。
- 模型目录默认为 `PAI-R/models/asr/`，可用 `PAI_R_ASR_MODEL_DIR` 覆盖，`PAI_R_ASR_BACKEND` 覆盖 backend。模型文件只读，不会下载或复制模型。
- 只读输入音频只用于测试检查，不会由服务端落盘；会话音频只存在内存中，停止或新开会话即释放。

## 错误响应

统一为 `{"error": {"code": "...", "message": "..."}}`，错误响应会关闭连接且不包含原文。

| 状态码 | 场景 |
| --- | --- |
| 400 | JSON 非法、字段类型/长度非法、未知模型或额外模型字段、`revision` 非字符串、ASR 语言/会话/音频格式非法 |
| 403 | `Host` 非法、外部 `Origin`、缺少或错误的 `X-PAI-TR` |
| 404 | 未知路径、白名单模型文件缺失（`model_file_missing`）、ASR 会话不存在（`session_not_found`） |
| 405 | 不支持的方法 |
| 409 | 翻译 `revision` 与当前不一致（`revision_mismatch`）；管理器启动状态冲突 |
| 411 / 413 | 缺少 `Content-Length` / 请求体或 ASR 音频块过大 |
| 415 | `/v1/model`、`/v1/glossary`、`/v1/asr/*` 的 `Content-Type` 不是 `application/json` |
| 502 | 上游返回非 200、非法 JSON、无 choices、`finish_reason` 非 `stop`（截断等）或空结果；ASR 推理/收尾失败 |
| 503 | 上游不可用、独立模式不支持切换、模型启动失败、rollback 失败、llama 端口被占用、本机 ASR 不可用 |
| 504 | 上游超时、模型启动等待就绪超时 |

## 安全与隐私

- 仅绑定 `127.0.0.1`，`Host` 只接受 `127.0.0.1:<port>`。
- `Origin` 仅允许不存在或 `chrome-extension://` 开头；模型切换、术语写入和 `/v1/asr/*` 额外要求 `X-PAI-TR: 1` 与 `application/json`。
- 模型请求只接受固定白名单 stem，不接受任何自定义路径。
- 不记录原文、请求体或浏览内容；错误响应不包含原文。
- ASR 不保存原始音频、完整字幕或请求日志；音频只在内存中处理，`/health` 只报告状态字段。
- 只停止自己有句柄的 llama 子进程，不按端口杀进程。

## 翻译业务保持不变

- 上游模型别名：`hy-mt`
- 唯一一条 `user` 消息：`将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：` + 两个换行 + 原文
- `temperature: 0`、`max_tokens: 1536`、`stream: false`
- 术语替换仍由扩展和文档客户端完成。托管模式只保存用户填写的术语表到 `data/glossary.txt`，不保存网页或文档正文。
- `GET /v1/glossary` 返回 `{text, count}`。`POST /v1/glossary` 需要 `X-PAI-TR: 1` 与 JSON `{"text":"..."}`。独立旧适配器对术语接口返回 503。

## 测试

```powershell
python -m unittest -v test_server.py
python -m unittest -v test_model_switch.py
python -m unittest -v test_glossary.py
python -m unittest -v test_lifecycle.py test_stop_signal.py
python -m unittest -v test_gpu_backend.py
python -m unittest -v test_asr.py
```

测试均使用本地模拟上游/轻量假 llama 进程，不依赖第三方包，也不会启动真实 GGUF 重模型。
`test_gpu_backend.py` 用临时目录里复制成 `llama-server.exe` 名字的解释器路径区分 GPU/CPU 构建，
覆盖默认优先 GPU、GPU 探测失败/启动失败/超时/日志未卸载时回退 CPU、以及 `--force-cpu` / `PAI_R_DEVICE` 强制 CPU，不访问真实显卡。
`test_asr.py` 用假 ASR 模型验证会话、单会话替换、预热、流式/滚动窗口和 HTTP 鉴权/体积上限，不加载真实模型。

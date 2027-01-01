# PAI-TR 0.9.2-beta

[安装](../README.md) · [使用说明](../PAI-TR-使用说明.md) · [Chrome 扩展](extension/README.md)

## 本地文档双语阅读

启动 [PAI-R](../Start-PAI-TR.cmd) 后，从资源管理器将文件拖到 [Translate-Document.cmd](../Translate-Document.cmd)。直接双击可通过 Python 的 Tk 文件选择框选取文档。也可以在项目根目录运行以下命令，示例路径请换成你的文件。

~~~powershell
python -B -X utf8 PAI-TR/documents/translate.py "D:\资料\paper.pdf" --source en --out "D:\资料\paper.zh.html"
~~~

- 输入支持文本 PDF、DOCX 和 EPUB。默认在原文件旁生成 `<文件名>.双语.html`。指定的输出目录须已存在。同名文件会保留，导出需要另选文件名。
- `--source auto` 按段判断，含假名按日语，含汉字但无假名的段落保留原文。可用 `--source en` 或 `--source ja` 强制指定来源语。长段按句界、空格或长度拆分，每片至多 350 个字符。
- 客户端顺序直连 `127.0.0.1`，默认端口 18761，可用 `--port` 指定本机测试端口。使用当前 PAI-R 模型，校验服务版本、模型及非空译文。启动时读取与扩展共用的本机术语表；服务无术语接口时按空表继续。切换模型、服务异常或中途取消时，重新运行即可。术语占位符、标识符或数字未能核对时，该段保留原文。
- 首次使用 PDF 时，在项目根目录用 Python 3.12 执行以下安装和测试命令。DOCX、EPUB 只用标准库。

~~~powershell
python -m pip install --target PAI-TR/documents/.packages -r PAI-TR/documents/requirements.txt
python -B -X utf8 -m unittest discover -s PAI-TR/documents
~~~

## 翻译样例测试

在 `PAI-TR` 子目录下执行，使用 Python 3.12 标准库。

### 运行

```bash
python benchmark.py --port 18761 --cases cases.jsonl --out report.json --timeout 120
```

- 服务端需监听 `127.0.0.1:{port}`，提供 `POST /v1/translate`，返回 `{translation, model, backend}`。
- 客户端用 `http.client` 直连，不跟随重定向、不走代理。
- 正常模式拒绝 `backend="mock"`；`--allow-mock` 仅供测试。
- 报告 `report.json`：逐条保留原始字段与 `translation/model/latency_ms/error`，并按语言、领域分组统计成功数与耗时。
- 翻译结果未自动评判，需人工对照 `reference` 核对；任意失败退出码非零，诊断打印到 stderr。

### 测试

```bash
python -m unittest -v test_benchmark.py
```

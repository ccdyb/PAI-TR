"""PAI-TR M5：把 PDF / DOCX / EPUB 逐段翻译成简体中文并输出离线双语 HTML。

用法：python translate.py <输入路径> [--source auto|en|ja] [--out HTML路径] [--port 18761]
省略输入路径时弹出文件选择框。翻译只连本机 http://127.0.0.1:<port> 的 /health 与
/v1/translate（顺序请求）；不联网、不使用外部资源、不覆盖已有文件。
"""
from __future__ import annotations

import argparse
import datetime
import html
import http.client
import json
import os
import re
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import fidelity
import reader
from reader import Document, DocumentError

TARGET_LANG = "zh-CN"
DEFAULT_PORT = 18761
CHUNK_LIMIT = 350  # 单次翻译请求的字符上限
TIMEOUT = 60.0  # 单次 HTTP 请求超时（秒）
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
KIND_LABELS = {"pdf": "PDF", "docx": "DOCX", "epub": "EPUB"}


class TranslateError(Exception):
    """面向用户的错误（中文说明，不含正文）。"""


class Cancelled(Exception):
    """用户取消。"""


# ---------------------------------------------------------------- 语言判断与切分

_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f]")
# 句末之后的分界：. ! ? ; : 后跟空白；日文/中文句末标点，或后跟可直接开始的字符（如右引号）
_SENTENCE_BREAK_RE = re.compile(
    r"(?<=[.!?;:])\s+"
    r"|(?<=[。！？；：])"
    r"|(?<=\.)(?=[\"'”’)\]]*\s*[A-Z\u3040-\u30ff])"
    r"|(?<=[。！？])(?=[\"'”’）】」』])"
)


def detect_lang(text: str) -> str:
    """按段判断语言：ja（含假名）、zh（含汉字无假名，已有中文，保留）、en（有拉丁字母）、none（保留）。"""
    if _KANA_RE.search(text):
        return "ja"
    if _HAN_RE.search(text):
        return "zh"
    if _LATIN_RE.search(text):
        return "en"
    return "none"


def split_segments(text: str, limit: int = CHUNK_LIMIT) -> list[str]:
    """按句末、空格、硬边界的优先次序拆分，原文可直接拼回。"""
    if limit <= 0:
        raise ValueError('分段长度必须大于零')
    parts = []
    start = 0
    while len(text) - start > limit:
        end = start + limit
        cut = 0
        for match in _SENTENCE_BREAK_RE.finditer(text, start, end):
            cut = match.end()
        if cut <= start:
            cut = text.rfind(' ', start, end) + 1
        if cut <= start:
            cut = end
        parts.append(text[start:cut])
        start = cut
    parts.append(text[start:])
    return parts


@dataclass(frozen=True)
class ServiceInfo:
    model: str
    revision: str


class Translator:
    """顺序直连本机翻译接口的客户端（http.client，不走代理）。"""

    def __init__(self, port: int, timeout: float = TIMEOUT) -> None:
        self.port = port
        self.timeout = timeout
        self._conn: http.client.HTTPConnection | None = None
        self.info: ServiceInfo | None = None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
        payload = None
        headers = {"Accept": "application/json"}
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Content-Length"] = str(len(payload))
        if self._conn is None:
            self._conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            self._conn.request(method, path, body=payload, headers=headers)
            resp = self._conn.getresponse()
            data = resp.read(MAX_RESPONSE_BYTES + 1)
            if resp.will_close or resp.getheader("Connection", "").lower() == "close":
                self.close()
        except BaseException:
            self.close()
            raise
        if len(data) > MAX_RESPONSE_BYTES:
            raise TranslateError("翻译服务返回的数据过大，已中止，请重试")
        return resp.status, data

    def health(self) -> ServiceInfo:
        try:
            status, data = self._request("GET", "/health")
        except (OSError, http.client.HTTPException) as exc:
            raise TranslateError(
                f"无法连接本机翻译服务 127.0.0.1:{self.port}（{_exc_reason(exc)}），"
                "请确认服务已启动后重试"
            ) from None
        if status != 200:
            raise TranslateError(f"翻译服务 /health 返回状态 {status}，请确认服务后重试")
        try:
            info = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TranslateError("翻译服务 /health 返回的不是合法 JSON，可能版本不匹配，请重试") from None
        if not isinstance(info, dict):
            raise TranslateError("翻译服务 /health 响应格式不正确，请重试")
        model = info.get("model")
        revision = info.get('revision')
        if info.get('status') != 'ok' or info.get('backend') != 'real':
            raise TranslateError('请确认 PAI-R 本机翻译服务已就绪。')
        if not isinstance(model, str) or not model.strip():
            raise TranslateError('本机服务未提供模型名称。')
        if not isinstance(revision, str) or not revision.strip():
            raise TranslateError('本机服务未提供模型版本。')
        self.info = ServiceInfo(model=model, revision=revision)
        return self.info

    def translate(self, text: str, source: str) -> str:
        if self.info is None:
            raise TranslateError("内部错误：尚未读取服务版本")
        expected = self.info
        try:
            status, data = self._request(
                "POST",
                "/v1/translate",
                {
                    "text": text,
                    "source": source,
                    "target": TARGET_LANG,
                    "revision": expected.revision,
                },
            )
        except (OSError, http.client.HTTPException) as exc:
            raise TranslateError(
                f"翻译请求失败或超时（{_exc_reason(exc)}），已中止，请稍后重试"
            ) from None
        if status == 409:
            raise TranslateError("翻译服务返回 409：模型版本与 /health 报告不一致，已中止，请稍后重试")
        if status != 200:
            raise TranslateError(f"翻译服务返回异常状态 {status}，已中止，请稍后重试")
        try:
            result = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TranslateError("翻译服务返回的内容不是合法 JSON，已中止，请重试") from None
        if not isinstance(result, dict):
            raise TranslateError("翻译服务返回格式不正确，已中止，请重试")
        if result.get("backend") != "real":
            raise TranslateError(f"翻译服务返回的 backend 不是 real（{result.get('backend')!r}），已中止")
        if result.get("model") != expected.model:
            raise TranslateError("翻译服务返回的模型与 /health 不一致，已中止，请稍后重试")
        if result.get("revision") != expected.revision:
            raise TranslateError("翻译服务返回的版本与 /health 不一致，已中止，请稍后重试")
        translation = result.get("translation")
        if not isinstance(translation, str) or not translation.strip():
            raise TranslateError("翻译服务返回了空译文，已中止，请稍后重试")
        return translation

    def glossary(self) -> tuple[list[dict], str]:
        try:
            status, data = self._request("GET", "/v1/glossary")
        except (OSError, http.client.HTTPException):
            return [], "无法读取本机术语表，本次按空表翻译"
        if status in (404, 503):
            return [], "本机服务未提供术语表接口，本次按空表翻译"
        if status != 200:
            return [], "本机术语表读取失败，本次按空表翻译"
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return [], "本机术语表格式不正确，本次按空表翻译"
        try:
            terms = fidelity.fetch_terms_from_payload(payload if isinstance(payload, dict) else None)
        except Exception:
            return [], "本机术语表无法解析，本次按空表翻译"
        if terms:
            return terms, f"已读取术语 {len(terms)} 条"
        return [], "当前术语表为空"


def _exc_reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError) or (isinstance(exc, OSError) and "timed out" in str(exc).lower()):
        return "请求超时"
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒绝"
    msg = str(exc)
    return f"{type(exc).__name__}: {msg[:120]}" if msg else type(exc).__name__


# ---------------------------------------------------------------- 计划、翻译与进度


@dataclass
class Segment:
    text: str
    lang: str  # en / ja 表示待翻译；"" 表示保留原文


@dataclass
class Paragraph:
    kind: str  # "p" 段落 / "note" 不可翻译的提示
    segments: list[Segment] = field(default_factory=list)
    translations: list[str | None] = field(default_factory=list)
    note: str = ""  # kind == "note" 时的提示文字


@dataclass
class Section:
    title: str | None
    paragraphs: list[Paragraph]


def plan_document(doc: Document, source: str) -> tuple[list[Section], list[Segment], int]:
    """展开为 分区 → 段落 → 片段，并返回按文档顺序排列的待翻译片段列表与保留片段数。

    source 为 en/ja 时强制该语言；auto 时按段判断（中文或纯数字等保留原文）。
    """
    sections: list[Section] = []
    todo: list[Segment] = []
    kept = 0
    for group in doc.groups:
        paragraphs: list[Paragraph] = []
        for block in group.blocks:
            if block.kind != "p":
                paragraphs.append(Paragraph("note", note=block.text))
                continue
            segments: list[Segment] = []
            detected = detect_lang(block.text)
            lang = source if source != 'auto' else detected
            if detected == 'none' or lang == 'zh':
                lang = ''
            for piece in split_segments(block.text):
                seg = Segment(piece, lang)
                segments.append(seg)
                if lang:
                    todo.append(seg)
                else:
                    kept += 1
            paragraphs.append(Paragraph("p", segments, [None] * len(segments)))
        sections.append(Section(group.title, paragraphs))
    return sections, todo, kept


def _translate_prepared(translator: Translator, prepared: dict, lang: str) -> tuple[bool, str, str]:
    raw = translator.translate(prepared["request"], lang)
    return fidelity.restore_segment(raw, prepared)


def translate_one(
    translator: Translator,
    text: str,
    lang: str,
    terms: list[dict],
    *,
    log=None,
) -> str:
    prepared = fidelity.prepare_segment(text, terms)
    ok, restored, reason = _translate_prepared(translator, prepared, lang)
    if ok and fidelity.consecutive_ok(text, restored) and fidelity.numbers_preserved(text, restored):
        return restored
    pattern = fidelity.numbered_parts(text)
    if pattern is not None and (not ok or not fidelity.consecutive_ok(text, restored)):
        size = max(1, (len(pattern["parts"]) + 3) // 4)
        pieces = []
        for start in range(0, len(pattern["parts"]), size):
            piece = " ".join(pattern["parts"][start : start + size])
            piece_prep = fidelity.prepare_segment(piece, terms)
            piece_ok, piece_text, piece_reason = _translate_prepared(translator, piece_prep, lang)
            if not piece_ok or not fidelity.numbers_preserved(piece, piece_text):
                if log:
                    log("连续编号未能核对，已保留该段原文")
                return text
            pieces.append(piece_text)
        joined = "".join(pieces)
        if fidelity.consecutive_ok(text, joined):
            return joined
        if log:
            log("连续编号未能核对，已保留该段原文")
        return text
    if ok and not fidelity.numbers_preserved(text, restored):
        retry_ok, retry_text, _ = _translate_prepared(translator, prepared, lang)
        if retry_ok and fidelity.numbers_preserved(text, retry_text):
            return retry_text
        if log:
            log("数字未能核对，已保留该段原文")
        return text
    if not ok:
        if log:
            log(reason + "，已保留该段原文")
        return text
    return restored


def translate_segments(
    todo: list[Segment],
    translator: Translator,
    *,
    on_progress=None,
    cancel: threading.Event | None = None,
    terms: list[dict] | None = None,
    log=None,
) -> list[str]:
    """顺序逐片段翻译，返回与 todo 对应的译文；服务级错误立即抛出。"""
    total = len(todo)
    results: list[str] = []
    glossary_terms = terms or []
    for index, seg in enumerate(todo, 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        results.append(translate_one(translator, seg.text, seg.lang, glossary_terms, log=log))
        if on_progress is not None:
            on_progress(index, total)
    return results


class Progress:
    """控制台进度（只含数字，不输出任何正文）。"""

    def __init__(self, log=print, step: int = 10) -> None:
        self.log = log
        self.step = step
        self.last = 0

    def __call__(self, done: int, total: int) -> None:
        if done == total or done == 1 or done - self.last >= self.step:
            self.last = done
            self.log(f"翻译进度 {done}/{total}（{done * 100 // max(total, 1)}%）")


# ---------------------------------------------------------------- HTML 渲染

_CSS = r"""
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1b1f;--muted:#666670;--src:#3b3b44;--dst:#0b3d91;--rule:#e2e2e9;--note:#7a5200;--card:#f5f5f8;}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#101115;--fg:#e9e9ef;--muted:#9b9ba9;--src:#c5c7d1;--dst:#9cc4ff;--rule:#2b2d36;--note:#f0c36a;--card:#181a20;}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0 auto;max-width:1280px;padding:0 16px 56px;background:var(--bg);color:var(--fg);font:16px/1.75 -apple-system,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif;overflow-wrap:anywhere}
header{position:sticky;top:0;z-index:2;background:var(--bg);padding:14px 0 10px;border-bottom:1px solid var(--rule)}
h1{margin:0 0 4px;font-size:1.1rem;line-height:1.5;font-weight:600}
.meta{margin:0;font-size:.8rem;color:var(--muted)}
main{margin-top:2px}
section{margin-top:6px}
h2{margin:18px 0 6px;padding:6px 10px;font-size:1.0rem;line-height:1.5;font-weight:600;background:var(--card);border-left:4px solid var(--dst)}
article{padding:10px 0;border-bottom:1px solid var(--rule)}
.pair{display:grid;gap:2px}
.src,.dst{margin:0;white-space:pre-wrap}
.src{color:var(--src)}
.dst{color:var(--dst)}
.note{display:block;margin:10px 0;padding:8px 10px;border:1px dashed var(--rule);border-radius:8px;color:var(--note);font-size:.9rem;text-decoration:none}
footer{margin-top:32px;font-size:.78rem;color:var(--muted);text-align:center}
@media (min-width:820px){
 body{padding:0 32px 64px}
 .pair{grid-template-columns:minmax(0,1fr) minmax(0,1fr);column-gap:36px;align-items:start}
 .src{padding-left:14px;border-left:2px solid var(--rule)}
 article{padding:13px 0}
 h2{margin-top:26px}
}
@media print{
 html{color-scheme:light}
 body{max-width:none;padding:0;background:#fff!important;color:#000!important;font-size:10.5pt}
 header{position:static;background:#fff;border-bottom:1px solid #999}
 .src{color:#333;border-left-color:#bbb}
 .dst{color:#000}
 h2{background:none;color:#000;border-left-color:#000}
 .note{color:#333;border-color:#999}
 article{break-inside:avoid;page-break-inside:avoid;border-bottom:1px solid #ccc}
 h2{break-after:avoid;page-break-after:avoid}
 .pair{grid-template-columns:minmax(0,1fr) minmax(0,1fr);column-gap:24px;align-items:start}
}
"""

_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _html_lang(seg_lang: str, text: str) -> str:
    if seg_lang:
        return seg_lang
    detected = detect_lang(text)
    return {"zh": "zh-CN", "ja": "ja", "en": "en"}.get(detected, "und")


def _render_article(paragraph: Paragraph) -> str:
    rows: list[str] = []
    for seg, dst in zip(paragraph.segments, paragraph.translations):
        src = f'<p class="src" lang="{_html_lang(seg.lang, seg.text)}">{_esc(seg.text)}</p>'
        if dst is not None:
            dst_html = f'<p class="dst" lang="{TARGET_LANG}">{_esc(dst)}</p>'
        else:
            dst_html = '<p class="meta">保留原文</p>'
        rows.append(f'<div class="pair">{src}{dst_html}</div>')
    return f"<article>{''.join(rows)}</article>"


def _render_note(text: str) -> str:
    return f'<p class="note" lang="zh-CN">{_esc(text)}</p>'


def render_html(
    doc: Document,
    source_name: str,
    sections: list[Section],
    *,
    source: str,
    stats: dict[str, object],
) -> str:
    """生成独立离线 HTML（UTF-8）。所有文本均转义，无外部资源、无用户脚本。"""
    title = f"{source_name} · 简体中文双语"
    out: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">',
        '<meta name="referrer" content="no-referrer">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_esc(title)}</title>",
    ]
    out.append(f"<style>{_CSS}</style>")
    out.append("</head>")
    out.append('<body id="top">')
    out.append("<header>")
    out.append(f"<h1>{_esc(title)}</h1>")
    kind = KIND_LABELS.get(doc.kind, doc.kind.upper())
    meta = (
        f"格式：{kind} · 原语言：{_source_label(source)} → 简体中文 · 段落：{stats['total']} · "
        f"已翻译片段：{stats['translated']} · 保留原文片段：{stats['kept']}"
    )
    if stats["notes"]:
        meta += f" · 无文本提示：{stats['notes']}"
    out.append(f'<p class="meta">{_esc(meta)}</p>')
    out.append("</header>")
    out.append("<main>")
    for index, section in enumerate(sections, 1):
        out.append('<section>')
        if section.title:
            # EPUB 标题已作为原文段落翻译，此处只显示阅读次序。
            heading = f'第 {index} 节' if doc.kind == 'epub' else section.title
            out.append(f'<h2>{_esc(heading)}</h2>')
        for para in section.paragraphs:
            out.append(_render_note(para.note) if para.kind == 'note' else _render_article(para))
        out.append('</section>')
    out.append("</main>")
    out.append(f'<footer>PAI-TR 本地双语阅读 · {_esc(stats["date"])}</footer>')
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"


def _source_label(source: str) -> str:
    return {"auto": "自动识别", "en": "英文", "ja": "日文"}[source]


# ---------------------------------------------------------------- 输出文件（临时文件 + 无覆盖提交）


def default_out_path(input_path: str | os.PathLike[str]) -> Path:
    p = Path(input_path)
    return p.with_name(f"{p.stem}.双语.html")


def validate_out_path(out: Path) -> None:
    """在开始翻译前检查输出位置，避免白做。"""
    if out.suffix.lower() not in ('.html', '.htm'):
        raise TranslateError('输出文件请使用 .html 扩展名。')
    if os.path.lexists(out):
        raise TranslateError(f'输出文件已存在，请使用 --out 指定新文件名或先重命名已有文件。{out}')
    if not out.parent.is_dir():
        raise TranslateError(f'请指定已存在的输出目录。{out.parent}')


def write_no_overwrite(out: Path, data: bytes) -> None:
    """在同一目录写完再发布。Windows 的 rename 在目标已存在时会失败。"""
    fd, name = tempfile.mkstemp(prefix='.paitr-', suffix='.tmp', dir=out.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == 'nt':
            tmp.rename(out)
        else:
            os.link(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def choose_input() -> str | None:
    """tkinter 文件选择框；用户取消返回 None。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        raise TranslateError(f"无法打开文件选择窗口（tkinter 不可用：{exc}），请直接传入文件路径") from None
    try:
        root = tk.Tk()
        root.withdraw()
    except Exception as exc:
        raise TranslateError(f"无法打开文件选择窗口（{exc}），请直接传入文件路径") from None
    try:
        path = filedialog.askopenfilename(
            parent=root,
            title="选择要翻译的文档（PDF / DOCX / EPUB）",
            filetypes=[
                ("支持的文档", "*.pdf *.docx *.epub"),
                ("PDF", "*.pdf"),
                ("Word 文档", "*.docx"),
                ("EPUB 电子书", "*.epub"),
                ("所有文件", "*.*"),
            ],
        )
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    return path or None


def run(
    input_path: str,
    source: str,
    out: Path,
    port: int,
    *,
    log=print,
    cancel: threading.Event | None = None,
    timeout: float = TIMEOUT,
) -> dict[str, object]:
    """读取 → 检查服务 → 顺序翻译 → 生成 HTML → 无覆盖提交；失败/取消不留任何输出。"""
    validate_out_path(out)
    try:
        doc = reader.read_document(input_path)
    except DocumentError as exc:
        raise TranslateError(str(exc)) from None
    sections, todo, kept = plan_document(doc, source)
    blocks = [b for g in doc.groups for b in g.blocks]
    stats: dict[str, object] = {
        "kind": doc.kind,
        "total": sum(1 for b in blocks if b.kind == "p"),
        "todo": len(todo),
        "translated": 0,
        "kept": kept,
        "notes": sum(1 for b in blocks if b.kind != "p"),
        "date": datetime.date.today().isoformat(),
        "service": None,
    }
    log(f"已读取 {KIND_LABELS.get(doc.kind, doc.kind)}：{len(doc.groups)} 个分区，{len(todo)} 个片段待翻译，{kept} 个片段保留原文")

    if todo:
        translator = Translator(port, timeout=timeout)
        try:
            info = translator.health()
            stats["service"] = f"{info.model}@{info.revision}"
            log(f"本机模型已就绪，正在使用 {info.model}")
            terms, glossary_note = translator.glossary()
            stats["glossary"] = len(terms)
            log(glossary_note)
            translations = translate_segments(
                todo, translator, on_progress=Progress(log), cancel=cancel, terms=terms, log=log
            )
        finally:
            translator.close()
        stats["translated"] = len(translations)
        # 把译文依次填回各片段
        it = iter(translations)
        for section in sections:
            for para in section.paragraphs:
                for i, seg in enumerate(para.segments):
                    if seg.lang:
                        para.translations[i] = next(it)
        assert next(it, None) is None
    else:
        log("没有需要翻译的片段（均为中文或不含可译文字），仅保留原文")

    if cancel is not None and cancel.is_set():
        raise Cancelled()
    page = render_html(doc, Path(input_path).name, sections, source=source, stats=stats)
    try:
        write_no_overwrite(out, page.encode("utf-8"))
    except FileExistsError:
        raise TranslateError(f"输出文件已存在（可能由其它进程同时创建），为避免覆盖不会写入：{out}") from None
    except OSError as exc:
        raise TranslateError(f"无法写入输出文件：{exc.strerror or exc}") from None
    log(f"已生成：{out}")
    return stats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把本地 PDF/DOCX/EPUB 逐段翻译为简体中文，生成离线双语 HTML（不覆盖已有文件）。"
    )
    parser.add_argument("input", nargs="?", help="输入文档路径（.pdf / .docx / .epub）；省略时弹出文件选择框")
    parser.add_argument("--source", choices=("auto", "en", "ja"), default="auto", help="原文语言（默认 auto：按段判断英/日）")
    parser.add_argument("--out", metavar="HTML", help="输出 HTML 路径（默认：源文件旁 <名称>.双语.html）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"本机翻译服务端口（默认 {DEFAULT_PORT}）")
    return parser


def main(argv: list[str] | None = None, *, log=print, choose=choose_input) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    try:
        if not 1 <= args.port <= 65535:
            raise TranslateError(f"端口号无效：{args.port}")
        input_path = args.input
        if input_path is None:
            input_path = choose()
            if not input_path:
                log("已取消，未生成文件。")
                return 0
        out = Path(args.out) if args.out else default_out_path(input_path)
        run(input_path, args.source, out, args.port, log=log)
        return 0
    except TranslateError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        print("未生成输出文件。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消，未生成输出文件。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())

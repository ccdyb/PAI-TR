"""M5 本地文档双语阅读的测试：只用自造样本与模拟本机接口，不启动真实服务。"""
from __future__ import annotations

import http.server
import io
import json
import re
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reader  # noqa: E402
import translate  # noqa: E402

# ---------------------------------------------------------------- 样本构造


def _zip_bytes(entries: list[tuple[str, bytes | str, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, ctype in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = ctype
            if isinstance(data, str):
                data = data.encode("utf-8")
            zf.writestr(info, data)
    return buf.getvalue()


def make_docx(body: str, styles: str | None = None) -> bytes:
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    entries: list[tuple[str, bytes | str, int]] = [
        ("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="x"/>', zipfile.ZIP_DEFLATED),
        ("word/document.xml", doc, zipfile.ZIP_DEFLATED),
    ]
    if styles is not None:
        entries.append(("word/styles.xml", styles, zipfile.ZIP_DEFLATED))
    return _zip_bytes(entries)


def w_p(*runs: str, ppr: str = "") -> str:
    ppr_xml = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    return f"<w:p>{ppr_xml}{''.join(runs)}</w:p>"


def w_r(*texts: str, rpr: str = "") -> str:
    rpr_xml = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
    esc = "".join(f'<w:t xml:space="preserve">{escape(t)}</w:t>' for t in texts)
    return f"<w:r>{rpr_xml}{esc}</w:r>"


def make_epub(chapters: list[tuple[str, str]], title: str = "Book", extra: list[tuple[str, bytes]] | None = None) -> bytes:
    """chapters: (文件名, 章节正文)。构造时去掉正文里的 DOCTYPE（避免外部 DTD 引用），保留其余内容。"""
    container = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )
    items = []
    refs = []
    files: list[tuple[str, bytes | str, int]] = [
        ("mimetype", b"application/epub+zip", zipfile.ZIP_STORED),
        ("META-INF/container.xml", container, zipfile.ZIP_DEFLATED),
    ]
    for i, (name, body) in enumerate(chapters):
        items.append(f'<item id="c{i}" href="text/{name}" media-type="application/xhtml+xml"/>')
        refs.append(f'<itemref idref="c{i}"/>')
        files.append((f"OEBPS/text/{name}", body, zipfile.ZIP_DEFLATED))
    opf = (
        '<?xml version="1.0"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title></metadata>'
        f"<manifest>{''.join(items)}</manifest><spine>{''.join(refs)}</spine></package>"
    )
    files.append(("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED))
    for name, data in extra or []:
        files.append((name, data, zipfile.ZIP_DEFLATED))
    return _zip_bytes(files)


def xhtml(body: str, title: str = "", doctype: bool = False) -> str:
    dt = '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">' if doctype else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>' + dt +
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>' + title + "</title></head>"
        f"<body>{body}</body></html>"
    )


# ---------------------------------------------------------------- 模拟本机翻译服务


class MockService:
    """基于 http.server 的假翻译服务（仅监听 127.0.0.1 的随机端口）。"""

    def __init__(self, fail_at: int | None = None, fail_status: int = 500, bad_revision: bool = False,
                 backend: str = "real", translation: str | None = None, delay: float = 0.0,
                 health: dict | None = None, empty: bool = False, echo_numbers: bool = True) -> None:
        self.fail_at = fail_at
        self.fail_status = fail_status
        self.bad_revision = bad_revision
        self.backend = backend
        self.translation = translation
        self.delay = delay
        self.health_payload = health if health is not None else {"status": "ok", "backend": "real", "model": "mock-model", "revision": "rev-1"}
        self.empty = empty
        self.echo_numbers = echo_numbers
        self.glossary_payload = None
        self.requests: list[tuple[str, str, dict | None]] = []
        self.lock = threading.Lock()
        self._httpd = None
        self._thread = None

    def __enter__(self):
        svc = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # 静默
                pass

            def _send(self, status: int, payload: dict) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass  # 客户端已超时断开（超时测试的预期行为）

            def do_GET(self):
                if self.path == "/v1/glossary":
                    with svc.lock:
                        svc.requests.append(("GET", self.path, None))
                    payload = getattr(svc, "glossary_payload", None)
                    if payload is None:
                        self._send(404, {"error": {"code": "not_found", "message": "not found"}})
                        return
                    self._send(200, payload)
                    return
                if self.path != "/health":
                    self._send(404, {"error": "not found"})
                    return
                with svc.lock:
                    svc.requests.append(("GET", self.path, None))
                self._send(200, svc.health_payload)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                import time

                if svc.delay:
                    time.sleep(svc.delay)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send(400, {"error": "bad json"})
                    return
                with svc.lock:
                    svc.requests.append(("POST", self.path, body))
                    count = sum(1 for m, p, _ in svc.requests if m == "POST")
                if self.path != "/v1/translate":
                    self._send(404, {"error": "not found"})
                    return
                if svc.fail_at is not None and count >= svc.fail_at:
                    self._send(svc.fail_status, {"error": "injected failure"})
                    return
                rev = "rev-other" if svc.bad_revision else body.get("revision")
                src = body.get("text", "")
                if svc.empty:
                    text = ""
                elif svc.translation is not None:
                    text = svc.translation
                    for token in re.findall(r"\S*PAI_[TI]\d+\S*", src):
                        if token not in text:
                            text += token
                    if svc.echo_numbers:
                        need = Counter(re.findall(r"[+\-−]?\d+(?:\.\d+)?", src))
                        have = Counter(re.findall(r"[+\-−]?\d+(?:\.\d+)?", text))
                        for number, count in need.items():
                            missing = count - have[number]
                            if missing > 0:
                                text += (" " + number) * missing
                else:
                    text = "译"
                    for token in re.findall(r"\S*PAI_[TI]\d+\S*", src):
                        if token not in text:
                            text += token
                    if svc.echo_numbers:
                        need = Counter(re.findall(r"[+\-−]?\d+(?:\.\d+)?", src))
                        have = Counter(re.findall(r"[+\-−]?\d+(?:\.\d+)?", text))
                        for number, count in need.items():
                            missing = count - have[number]
                            if missing > 0:
                                text += (" " + number) * missing
                self._send(
                    200,
                    {
                        "translation": text,
                        "backend": svc.backend,
                        "model": "mock-model",
                        "revision": rev,
                    },
                )

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
        return False


# ---------------------------------------------------------------- 假 pypdf（仅用于测试 PDF 分支，不依赖真实 pypdf）


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def get_contents(self):
        return None

    def extract_text(self, *args, **kwargs) -> str:
        return self._text


class _FakeReader:
    def __init__(self, pages: list[str], encrypted: bool = False) -> None:
        self.is_encrypted = encrypted
        self.pages = [_FakePage(p) for p in pages]
        self._password_ok = False

    def decrypt(self, password: str) -> int:
        return 1 if self._password_ok else 0


class _FakePypdf:
    class PdfReader:
        pages: list[str] = []
        encrypted = False

        def __new__(cls, path):
            obj = _FakeReader(cls.pages, cls.encrypted)
            return obj


# ---------------------------------------------------------------- 测试


class ReaderDocxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def test_paragraphs_tables_revisions_and_hidden(self) -> None:
        styles = (
            '<?xml version="1.0"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:style w:type="paragraph" w:styleId="Secret"><w:name w:val="Secret"/><w:rPr><w:vanish/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Secret2"><w:name w:val="Secret2"/><w:basedOn w:val="Secret"/></w:style>'
            '<w:style w:type="paragraph" w:styleId="Hidden"><w:name w:val="Hidden"/><w:rPr><w:vanish w:val="false"/></w:rPr></w:style>'
            "</w:styles>"
        )
        body = "".join(
            [
                w_p(w_r("Hello "), w_r("<world> & friends")),
                # 被删除的修订内容：跳过
                w_p(w_r("kept "), "<w:del w:id=\"1\" w:author=\"a\"><w:r><w:delText>deleted</w:delText></w:r></w:del>", w_r("end")),
                # 插入的修订内容：保留
                w_p("<w:ins w:id=\"2\" w:author=\"a\">" + w_r("Inserted text") + "</w:ins>"),
                # 隐藏 run：跳过
                w_p(w_r("visible "), w_r("secret", rpr="<w:vanish/>"), w_r(" after")),
                # 隐藏样式段落（含继承）：跳过
                w_p(w_r("hidden by style"), ppr='<w:pStyle w:val="Secret2"/>'),
                # 样式里 vanish=false：可见
                w_p(w_r("not hidden"), ppr='<w:pStyle w:val="Hidden"/>'),
                # 表格：按行/单元格顺序取段落
                "<w:tbl><w:tr><w:tc>" + w_p(w_r("Cell A")) + "</w:tc><w:tc>" + w_p(w_r("Cell B")) + "</w:tc></w:tr>"
                "<w:tr><w:tc>" + w_p(w_r("Cell C")) + "</w:tc><w:tc>" + w_p(w_r("Cell D")) + "</w:tc></w:tr></w:tbl>",
                # 最后一个段落恰好被标记为删除
                w_p("<w:del w:id=\"3\"><w:r><w:delText>last</w:delText></w:r></w:del>"),
            ]
        )
        path = self._write("sample.docx", make_docx(body, styles))
        doc = reader.read_document(path)
        self.assertEqual(doc.kind, "docx")
        texts = [b.text for b in doc.groups[0].blocks]
        self.assertEqual(
            texts,
            ["Hello <world> & friends", "kept end", "Inserted text", "visible after", "not hidden", "Cell A", "Cell B", "Cell C", "Cell D"],
        )

    def test_character_style_hidden(self) -> None:
        styles = '<w:style w:styleId="Hidden"><w:rPr><w:vanish/></w:rPr></w:style>'
        body = w_p(w_r('Visible'), w_r('Private', rpr='<w:rStyle w:val="Hidden"/>'))
        path = self._write('hidden.docx', make_docx(body, styles))
        self.assertEqual(reader.read_document(path).groups[0].blocks[0].text, 'Visible')

    def test_broken_last_paragraph_before_sectpr(self) -> None:
        body = w_p(w_r("A")) + "<w:sectPr/>" + w_p("<w:del w:id=\"1\"><w:r><w:delText>gone</w:delText></w:r></w:del>")
        path = self._write("broken.docx", make_docx(body))
        doc = reader.read_document(path)
        self.assertEqual([b.text for b in doc.groups[0].blocks], ["A"])

    def test_docx_only_hidden_or_deleted(self) -> None:
        body = w_p(w_r("secret", rpr="<w:vanish/>")) + w_p("<w:del w:id=\"1\"><w:r><w:delText>x</w:delText></w:r></w:del>")
        path = self._write("empty.docx", make_docx(body))
        with self.assertRaises(reader.DocumentError):
            reader.read_document(path)

    def test_docx_text_box_paragraph_not_duplicated(self) -> None:
        body = w_p(
            w_r("Main "),
            "<w:r><w:txbxContent>" + w_p(w_r("Box text")) + "</w:txbxContent></w:r>",
        )
        path = self._write("textbox.docx", make_docx(body))
        doc = reader.read_document(path)
        self.assertEqual([b.text for b in doc.groups[0].blocks], ["Main", "Box text"])


class ReaderEpubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def test_spine_order_inline_text_and_exclusions(self) -> None:
        ch1 = xhtml(
            "<h1>Chapter One</h1>"
            '<p id="p1">Hello <em>world</em>, <a href="https://example.com/x">link</a> &amp; <b>bold</b>.<span hidden="hidden">hidden span</span></p>'
            '<p style="display: none">hidden style</p><p aria-hidden="true">aria hidden</p>'
            '<div style="visibility:hidden"><p>hidden visible</p></div>'
            "<script>var x = 1;</script><style>p{color:red}</style>"
            '<p>Parent <span class="x"><p>Child</p></span> tail</p>'
            '<p>After child</p>'
            "<nav><p>Contents</p></nav>"
            "",
            "Ch1 Title",
        )
        ch2 = xhtml("<p>Second chapter text.</p><p>Another paragraph.</p>")
        data = make_epub([("ch1.xhtml", ch1), ("ch2.xhtml", ch2)])
        path = self._write("book.epub", data)
        doc = reader.read_document(path)
        self.assertEqual(doc.kind, "epub")
        # 第 2 章没有标题元素：用“第 N 节”作为章节标题
        self.assertEqual([g.title for g in doc.groups], ["Chapter One", "第 2 节"])
        t1 = [b.text for b in doc.groups[0].blocks]
        # 父段与子段各出现一次，不重复；隐藏/脚本/样式/nav 排除
        self.assertEqual(t1[0], "Chapter One")
        self.assertIn("Hello world, link & bold.", t1[1])
        self.assertTrue(any(t.startswith("Parent") for t in t1))
        self.assertIn("Child", t1)
        self.assertIn("After child", t1)
        self.assertEqual(sum(1 for t in t1 if t == "Child"), 1)
        self.assertEqual([b.text for b in doc.groups[1].blocks], ["Second chapter text.", "Another paragraph."])

    def test_external_resources_not_loaded(self) -> None:
        # 外部图片/样式引用：只读 spine 中的 XHTML，不访问任何外部资源
        ch = xhtml('<link rel="stylesheet" href="https://example.com/a.css"/><p><img src="https://example.com/a.png" alt="x"/>Text</p>')
        path = self._write("ext.epub", make_epub([("a.xhtml", ch)]))
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not fetch")):
            doc = reader.read_document(path)
        self.assertEqual(doc.groups[0].blocks[0].text, "Text")

    def test_xhtml_declarations_without_external_reads(self) -> None:
        for prefix in ('<!DOCTYPE html>', '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">'):
            ch = prefix + '<html><body><p>The <b>sample</b> size.</p></body></html>'
            path = self._write('doctype.epub', make_epub([('a.xhtml', ch)]))
            doc = reader.read_document(path)
            self.assertEqual([b.text for b in doc.groups[0].blocks], ['The sample size.'])


class ReaderZipSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def test_zip_bomb_docx_rejected(self) -> None:
        data = make_docx(w_p(w_r('A' * 1024)))
        path = self._write('large.docx', data)
        with zipfile.ZipFile(path) as zf, self.assertRaises(reader.CorruptError):
            reader._read_zip_entry(zf, reader._Budget(), 'word/document.xml', limit=512)

    def test_xml_entity_expansion_rejected(self) -> None:
        ch = (
            '<?xml version="1.0"?><!DOCTYPE html [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>&b;</p></body></html>'
        )
        path = self._write("xxe.epub", make_epub([("a.xhtml", ch)]))
        with self.assertRaises(reader.CorruptError):
            reader.read_document(path)

    def test_xml_deep_nesting_rejected(self) -> None:
        depth = reader.MAX_XML_DEPTH + 5
        ch = xhtml("<div>" * depth + "<p>x</p>" + "</div>" * depth)
        path = self._write("deep.epub", make_epub([("a.xhtml", ch)]))
        with self.assertRaises(reader.CorruptError):
            reader.read_document(path)

    def test_corrupt_zip(self) -> None:
        path = self._write("bad.docx", b"PK\x03\x04garbage-not-a-zip")
        with self.assertRaises(reader.CorruptError):
            reader.read_document(path)

    def test_truncated_epub_chapter(self) -> None:
        data = make_epub([("a.xhtml", xhtml("<p>a</p>"))])
        # 把章节内容截断（先写正常包，再改坏 OEBPS/text/a.xhtml 的压缩数据区较复杂，这里直接改坏文件尾部）
        path = self._write("trunc.epub", data[: len(data) // 2])
        with self.assertRaises(reader.CorruptError):
            reader.read_document(path)


class ReaderInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_missing_and_directory(self) -> None:
        with self.assertRaises(reader.InputError):
            reader.read_document(self.tmp / "nope.pdf")
        with self.assertRaises(reader.InputError):
            reader.read_document(self.tmp)

    def test_unsupported(self) -> None:
        p = self.tmp / "note.txt"
        p.write_text("hello", encoding="utf-8")
        with self.assertRaises(reader.UnsupportedError):
            reader.read_document(p)
        p2 = self.tmp / "old.doc"
        p2.write_bytes(b"\xd0\xcf\x11\xe0")
        with self.assertRaises(reader.UnsupportedError):
            reader.read_document(p2)

    def test_fake_pdf_rejected(self) -> None:
        p = self.tmp / "fake.pdf"
        p.write_bytes(b"not a pdf")
        with self.assertRaises(reader.CorruptError):
            reader.read_document(p)

    def test_bad_extension_content(self) -> None:
        p = self.tmp / "x.docx"
        p.write_bytes(b"not zip")
        with self.assertRaises(reader.CorruptError):
            reader.read_document(p)


class ReaderPdfTests(unittest.TestCase):
    """PDF 分支用假 pypdf 模块测试（真实 pypdf 由验收环境安装）。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _pdf(self) -> Path:
        p = self.tmp / "doc.pdf"
        p.write_bytes(b"%PDF-1.4\n%fake for unit test\n")
        return p

    def test_pages_notes_and_no_text(self) -> None:
        fake = _FakePypdf
        fake.PdfReader.pages = ["Hello PDF\nsecond line\n\nSecond paragraph", "", "Another page"]
        fake.PdfReader.encrypted = False
        with mock.patch.dict(sys.modules, {"pypdf": fake}):
            doc = reader.read_document(self._pdf())
        self.assertEqual(doc.kind, "pdf")
        self.assertEqual([g.title for g in doc.groups], ["第 1 页", "第 2 页", "第 3 页"])
        self.assertEqual([b.text for b in doc.groups[0].blocks], ["Hello PDF second line", "Second paragraph"])
        self.assertEqual(doc.groups[1].blocks[0].kind, "note")
        self.assertIn("没有可提取的文本", doc.groups[1].blocks[0].text)

        fake.PdfReader.pages = ["", "   "]
        with mock.patch.dict(sys.modules, {"pypdf": fake}):
            doc = reader.read_document(self._pdf())
        self.assertFalse(doc.has_text())
        self.assertIn("没有可提取的文本层", doc.groups[0].blocks[0].text)

    def test_encrypted_and_corrupt(self) -> None:
        fake = _FakePypdf
        fake.PdfReader.pages = ["x"]
        fake.PdfReader.encrypted = True
        with mock.patch.dict(sys.modules, {"pypdf": fake}):
            with self.assertRaises(reader.EncryptedError):
                reader.read_document(self._pdf())

        class BoomPypdf:
            class PdfReader:
                def __init__(self, path):
                    raise ValueError("Invalid PDF header")

        with mock.patch.dict(sys.modules, {"pypdf": BoomPypdf}):
            with self.assertRaises(reader.CorruptError):
                reader.read_document(self._pdf())
        fake.PdfReader.encrypted = False

    def test_missing_pypdf_message(self) -> None:
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(reader.MissingDependencyError):
                reader.read_document(self._pdf())


# ---------------------------------------------------------------- 语言、切分、渲染


class TextProcessingTests(unittest.TestCase):
    def test_detect_lang(self) -> None:
        self.assertEqual(translate.detect_lang("Hello world."), "en")
        self.assertEqual(translate.detect_lang("こんにちは、世界。"), "ja")
        self.assertEqual(translate.detect_lang("中华人民共和国"), "zh")
        self.assertEqual(translate.detect_lang("12345"), "none")
        self.assertEqual(translate.detect_lang("2024-01-01 12:00"), "none")
        self.assertEqual(translate.detect_lang("東京の天気"), "ja")  # 含假名即日文
        self.assertEqual(translate.detect_lang("東京の天気です。"), "ja")
        self.assertEqual(translate.detect_lang("東京"), "zh")  # 仅汉字：按中文保留

    def test_split_lossless_and_limited(self) -> None:
        text = " ".join(f"Sentence number {i} is here." for i in range(200))
        segs = translate.split_segments(text, 200)
        self.assertEqual("".join(segs), text)
        self.assertTrue(all(len(s) <= 200 for s in segs))
        jp = "これは長い文章です。" * 100
        segs = translate.split_segments(jp, 50)
        self.assertEqual("".join(segs), jp)
        self.assertTrue(all(len(s) <= 50 for s in segs))
        long_word = "x" * 1000
        segs = translate.split_segments(long_word, 300)
        self.assertEqual("".join(segs), long_word)
        self.assertTrue(all(len(s) <= 300 for s in segs))
        self.assertEqual(translate.split_segments("short", 10), ["short"])

    def test_escape_no_script_no_external(self) -> None:
        groups = (
            reader.BlockGroup("第 1 页", (reader.Block("p", '<script>alert(1)</script> & "quote" 中文'),)),
            reader.BlockGroup("第 2 页", (reader.Block("note", "本页<无>文本"),)),
        )
        doc = reader.Document("pdf", groups)
        sections, todo, kept = translate.plan_document(doc, "en")
        for section in sections:
            for para in section.paragraphs:
                for i, seg in enumerate(para.segments):
                    if seg.lang:
                        para.translations[i] = "译文 <b>x</b>"
        stats = {"kind": "pdf", "total": 1, "todo": len(todo), "translated": 1, "kept": kept, "notes": 1, "date": "2026-01-01", "service": None}
        page = translate.render_html(doc, "a<b>.pdf", sections, source="auto", stats=stats)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script", page)
        self.assertIn("<title>a&lt;b&gt;.pdf · 简体中文双语</title>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        self.assertNotIn("http://", page)
        self.assertIn("Content-Security-Policy", page)
        self.assertNotIn(" src=", page)
        self.assertNotIn("https://", page)
        self.assertNotIn("<link", page)
        self.assertNotIn("url(", page)
        self.assertIn("本页&lt;无&gt;文本", page)
        self.assertIn('charset="utf-8"', page)
        self.assertIn("prefers-color-scheme", page)
        self.assertIn("@media print", page)
        self.assertIn("@media (min-width:820px)", page)


# ---------------------------------------------------------------- 端到端（模拟服务）


class EndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.logs: list[str] = []
        self.log = lambda *a, **k: self.logs.append(" ".join(str(x) for x in a))

    def _docx(self, name: str = "sample.docx") -> Path:
        body = (
            w_p(w_r("Hello world. This is an English paragraph."))
            + w_p(w_r("こんにちは世界。これは日本語の段落です。"))
            + w_p(w_r("已经包含中文的段落。"))
            + w_p(w_r("12345"))
        )
        p = self.tmp / name
        p.write_bytes(make_docx(body))
        return p

    def test_full_pipeline_auto_and_output(self) -> None:
        src = self._docx()
        original = src.read_bytes()
        with MockService() as svc:
            out = translate.default_out_path(src)
            self.assertEqual(out.name, "sample.双语.html")
            stats = translate.run(str(src), "auto", out, svc.port, log=self.log)
            # 顺序：先 health，再逐段 POST
            self.assertEqual(svc.requests[0], ("GET", "/health", None))
            posts = [r for r in svc.requests if r[0] == "POST"]
            self.assertEqual(len(posts), 2)  # 英文与日文段各 1 个片段；中文与纯数字保留
            self.assertEqual(posts[0][2]["source"], "en")
            self.assertEqual(posts[1][2]["source"], "ja")
            for _, path, body in posts:
                self.assertEqual(path, "/v1/translate")
                self.assertEqual(body["target"], "zh-CN")
                self.assertEqual(body["revision"], "rev-1")
            self.assertEqual(stats["translated"], 2)
            self.assertEqual(stats["kept"], 2)
        self.assertEqual(src.read_bytes(), original)
        page = out.read_text(encoding="utf-8")
        self.assertIn("Hello world. This is an English paragraph.", page)
        self.assertIn("こんにちは世界。これは日本語の段落です。", page)
        self.assertIn("已经包含中文的段落。", page)
        self.assertIn("12345", page)
        for _, _, body in posts:
            self.assertIn("译", page)
        self.assertEqual(page.count('class="dst" lang="zh-CN"'), 2)
        # 控制台进度不含正文
        for line in self.logs:
            self.assertNotIn("Hello", line)
            self.assertNotIn("こんにちは", line)
        # 不留下临时文件
        self.assertCountEqual([p.name for p in self.tmp.iterdir()], ["sample.docx", "sample.双语.html"])

    def test_epub_end_to_end(self) -> None:
        ch1 = xhtml("<h1>Chapter One</h1><p>Hello world.</p><p>こんにちは世界。</p><p>中文段落</p>")
        ch2 = xhtml("<h2>Second Chapter</h2><p><span>Styled</span> text here.</p>")
        src = self.tmp / "book.epub"
        src.write_bytes(make_epub([("a.xhtml", ch1), ("b.xhtml", ch2)]))
        out = self.tmp / "book.双语.html"
        with MockService() as svc:
            stats = translate.run(str(src), "auto", out, svc.port, log=self.log)
            posts = [r for r in svc.requests if r[0] == "POST"]
            # 第 1 节：标题 "Chapter One"、英文段、日文段（中文段保留）；第 2 节：标题与正文 = 2 个英文片段
            self.assertEqual([p[2]["source"] for p in posts], ["en", "en", "ja", "en", "en"])
        page = out.read_text(encoding="utf-8")
        self.assertIn("Chapter One", page)
        self.assertIn("Second Chapter", page)
        self.assertIn("中文段落", page)
        self.assertEqual(stats["translated"], 5)
        self.assertEqual(page.count('<section>'), 2)

    def test_pdf_end_to_end_with_pages(self) -> None:
        fake = _FakePypdf
        fake.PdfReader.pages = ["Page one text.", "", "ページの文章。"]
        fake.PdfReader.encrypted = False
        src = self.tmp / "doc.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        out = translate.default_out_path(src)
        with mock.patch.dict(sys.modules, {"pypdf": fake}), MockService() as svc:
            stats = translate.run(str(src), "auto", out, svc.port, log=self.log)
        page = out.read_text(encoding="utf-8")
        self.assertIn("第 1 页", page)
        self.assertIn("第 2 页", page)
        self.assertIn("第 3 页", page)
        self.assertIn("本页没有可提取的文本", page)
        self.assertIn("Page one text.", page)
        self.assertIn("ページの文章。", page)
        self.assertEqual(stats["translated"], 2)

    def test_long_paragraph_split_and_reassembled(self) -> None:
        sentences = " ".join(f"Sentence {i} of a lengthy paragraph." for i in range(40))
        src = self.tmp / "long.docx"
        src.write_bytes(make_docx(w_p(w_r(sentences))))
        out = self.tmp / "long.html"
        with MockService(translation="中文译文。") as svc:
            translate.run(str(src), "auto", out, svc.port, log=self.log)
            posts = [r for r in svc.requests if r[0] == "POST"]
        self.assertGreater(len(posts), 1)
        self.assertTrue(all(len(p[2]["text"]) <= translate.CHUNK_LIMIT for p in posts))
        self.assertEqual("".join(p[2]["text"] for p in posts), sentences)
        page = out.read_text(encoding="utf-8")
        self.assertEqual(page.count('<p class="src" lang="en">'), len(posts))
        self.assertEqual(page.count("中文译文。"), len(posts))

    def test_unicode_output_name(self) -> None:
        src = self.tmp / "名 字(1).docx"
        src.write_bytes(make_docx(w_p(w_r("Hello."))))
        out = translate.default_out_path(src)
        self.assertEqual(out.name, "名 字(1).双语.html")
        with MockService() as svc:
            translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertTrue(out.exists())

    def test_run_with_broken_epub_leaves_nothing(self) -> None:
        src = self.tmp / "bad.epub"
        src.write_bytes(b"PK\x03\x04broken")
        out = self.tmp / "bad.html"
        with self.assertRaises(translate.TranslateError) as ctx:
            translate.run(str(src), "auto", out, 1, log=self.log)
        self.assertIn("损坏", str(ctx.exception))
        self.assertFalse(out.exists())

    def test_failed_write_cleans_up(self) -> None:
        out = self.tmp / "w.html"
        with MockService() as svc, mock.patch.object(translate.os, "fsync", side_effect=OSError(28, "disk full")):
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(self._docx()), "auto", out, svc.port, log=self.log)
        self.assertIn("disk full", str(ctx.exception))
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["sample.docx"])

    def test_source_en_forces_english(self) -> None:
        src = self._docx()
        src.write_bytes(make_docx(w_p(w_r("こんにちは世界。"))))
        with MockService() as svc:
            out = self.tmp / "forced.html"
            translate.run(str(src), "en", out, svc.port, log=self.log)
            posts = [r for r in svc.requests if r[0] == "POST"]
            self.assertEqual(posts[0][2]["source"], "en")

    def test_no_todo_needs_no_service(self) -> None:
        src = self.tmp / "zh.docx"
        src.write_bytes(make_docx(w_p(w_r("只有中文。")) + w_p(w_r("98765"))))
        out = self.tmp / "zh.html"
        stats = translate.run(str(src), "auto", out, 1, log=self.log)  # 端口 1 无服务：不应尝试连接
        self.assertEqual(stats["translated"], 0)
        self.assertTrue(out.exists())

    def test_no_chinese_script_scanned_pdf_html(self) -> None:
        fake = _FakePypdf
        fake.PdfReader.pages = ["", ""]
        fake.PdfReader.encrypted = False
        src = self.tmp / "scan.pdf"
        src.write_bytes(b"%PDF-1.4\n")
        with mock.patch.dict(sys.modules, {"pypdf": fake}):
            out = self.tmp / "scan.html"
            translate.run(str(src), "auto", out, 1, log=self.log)
        page = out.read_text(encoding="utf-8")
        self.assertIn("没有可提取的文本层", page)
        self.assertIn("可能的扫描件".replace("可能的", "可能是"), page.replace("可能只是", "可能是"))

    def test_existing_output_never_overwritten(self) -> None:
        src = self._docx()
        out = translate.default_out_path(src)
        out.write_text("PRE-EXISTING", encoding="utf-8")
        with MockService() as svc:
            with self.assertRaises(translate.TranslateError):
                translate.run(str(src), "auto", out, svc.port, log=self.log)
            self.assertEqual(svc.requests, [])  # 开始前就拒绝，不调用服务
        self.assertEqual(out.read_text(encoding="utf-8"), "PRE-EXISTING")

    def test_output_same_as_input_rejected(self) -> None:
        src = self._docx()
        with self.assertRaises(translate.TranslateError):
            translate.run(str(src), "auto", src, 1, log=self.log)

    def test_missing_server(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with mock.patch.object(translate, "TIMEOUT", 2.0):
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, 1, log=self.log)
        self.assertIn("127.0.0.1:1", str(ctx.exception))
        self.assertFalse(out.exists())
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["sample.docx"])

    def test_http_500_midway_leaves_nothing(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with MockService(fail_at=2, fail_status=500) as svc:
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertIn("500", str(ctx.exception))
        self.assertIn("重试", str(ctx.exception))
        self.assertFalse(out.exists())
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["sample.docx"])
        # 第 2 次 POST 失败后不应再发第 3 次（这里只有 2 个片段，确认只发了 2 次）
        self.assertEqual(sum(1 for r in svc.requests if r[0] == "POST"), 2)

    def test_409_midway_aborts_immediately(self) -> None:
        src = self.tmp / "multi.docx"
        src.write_bytes(make_docx("".join(w_p(w_r(f"Paragraph {i}.")) for i in range(4))))
        out = self.tmp / "o.html"
        with MockService(fail_at=2, fail_status=409) as svc:
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertIn("409", str(ctx.exception))
        self.assertIn("重试", str(ctx.exception))
        self.assertEqual(sum(1 for r in svc.requests if r[0] == "POST"), 2)
        self.assertFalse(out.exists())

    def test_revision_mismatch_aborts(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with MockService(bad_revision=True) as svc:
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertIn("版本", str(ctx.exception))
        self.assertFalse(out.exists())

    def test_backend_not_real_aborts(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with MockService(backend="fake") as svc:
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertIn("backend", str(ctx.exception))
        self.assertFalse(out.exists())

    def test_empty_translation_aborts(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with MockService(empty=True) as svc:
            with self.assertRaises(translate.TranslateError):
                translate.run(str(src), "auto", out, svc.port, log=self.log)
        self.assertFalse(out.exists())

    def test_health_malformed(self) -> None:
        src = self._docx()
        with MockService(health={"status": "ok"}) as svc:
            with self.assertRaises(translate.TranslateError):
                translate.run(str(src), "auto", self.tmp / "o.html", svc.port, log=self.log)

    def test_timeout_aborts(self) -> None:
        src = self._docx()
        out = self.tmp / "o.html"
        with MockService(delay=1.5) as svc:
            with self.assertRaises(translate.TranslateError) as ctx:
                translate.run(str(src), "auto", out, svc.port, log=self.log, timeout=0.4)
        self.assertIn("超时", str(ctx.exception))
        self.assertFalse(out.exists())

    def test_cancel_leaves_nothing(self) -> None:
        src = self.tmp / "multi.docx"
        src.write_bytes(make_docx("".join(w_p(w_r(f"Paragraph {i}.")) for i in range(3))))
        out = self.tmp / "o.html"
        cancel = threading.Event()

        orig = translate.Progress.__call__

        def trigger(self_prog, done, total):
            orig(self_prog, done, total)
            cancel.set()

        with MockService() as svc:
            with mock.patch.object(translate.Progress, "__call__", trigger):
                with self.assertRaises(translate.Cancelled):
                    translate.run(str(src), "auto", out, svc.port, log=self.log, cancel=cancel)
        self.assertFalse(out.exists())
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["multi.docx"])

    def test_concurrent_commit_no_overwrite(self) -> None:
        out = self.tmp / "race.html"
        results: list[object] = []
        barrier = threading.Barrier(4)

        def worker(n: int) -> None:
            barrier.wait()
            try:
                translate.write_no_overwrite(out, f"content-{n}".encode())
                results.append(n)
            except FileExistsError:
                results.append("exists")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("exists"), 3)
        self.assertEqual(len([r for r in results if r != "exists"]), 1)
        self.assertTrue(out.read_bytes().startswith(b"content-"))
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["race.html"])

    def test_write_no_overwrite_keeps_existing(self) -> None:
        out = self.tmp / "exists.html"
        out.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            translate.write_no_overwrite(out, b"new")
        self.assertEqual(out.read_bytes(), b"old")
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["exists.html"])


# ---------------------------------------------------------------- 命令行


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.logs: list[str] = []
        self.log = lambda *a, **k: self.logs.append(" ".join(str(x) for x in a))

    def test_parser_defaults(self) -> None:
        args = translate.build_parser().parse_args(["in.pdf"])
        self.assertEqual((args.input, args.source, args.out, args.port), ("in.pdf", "auto", None, 18761))

    def test_choose_cancel_exits_zero(self) -> None:
        rc = translate.main([], log=self.log, choose=lambda: "")
        self.assertEqual(rc, 0)
        self.assertTrue(any("取消" in line for line in self.logs))

    def test_choose_not_called_with_input(self) -> None:
        def fail_choose():
            raise AssertionError("不应弹出文件选择框")

        rc = translate.main([str(self.tmp / "missing.pdf")], log=self.log, choose=fail_choose)
        self.assertEqual(rc, 1)

    def test_bad_port(self) -> None:
        self.assertEqual(translate.main(["x.pdf", "--port", "0"], log=self.log, choose=lambda: ""), 1)

    def test_cli_success_with_mock(self) -> None:
        src = self.tmp / "cli.docx"
        src.write_bytes(make_docx(w_p(w_r("Hello CLI."))))
        with MockService() as svc:
            rc = translate.main([str(src), "--port", str(svc.port)], log=self.log, choose=lambda: "")
        self.assertEqual(rc, 0)
        out = translate.default_out_path(src)
        self.assertTrue(out.exists())
        self.assertIn("译", out.read_text(encoding="utf-8"))

    def test_cli_out_path(self) -> None:
        src = self.tmp / "cli2.docx"
        src.write_bytes(make_docx(w_p(w_r("Hello CLI."))))
        custom = self.tmp / "custom.html"
        with MockService() as svc:
            rc = translate.main([str(src), "--out", str(custom), "--port", str(svc.port)], log=self.log, choose=lambda: "")
        self.assertEqual(rc, 0)
        self.assertTrue(custom.exists())
        self.assertFalse(translate.default_out_path(src).exists())


class FidelityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pairead-fid-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.logs: list[str] = []
        self.log = lambda *a, **k: self.logs.append(" ".join(str(x) for x in a))

    def test_glossary_terms_are_applied(self) -> None:
        src = self.tmp / "term.docx"
        src.write_bytes(make_docx(w_p(w_r("The cache stores one translation."))))
        out = self.tmp / "term.html"
        with MockService(translation="缓存保存一条译文。") as svc:
            svc.glossary_payload = {"text": "cache = 高速缓存", "count": 1}
            translate.run(str(src), "en", out, svc.port, log=self.log)
            posts = [r for r in svc.requests if r[0] == "POST"]
        self.assertTrue(posts)
        self.assertNotIn("cache", posts[0][2]["text"].lower())
        page = out.read_text(encoding="utf-8")
        self.assertIn("高速缓存", page)

    def test_identifier_is_restored(self) -> None:
        src = self.tmp / "id.docx"
        src.write_bytes(make_docx(w_p(w_r("Set APP_TIMEOUT_MS before retrying the request."))))
        out = self.tmp / "id.html"
        with MockService(translation="请在重试请求前设置占位。") as svc:
            translate.run(str(src), "en", out, svc.port, log=self.log)
            posts = [r for r in svc.requests if r[0] == "POST"]
        self.assertTrue(posts)
        self.assertNotIn("APP_TIMEOUT_MS", posts[0][2]["text"])
        page = out.read_text(encoding="utf-8")
        self.assertIn("APP_TIMEOUT_MS", page)

    def test_missing_numbers_keep_source(self) -> None:
        src = self.tmp / "num.docx"
        src.write_bytes(make_docx(w_p(w_r("Keep exactly 318 of 350 recordings."))))
        out = self.tmp / "num.html"
        with MockService(translation="保留大部分录音。") as svc:
            # Force the mock to drop numbers by replacing the echo helper path:
            # custom translation still gets numbers appended by MockService, so
            # patch numbers_preserved to simulate a stubborn miss after retry.
            with mock.patch.object(translate.fidelity, "numbers_preserved", return_value=False):
                translate.run(str(src), "en", out, svc.port, log=self.log)
        page = out.read_text(encoding="utf-8")
        self.assertIn("Keep exactly 318 of 350 recordings.", page)
        self.assertTrue(any("数字未能核对" in line for line in self.logs))

    def test_repeated_negative_and_extra_numbers_keep_source(self) -> None:
        cases = [
            ("repeat.docx", "There were 10 men and 10 women.", "参与者中有10名男性和女性。"),
            ("neg.docx", "The temperature was -5 degrees.", "气温为5度。"),
            ("extra.docx", "There were 23 responses.", "有23份答复和300个样本。"),
        ]
        for name, source, bad in cases:
            src = self.tmp / name
            src.write_bytes(make_docx(w_p(w_r(source))))
            out = self.tmp / (name + ".html")
            with MockService(translation=bad, echo_numbers=False) as svc:
                translate.run(str(src), "en", out, svc.port, log=self.log)
            page = out.read_text(encoding="utf-8")
            self.assertIn(source, page)
            self.assertNotIn(bad, page)

    def test_identifier_marker_collision_terminates(self) -> None:
        import fidelity
        text = "Version 1.2 uses ⟦PAI_I0⟧ and ⟦PAI_I1⟧."
        protected, tokens = fidelity.protect_identifiers(text)
        self.assertTrue(tokens)
        self.assertNotIn("1.2", protected)
        ok, restored = fidelity.restore_identifiers(protected, tokens)
        self.assertTrue(ok)
        self.assertEqual(restored, text)

    def test_glossary_restore_failure_keeps_source(self) -> None:
        src = self.tmp / "miss.docx"
        src.write_bytes(make_docx(w_p(w_r("The cache is empty."))))
        out = self.tmp / "miss.html"
        with MockService(translation="缓存为空。") as svc:
            svc.glossary_payload = {"text": "cache = 高速缓存", "count": 1}
            with mock.patch.object(translate.fidelity, "restore_segment", return_value=(False, "The cache is empty.", "术语占位符未能还原")):
                translate.run(str(src), "en", out, svc.port, log=self.log)
        page = out.read_text(encoding="utf-8")
        self.assertIn("The cache is empty.", page)
        self.assertTrue(any("术语占位符未能还原" in line for line in self.logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)

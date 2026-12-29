"""把本地非扫描文档（PDF / DOCX / EPUB）解析为逐段文本块。

只依赖 Python 3.12 标准库；PDF 需要 pypdf（延迟导入）。
EPUB/DOCX 以流方式读取压缩包内容，不解压到磁盘；解压量与 XML 都有上限。
"""
from __future__ import annotations

import os
import posixpath
import re
import stat
import sys
import urllib.parse
import warnings
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat

# ---------------------------------------------------------------- 对外数据与异常


@dataclass(frozen=True)
class Block:
    """一个段落（kind="p"）或一条提示（kind="note"）。"""

    kind: str
    text: str


@dataclass(frozen=True)
class BlockGroup:
    """一页（PDF）或一节（EPUB）；DOCX 只有一组，title 为 None。"""

    title: str | None
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Document:
    kind: str  # pdf / docx / epub
    groups: tuple[BlockGroup, ...]

    def has_text(self) -> bool:
        return any(b.kind == "p" for g in self.groups for b in g.blocks)


class DocumentError(Exception):
    """带简明中文说明的文档错误。"""


class InputError(DocumentError):
    """路径无效、无法读取等。"""


class UnsupportedError(DocumentError):
    """扩展名或内容不是受支持的格式。"""


class CorruptError(DocumentError):
    """文件损坏、解压超限或 XML 不合法。"""


class EncryptedError(DocumentError):
    """文件已加密。"""


class MissingDependencyError(DocumentError):
    """缺少可选依赖（pypdf）。"""


SUPPORTED_EXTS = (".pdf", ".docx", ".epub")
MAX_INPUT_BYTES = 512 * 1024 * 1024  # 源文件大小上限
MAX_TOTAL_BYTES = 512 * 1024 * 1024  # 整份文档累计解压上限
MAX_MEMBER_BYTES = 128 * 1024 * 1024  # 单个条目解压后上限
MAX_MEMBER_RATIO = 200  # 单条目解压量相对压缩大小的上限（防伪造大小和重叠条目）
MAX_XML_DEPTH = 256
MAX_XML_NODES = 2_000_000
MAX_ZIP_ENTRIES = 50_000
MAX_PDF_STREAM_BYTES = 64 * 1024 * 1024  # 单页内容流解压上限
MAX_PDF_PAGES = 50_000

# ---------------------------------------------------------------- 入口


def read_document(path: str | os.PathLike[str]) -> Document:
    """读取文档，按内容与扩展名识别 PDF / DOCX / EPUB。"""
    # 不用 Path.exists()：它会吞掉 Windows 的非法字符、保留名等错误。
    try:
        st = os.stat(path)
    except OSError as exc:
        raise InputError(f"无法访问输入文件（{exc.strerror or exc}）：{path}") from None
    if not stat.S_ISREG(st.st_mode):
        raise InputError(f"输入路径不是普通文件：{path}")
    if st.st_size > MAX_INPUT_BYTES:
        raise InputError(
            f"文件过大（{st.st_size // 1048576} MB），超过上限 {MAX_INPUT_BYTES // 1048576} MB"
        )
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError as exc:
        raise InputError(f"无法读取输入文件（{exc.strerror or exc}）") from None

    name = Path(path).name
    ext = Path(path).suffix.lower()
    if ext in (".doc", ".xls", ".ppt", ".rtf", ".odt", ".odp", ".ods"):
        raise UnsupportedError(
            f"不支持旧版或其它办公格式（{ext}），请另存为 PDF、DOCX 或 EPUB：{name}"
        )
    if _looks_like_zip(head):
        if ext not in (".docx", ".epub"):
            raise UnsupportedError(f"不支持的文件类型（压缩包），仅支持 PDF、DOCX、EPUB：{name}")
        try:
            with zipfile.ZipFile(path) as zf:
                return _read_zip_document(zf, ext)
        except zipfile.BadZipFile:
            raise CorruptError(f"压缩包已损坏：{name}") from None
        except OSError as exc:
            raise InputError(f"无法读取输入文件（{exc.strerror or exc}）") from None
    if b"%PDF-" in head:
        return _read_pdf(path)
    if ext not in SUPPORTED_EXTS:
        raise UnsupportedError(f"不支持的文件类型，仅支持 PDF、DOCX、EPUB：{name}")
    raise CorruptError(f"{ext[1:].upper()} 文件已损坏或不是有效的 {ext[1:].upper()} 文档：{name}")


def _looks_like_zip(head: bytes) -> bool:
    return head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))


# ---------------------------------------------------------------- 受限制的 ZIP / XML


class _Budget:
    """整份文档累计解压字节上限。"""

    def __init__(self, total: int = MAX_TOTAL_BYTES) -> None:
        self.total = total
        self.used = 0

    def charge(self, n: int) -> None:
        self.used += n
        if self.used > self.total:
            raise CorruptError(
                f"文档解压后的数据超过上限（{self.total // 1048576} MB），已停止读取"
            )


def _zip_refusal(name: str, info: zipfile.ZipInfo) -> str | None:
    if info.flag_bits & 0x1:
        return "压缩包已加密"
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return f"使用了不支持的压缩方式（{info.compress_type}）"
    if name.startswith("/") or "\\" in name or ":" in name:
        return "压缩包内含非法路径"
    if any(part == ".." for part in name.split("/")):
        return "压缩包内含非法路径"
    return None


_DEFLATE_ERRORS = (zlib.error, EOFError, OSError, ValueError, zipfile.BadZipFile, RuntimeError)


def _read_zip_entry(
    zf: zipfile.ZipFile,
    budget: _Budget,
    name: str,
    limit: int = MAX_MEMBER_BYTES,
) -> bytes:
    """流式读取一个成员，不解压到磁盘；限制单条目与整份文档的解压量。"""
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise CorruptError(f"压缩包缺少所需成员：{name}") from None
    reason = _zip_refusal(name, info)
    if reason:
        raise CorruptError(f"{name}：{reason}")
    if info.file_size > limit:
        raise CorruptError(f"{name} 解压后过大（{info.file_size / 1048576:.0f} MB），超过上限")
    cap = min(limit, max(info.compress_size * MAX_MEMBER_RATIO, 1024 * 1024))
    parts: list[bytes] = []
    total = 0
    try:
        with zf.open(info) as src:
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                budget.charge(len(chunk))
                if total > cap:
                    raise CorruptError(f"{name} 解压数据异常膨胀（疑似压缩炸弹），已停止读取")
                parts.append(chunk)
    except CorruptError:
        raise
    except (KeyError, NotImplementedError, RuntimeError) as exc:
        raise CorruptError(f"无法读取压缩包成员 {name}（{exc}）") from None
    except _DEFLATE_ERRORS:
        raise CorruptError(f"{name} 解压失败，压缩包可能已损坏") from None
    if total != info.file_size:
        raise CorruptError(f"{name} 的实际大小与压缩包记录不一致")
    return b"".join(parts)


def _parse_xml(data: bytes, what: str) -> Element:
    """保留本地标签名，限制树大小。允许普通 XHTML 文档类型，拒绝实体声明。"""
    parser = expat.ParserCreate()
    parser.buffer_text = True
    tree = TreeBuilder()
    depth = 0
    count = 0

    def local(name: str) -> str:
        return name.rsplit(':', 1)[-1]

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, count
        depth += 1
        count += 1
        if count > MAX_XML_NODES:
            raise CorruptError(f"{what} 节点过多，已停止解析")
        if depth > MAX_XML_DEPTH:
            raise CorruptError(f"{what} 嵌套过深，已停止解析")
        tree.start(local(name), {local(k): v for k, v in attrs.items() if not k.startswith('xmlns')})

    def end(name: str) -> None:
        nonlocal depth
        tree.end(local(name))
        depth -= 1

    def refuse(*_args: object) -> None:
        raise CorruptError(f"{what} 含不支持的 DTD 或实体声明")

    def doctype(name: str, system_id, public_id, internal: int) -> None:
        if name.lower() != 'html' or internal:
            refuse()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = tree.data
    parser.StartDoctypeDeclHandler = doctype
    parser.ExternalEntityRefHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.UnparsedEntityDeclHandler = refuse
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        raise CorruptError(f"{what} 不是合法的 XML，文件可能已损坏") from None
    return tree.close()


def _clean_text(text: str) -> str:
    """统一空白：换行与连续空白折叠为单个空格。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = text.replace("\u200b", "").replace("\ufeff", "")
    # 控制字符在 HTML 中不合法，去掉
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- 压缩包文档入口


def _read_zip_document(zf: zipfile.ZipFile, ext: str) -> Document:
    try:
        infos = zf.infolist()
    except Exception:
        raise CorruptError("压缩包目录已损坏") from None
    if len(infos) > MAX_ZIP_ENTRIES:
        raise CorruptError(f"压缩包内条目过多（超过 {MAX_ZIP_ENTRIES} 个），已停止读取")
    names = {i.filename for i in infos}
    if ext == ".epub":
        return _read_epub(zf, names)
    if "mimetype" in names:
        raise CorruptError("扩展名与内容不一致：文件内容是 EPUB，但扩展名不是 .epub")
    return _read_docx(zf, names)


# ---------------------------------------------------------------- DOCX


def _docx_flag(props_owner: Element, props_tag: str, flag_tag: str) -> bool:
    """属性容器（w:rPr / w:pPr）中某个开关是否为开。"""
    props = props_owner.find(props_tag)
    if props is None:
        return False
    node = props.find(flag_tag)
    if node is None:
        return False
    return (node.get("val") or "true").lower() not in ("0", "false", "off")


# 这些子树不产生正文：属性、被删除的修订（w:del/moveFrom）、图片/形状、
# 域指令文字、兼容性备选内容。
_DOCX_SKIP = {
    "pPr", "rPr", "sectPr", "tblPr", "tblGrid", "trPr", "tcPr", "sdtPr", "sdtEndPr",
    "tblPrEx", "pict", "object", "drawing", "AlternateContent", "del", "moveFrom",
    "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "commentRangeStart", "commentRangeEnd", "delText", "delInstrText", "instrText",
}


def _docx_styles(zf: zipfile.ZipFile, names: set[str], budget: _Budget) -> dict[str, bool]:
    """返回 样式ID -> 是否隐藏（含 basedOn 继承）。样式表缺失或损坏时按无隐藏样式处理。"""
    if "word/styles.xml" not in names:
        return {}
    try:
        root = _parse_xml(_read_zip_entry(zf, budget, "word/styles.xml"), "word/styles.xml")
    except CorruptError:
        return {}
    based: dict[str, str] = {}
    own: dict[str, bool] = {}
    for style in root.iter("style"):
        sid = style.get("styleId")
        if not sid:
            continue
        based_on = style.find("basedOn")
        based[sid] = (based_on.get("val") or "") if based_on is not None else ""
        own[sid] = _docx_flag(style, "rPr", "vanish")
    result: dict[str, bool] = {}
    for sid in own:
        cur, hidden, steps = sid, False, 0
        while cur and cur in own and steps < 32:
            hidden = hidden or own[cur]
            cur = based.get(cur, "")
            steps += 1
        result[sid] = hidden
    return result


def _docx_inline(node: Element, out: list[str], nested: list[Block], hidden_styles: dict[str, bool]) -> None:
    """收集行内文本；文本框内的段落作为独立段落放进 nested。"""
    for child in node:
        name = child.tag
        if name in _DOCX_SKIP:
            continue
        if name == "p":
            _docx_paragraph(child, nested, hidden_styles)
        elif name == "t":
            out.append(child.text or '')
        elif name == "tab":
            out.append(" ")
        elif name in ("cr", "br"):
            out.append(" ")
        elif name == "noBreakHyphen":
            out.append("\u2011")
        elif name == "r":
            style = child.find('rPr/rStyle')
            if style is not None and hidden_styles.get(style.get('val'), False):
                continue
            if _docx_flag(child, "rPr", "vanish"):
                continue
            _docx_inline(child, out, nested, hidden_styles)
        elif name == "txbxContent":
            _docx_collect(child, nested, hidden_styles)
        else:
            _docx_inline(child, out, nested, hidden_styles)


def _docx_paragraph_hidden(ppr: Element, hidden_styles: dict[str, bool]) -> bool:
    """段落属性级隐藏：w:hidden 为真，或段落样式（含继承）被隐藏。"""
    node = ppr.find("hidden")
    if node is not None and (node.get("val") or "true").lower() not in ("0", "false", "off"):
        return True
    pstyle = ppr.find("pStyle")
    return bool(pstyle is not None and hidden_styles.get(pstyle.get("val", ""), False))


def _docx_paragraph(p: Element, blocks: list[Block], hidden_styles: dict[str, bool]) -> None:
    """主段落成为一个段落；其内嵌的文本框段落按文档顺序排在它后面（避免父子重复）。"""
    ppr = p.find("pPr")
    if ppr is not None and _docx_paragraph_hidden(ppr, hidden_styles):
        return
    out: list[str] = []
    nested: list[Block] = []
    _docx_inline(p, out, nested, hidden_styles)
    text = _clean_text("".join(out))
    if text:
        blocks.append(Block("p", text))
    for block in nested:
        if block.text and block.text != text:
            blocks.append(block)


def _docx_collect(node: Element, blocks: list[Block], hidden_styles: dict[str, bool]) -> None:
    """按文档顺序遍历正文：段落逐段，表格按行、单元格逐段。"""
    for child in node:
        name = child.tag
        if name in _DOCX_SKIP:
            continue
        if name == "p":
            _docx_paragraph(child, blocks, hidden_styles)
        elif name in ("tbl", "tr", "tc", "body", "sdt", "sdtContent", "customXml", "smartTag",
                      "ins", "moveTo", "txbxContent"):
            _docx_collect(child, blocks, hidden_styles)


def _read_docx(zf: zipfile.ZipFile, names: set[str]) -> Document:
    budget = _Budget()
    main = next((n for n in names if n.lower() == "word/document.xml"), None)
    if main is None:
        raise CorruptError("DOCX 缺少主文档 word/document.xml")
    root = _parse_xml(_read_zip_entry(zf, budget, main), "word/document.xml")
    body = root.find("body")
    if body is None:
        raise CorruptError("DOCX 主文档缺少正文主体（body）")
    styles = _docx_styles(zf, names, budget)
    blocks: list[Block] = []
    _docx_collect(body, blocks, styles)
    if not blocks:
        raise DocumentError(
            "DOCX 中没有可读取的可见正文（内容可能只是图片、形状、文本框、隐藏文字或已删除的修订）"
        )
    return Document("docx", (BlockGroup(None, tuple(blocks)),))


# ---------------------------------------------------------------- EPUB

_EPUB_SKIP = {
    "script", "style", "noscript", "template", "head", "title", "meta", "link",
    "svg", "math", "audio", "video", "canvas", "object", "iframe", "embed",
    "nav", "img", "picture", "source", "input", "select", "textarea",
}
_HIDDEN_STYLE_RE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)


def _epub_resolve(base_dir: str, href: str) -> str | None:
    """把 OPF 中的相对 href 解析为包内路径；外链或越界路径返回 None。"""
    href = href.split("#", 1)[0].split("?", 1)[0]
    href = urllib.parse.unquote(href)
    if not href or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href) or href.startswith("/"):
        return None
    parts = [p for p in base_dir.split("/") if p]
    for part in href.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _epub_hidden(node: Element) -> bool:
    if node.get("hidden") is not None or (node.get("aria-hidden") or "").lower() == "true":
        return True
    if (node.get("visibility") or "").lower() in ("hidden", "collapse"):
        return True  # SVG 的 visibility="hidden"
    return bool(_HIDDEN_STYLE_RE.search(node.get("style") or ""))


def _read_epub(zf: zipfile.ZipFile, names: set[str]) -> Document:
    budget = _Budget()
    if "mimetype" in names:
        mime = _read_zip_entry(zf, budget, "mimetype", limit=200).strip()
        if mime != b"application/epub+zip":
            raise UnsupportedError("不是 EPUB 文件：mimetype 不是 application/epub+zip")
    container_name = "META-INF/container.xml"
    if container_name not in names:
        raise CorruptError("EPUB 缺少 META-INF/container.xml")
    container = _parse_xml(_read_zip_entry(zf, budget, container_name), "META-INF/container.xml")
    rootfile = next(
        (n for n in container.iter() if n.tag == "rootfile" and n.get("media-type") == "application/oebps-package+xml"),
        container.find(".//rootfile"),
    )
    opf_path = rootfile.get("full-path") if rootfile is not None else None
    if not opf_path:
        raise CorruptError("container.xml 没有指定 OPF 主文档")
    opf_path = posixpath.normpath(opf_path.lstrip("/"))
    if opf_path not in names:
        raise CorruptError(f"找不到 OPF 主文档：{opf_path}")
    opf = _parse_xml(_read_zip_entry(zf, budget, opf_path), "OPF 主文档")
    opf_dir = posixpath.dirname(opf_path)

    manifest: dict[str, str] = {}
    for item in opf.iter("item"):
        iid, href = item.get("id"), item.get("href")
        if iid and href:
            resolved = _epub_resolve(opf_dir, href)
            if resolved is not None:
                manifest[iid] = resolved

    spine_el = opf.find(".//spine")
    if spine_el is None:
        raise CorruptError("OPF 中缺少 spine（阅读顺序）")
    idrefs = [r.get("idref") or "" for r in spine_el.findall("itemref")]
    if not idrefs:
        raise CorruptError("EPUB 的 spine 为空，没有可读取的章节")

    groups: list[BlockGroup] = []
    for number, idref in enumerate(idrefs, 1):
        href = manifest.get(idref)
        if href is None:
            raise CorruptError(f"EPUB 的 spine 引用了不存在的条目 id：{idref}")
        if href not in names:
            raise CorruptError(f"EPUB 缺少章节文件：{href}")
        chapter = _parse_xml(_read_zip_entry(zf, budget, href), href)
        title, blocks = _epub_chapter(chapter)
        if not blocks:
            blocks = [Block("note", "本节没有可供提取的段落文本。")]
        groups.append(BlockGroup(title or f"第 {number} 节", tuple(blocks)))
    doc = Document("epub", tuple(groups))
    if not doc.has_text():
        return Document("epub", (BlockGroup(None, (Block("note", "此 EPUB 没有可提取的正文文本。"),)),))
    return doc


_EPUB_BLOCK_NAMES = {
    'body', 'div', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'article', 'section',
    'aside', 'main', 'header', 'footer', 'blockquote', 'ul', 'ol', 'dl', 'center',
    'figure', 'address', 'details', 'summary', 'form', 'fieldset', 'p', 'h1',
    'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'td', 'th', 'dt', 'dd', 'pre', 'figcaption',
}


def _epub_chapter(root: Element) -> tuple[str | None, list[Block]]:
    """按排列顺序走一次树，在块边界分段。行内标签前后的文字直接拼接。"""
    body = next((c for c in root if c.tag == 'body'), root)
    blocks: list[Block] = []
    parts: list[str] = []
    title = None

    def flush() -> None:
        text = _clean_text(''.join(parts))
        if text:
            blocks.append(Block('p', text))
        parts.clear()

    def visit(node: Element) -> None:
        nonlocal title
        if node.tag in _EPUB_SKIP or _epub_hidden(node):
            return
        if node.tag in ('br', 'hr'):
            parts.append(' ')
            return
        is_block = node.tag in _EPUB_BLOCK_NAMES
        if is_block:
            flush()
        before = len(blocks)
        parts.append(node.text or '')
        for child in node:
            visit(child)
            parts.append(child.tail or '')
        if is_block:
            flush()
            if title is None and node.tag in ('h1', 'h2', 'h3') and len(blocks) > before:
                title = blocks[before].text[:80]

    visit(body)
    return title, blocks


# ---------------------------------------------------------------- PDF


def _read_pdf(path: str) -> Document:
    # Use the same interpreter as the Windows launchers. The local PDF package
    # is optional for DOCX and EPUB and requires no system site-packages change.
    packages = str(Path(__file__).resolve().with_name('.packages'))
    if packages not in sys.path:
        sys.path.insert(0, packages)
    try:
        import pypdf
    except ImportError:
        raise MissingDependencyError(
            "读取 PDF 需要 pypdf，请按使用说明安装文档依赖"
        ) from None

    try:
        reader = pypdf.PdfReader(path)
    except Exception as exc:
        _pdf_error(exc, "无法打开 PDF")
    try:
        if getattr(reader, "is_encrypted", False):
            try:
                ok = reader.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise EncryptedError("PDF 已加密，暂不支持读取")
        n_pages = len(reader.pages)
    except DocumentError:
        raise
    except Exception as exc:
        _pdf_error(exc, "无法读取 PDF 页面结构")

    if n_pages == 0:
        raise DocumentError("PDF 中没有任何页面")
    if n_pages > MAX_PDF_PAGES:
        raise CorruptError(f"PDF 页数过多（超过 {MAX_PDF_PAGES} 页），已停止读取")

    groups: list[BlockGroup] = []
    any_text = False
    for index in range(n_pages):
        try:
            page = reader.pages[index]
        except Exception as exc:
            _pdf_error(exc, f"第 {index + 1} 页的 PDF 页面无法读取")
        blocks = [Block("note", "本页没有可提取的文本（可能是扫描页或纯图片页）。")]
        try:
            _check_content_size(page.get_contents(), index)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                text = page.extract_text() or ""
            found = _pdf_page_blocks(text)
            if found:
                blocks = found
                any_text = True
        except DocumentError:
            raise
        except Exception:
            blocks = [Block('note', '本页解析失败，请对照原文。')]
        groups.append(BlockGroup(f"第 {index + 1} 页", tuple(blocks)))
    if not any_text:
        return Document(
            "pdf",
            (BlockGroup(None, (Block("note", "此 PDF 没有可提取的文本层，可能是扫描件或纯图片 PDF，暂不支持文字识别。"),)),),
        )
    return Document("pdf", tuple(groups))


def _check_content_size(contents: object, index: int) -> None:
    """检查 pypdf 已解码的内容流大小，过大的页面跳过后续文本提取。"""
    if contents is None:
        return
    items = contents if isinstance(contents, (list, tuple)) else [contents]
    total = 0
    for item in items:
        data = getattr(item, "_data", None)
        if isinstance(data, (bytes, bytearray)):
            total += len(data)
        else:
            total += int(getattr(item, "_stream_size", 0) or 0)
        if total > MAX_PDF_STREAM_BYTES:
            raise CorruptError(
                f"第 {index + 1} 页的内容流解压后超过 {MAX_PDF_STREAM_BYTES // 1048576} MB，已停止读取"
            )


def _pdf_error(exc: BaseException, prefix: str) -> None:
    name = type(exc).__name__
    msg = str(exc) or ""
    low = (name + " " + msg).lower()
    if "password" in low or "decrypt" in low or "encrypt" in low:
        raise EncryptedError(f"{prefix}：PDF 已加密，暂不支持读取") from None
    if "limit" in name.lower():
        raise CorruptError(f"{prefix}：PDF 结构超出安全限制，已停止读取") from None
    if isinstance(exc, OSError):
        raise InputError(f"{prefix}：{msg or exc}") from None
    detail = f"（{msg[:160]}）" if msg else ""
    raise CorruptError(f"{prefix}：文件可能已损坏或不是有效的 PDF{detail}") from None


def _pdf_page_blocks(text: str) -> list[Block]:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    blocks: list[Block] = []
    # pypdf 以空行分隔段落；段内是软换行，合并为空格并处理行尾连字符断词。
    for para in re.split(r"\n[ \t]*\n+", text):
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        if not lines:
            continue
        merged = lines[0]
        for line in lines[1:]:
            if merged.endswith("-") and len(merged) > 1 and merged[-2].isalpha() and line[:1].islower():
                merged = merged[:-1] + line
            else:
                merged = merged + " " + line
        cleaned = _clean_text(merged)
        if cleaned:
            blocks.append(Block("p", cleaned))
    return blocks

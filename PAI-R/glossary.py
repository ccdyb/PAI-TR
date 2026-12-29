"""Local glossary file for managed PAI-R. Stores only user-edited terms."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

MAX_LINES = 200
MAX_CHARS = 20000
MAX_LINE_CHARS = 320
MAX_TERM_CHARS = 100
MAX_TRANSLATION_CHARS = 200

PLACEHOLDER_WRAPPERS = (
    ("[[", "]]"), ("{{", "}}"), ("⟦", "⟧"), ("⟪", "⟫"), ("⟬", "⟭"),
    ("⦃", "⦄"), ("⟮", "⟯"), ("⦗", "⦘"), ("〖", "〗"), ("〔", "〕"), ("【", "】"),
)


class GlossaryError(Exception):
    """Invalid glossary text."""


def default_path(base_dir: str | os.PathLike[str] | None = None) -> Path:
    root = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
    return root / "data" / "glossary.txt"


def normalize_term(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip())


def parse_glossary_text(raw: str) -> dict:
    source = raw.replace("\r\n", "\n").replace("\r", "\n") if isinstance(raw, str) else ""
    if not source.strip():
        return {"text": "", "terms": []}
    if len(source) > MAX_CHARS:
        raise GlossaryError("术语表过长（最多 %d 字符）" % MAX_CHARS)
    terms = []
    seen = {}
    normalized_lines = []
    for index, line in enumerate(source.split("\n"), 1):
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) > MAX_LINE_CHARS:
            raise GlossaryError("第 %d 行过长（最多 %d 字符）" % (index, MAX_LINE_CHARS))
        eq = stripped.find("=")
        if eq < 0:
            raise GlossaryError("第 %d 行格式错误，应为“原词 = 简中译法”" % index)
        original = normalize_term(stripped[:eq])
        translation = stripped[eq + 1 :].strip()
        if not original or not translation:
            raise GlossaryError("第 %d 行格式错误，应为“原词 = 简中译法”" % index)
        if len(original) > MAX_TERM_CHARS:
            raise GlossaryError("第 %d 行原词过长（最多 %d 字符）" % (index, MAX_TERM_CHARS))
        if len(translation) > MAX_TRANSLATION_CHARS:
            raise GlossaryError("第 %d 行译法过长（最多 %d 字符）" % (index, MAX_TRANSLATION_CHARS))
        key = original.lower()
        if key in seen:
            raise GlossaryError("第 %d 行原词重复：%s（首次出现在第 %d 行）" % (index, original, seen[key]))
        seen[key] = index
        terms.append({"original": original, "translation": translation, "key": key})
        normalized_lines.append(original + " = " + translation)
        if len(terms) > MAX_LINES:
            raise GlossaryError("术语条目过多（最多 %d 条）" % MAX_LINES)
    return {"text": "\n".join(normalized_lines), "terms": terms}


def load_glossary(path: Path | str) -> dict:
    path = Path(path)
    if not path.is_file():
        return {"text": "", "terms": []}
    raw = path.read_text(encoding="utf-8")
    return parse_glossary_text(raw)


def save_glossary(path: Path | str, raw: str) -> dict:
    path = Path(path)
    parsed = parse_glossary_text(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="glossary-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(parsed["text"])
            if parsed["text"]:
                handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return parsed


def _term_pattern(original: str) -> str:
    parts = [re.escape(part) for part in original.split() if part]
    source = r"\s+".join(parts) if parts else re.escape(original)
    if re.search(r"[A-Za-z0-9_]", original):
        source = r"(?<![A-Za-z0-9_])" + source + r"(?![A-Za-z0-9_])"
    return source


def choose_marker(text: str) -> tuple[str, str]:
    for open_, close in PLACEHOLDER_WRAPPERS:
        if open_ not in text and close not in text:
            return open_, close
    for n in range(1, len(text) + 3):
        open_, close = "⟦" * n + "PAI", "⟧" * n
        if open_ not in text and close not in text:
            return open_, close
    return "\uE000PAI", "\uE001"


def prepare_glossary(text: str, terms: list[dict]) -> dict:
    if not terms:
        return {"changed": False, "text": text, "expected": {}, "token_to_translation": {}, "marker": ("", "")}
    ordered = sorted(terms, key=lambda item: len(item["original"]), reverse=True)
    marker = choose_marker(text)
    entries = []
    by_key = {}
    for index, term in enumerate(ordered):
        token = marker[0] + "PAI_T" + str(index) + marker[1]
        entry = {**term, "token": token}
        entries.append(entry)
        by_key.setdefault(term["key"], entry)
    pattern = re.compile("|".join(_term_pattern(item["original"]) for item in ordered), re.I)
    expected: dict[str, int] = {}
    token_to_translation = {item["token"]: item["translation"] for item in entries}

    def replace_segment(segment: str) -> tuple[bool, str]:
        changed = False
        out = []
        last = 0
        for match in pattern.finditer(segment):
            key = normalize_term(match.group(0)).lower()
            entry = by_key.get(key)
            if entry is None:
                continue
            out.append(segment[last : match.start()])
            out.append(entry["token"])
            expected[entry["token"]] = expected.get(entry["token"], 0) + 1
            last = match.end()
            changed = True
        if not changed:
            return False, segment
        out.append(segment[last:])
        return True, "".join(out)

    changed, prepared = replace_segment(text)
    return {
        "changed": changed,
        "text": prepared if changed else text,
        "expected": expected,
        "token_to_translation": token_to_translation,
        "marker": marker,
    }


def restore_glossary(raw: str, prep: dict) -> tuple[bool, str]:
    if not prep["changed"]:
        return True, raw
    for token, need in prep["expected"].items():
        have = raw.count(token)
        if have != need:
            return False, raw
    marker_re = re.compile(re.escape(prep["marker"][0]) + r"PAI_T\d+" + re.escape(prep["marker"][1]))
    for match in marker_re.finditer(raw):
        if match.group(0) not in prep["expected"]:
            return False, raw
    text = raw
    for token in sorted(prep["expected"], key=len, reverse=True):
        text = text.replace(token, prep["token_to_translation"][token])
    return True, text

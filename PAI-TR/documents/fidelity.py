"""Document-side glossary, identifier protection and number checks."""
from __future__ import annotations

import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

_PAIR = Path(__file__).resolve().parents[2] / "PAI-R"
if str(_PAIR) not in sys.path:
    sys.path.insert(0, str(_PAIR))

import glossary as pair_glossary  # noqa: E402

IDENTIFIER_RE = re.compile(
    r"https?://[^\s<>\"']+"
    r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
    r"|--[A-Za-z][A-Za-z0-9\-]*"
    r"|/[A-Za-z0-9._\-/]+"
    r"|\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b"
    r"|\b(?:[A-Za-z]+-)?\d+\.\d+(?:\.\d+)*[A-Za-z]?\b"
)
NUMBER_RE = re.compile(r"[+\-−]?\d+(?:\.\d+)?")
UNSIGNED_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s+|(?<=[。！？])(?=\S)")


def fetch_terms_from_payload(payload: dict | None) -> list[dict]:
    if not payload or not isinstance(payload.get("text"), str):
        return []
    return pair_glossary.parse_glossary_text(payload["text"])["terms"]


def protect_identifiers(text: str) -> tuple[str, list[tuple[str, str]]]:
    tokens: list[tuple[str, str]] = []
    used = set()
    next_id = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal next_id
        original = match.group(0)
        token = "⟦PAI_I%d⟧" % next_id
        while token in text or token in used:
            next_id += 1
            token = "⟦PAI_I%d⟧" % next_id
        used.add(token)
        tokens.append((token, original))
        next_id += 1
        return token

    return IDENTIFIER_RE.sub(replace, text), tokens


def restore_identifiers(text: str, tokens: list[tuple[str, str]]) -> tuple[bool, str]:
    out = text
    for token, original in tokens:
        if out.count(token) != 1:
            return False, text
        out = out.replace(token, original)
    if any(token in out for token, _original in tokens):
        return False, text
    return True, out


def strip_markers(text: str) -> str:
    return re.sub(r"\S*PAI_[TI]\d+\S*", " ", text)


def _normalized_numbers(text: str) -> str:
    return unicodedata.normalize("NFKC", strip_markers(text)).replace(",", "")


def number_sequence(text: str) -> list[str]:
    return NUMBER_RE.findall(_normalized_numbers(text))


def numbers_preserved(source: str, translation: str) -> bool:
    expected = number_sequence(source)
    if not expected:
        return True
    return Counter(expected) == Counter(number_sequence(translation))


def numbered_parts(text: str) -> dict | None:
    parts = [part for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]
    if len(parts) < 3:
        return None
    ids = []
    for part in parts:
        found = UNSIGNED_NUMBER_RE.findall(part)
        if len(found) != 1 or len(found[0]) > 9:
            return None
        ids.append(found[0])
    for index in range(1, len(ids)):
        if float(ids[index]) != float(ids[index - 1]) + 1:
            return None
    return {"parts": parts, "expected": ids}


def consecutive_ok(source: str, translation: str) -> bool:
    pattern = numbered_parts(source)
    if pattern is None:
        return True
    got = UNSIGNED_NUMBER_RE.findall(_normalized_numbers(translation))
    return got == pattern["expected"]


def prepare_segment(text: str, terms: list[dict]) -> dict:
    protected, identifiers = protect_identifiers(text)
    prep = pair_glossary.prepare_glossary(protected, terms)
    return {
        "source": text,
        "request": prep["text"],
        "glossary": prep,
        "identifiers": identifiers,
    }


def restore_segment(raw: str, prepared: dict) -> tuple[bool, str, str]:
    ok, restored = pair_glossary.restore_glossary(raw, prepared["glossary"])
    if not ok:
        return False, prepared["source"], "术语占位符未能还原"
    ok, restored = restore_identifiers(restored, prepared["identifiers"])
    if not ok:
        return False, prepared["source"], "标识符未能还原"
    return True, restored, ""

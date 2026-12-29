#!/usr/bin/env python3
"""PAI-TR M0 翻译接口基准：直连 http.client，不跟随重定向、不走代理。"""
from __future__ import annotations

import argparse
import http.client
import json
import socket
import sys
import time
from pathlib import Path

HOST = "127.0.0.1"
TARGET = "zh-CN"
SOURCES = ("en", "ja")
DOMAINS = ("web", "academic", "news")
BACKENDS = ("real", "mock")


def load_cases(path: Path) -> list[dict]:
    cases = []
    seen_ids: set = set()
    def fail(lineno: int, msg: str) -> None:
        raise ValueError(f"{path}:{lineno}: {msg}")
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(case, dict):
                fail(lineno, "case must be a JSON object")
            missing = [k for k in ("id", "domain", "source", "text", "reference") if k not in case]
            if missing:
                fail(lineno, f"missing fields {missing}")
            case_id = case["id"]
            if isinstance(case_id, bool) or not isinstance(case_id, (str, int)) or (
                    isinstance(case_id, str) and not case_id.strip()):
                fail(lineno, f"invalid id: {case_id!r}")
            if case_id in seen_ids:
                fail(lineno, f"duplicate id: {case_id!r}")
            if case["domain"] not in DOMAINS:
                fail(lineno, f"invalid domain: {case['domain']!r}")
            if case["source"] not in SOURCES:
                fail(lineno, f"invalid source: {case['source']!r}")
            if not isinstance(case["text"], str) or not case["text"].strip():
                fail(lineno, "empty text")
            seen_ids.add(case_id)
            cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases")
    return cases


def translate_once(port: int, text: str, source: str, timeout: float,
                   allow_mock: bool = False) -> dict:
    """单次 POST /v1/translate；返回 {translation, model, backend, latency_ms, error}。"""
    body = json.dumps({"text": text, "source": source, "target": TARGET},
                      ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
    start = time.perf_counter()
    result = {"translation": "", "model": "", "backend": "", "latency_ms": 0.0, "error": None}
    try:
        conn.request("POST", "/v1/translate", body=body,
                     headers={"Content-Type": "application/json; charset=utf-8",
                              "Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            result["error"] = f"HTTP {resp.status} {resp.reason}"
            return result
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            result["error"] = f"invalid JSON response: {exc}"
            return result
        if not isinstance(data, dict):
            result["error"] = "response is not a JSON object"
            return result
        translation, model, backend = data.get("translation"), data.get("model"), data.get("backend")
        result["translation"] = translation if isinstance(translation, str) else ""
        result["model"] = model if isinstance(model, str) else ""
        result["backend"] = backend if isinstance(backend, str) else ""
        if not isinstance(translation, str) or not translation.strip():
            result["error"] = "empty translation"
        elif not isinstance(model, str) or not model.strip():
            result["error"] = "empty model"
        elif backend not in BACKENDS:
            result["error"] = f"invalid backend: {backend!r}"
        elif backend == "mock" and not allow_mock:
            result["error"] = "mock backend rejected in normal mode"
        return result
    except (socket.timeout, TimeoutError):
        result["error"] = f"timeout after {timeout}s"
        return result
    except (OSError, http.client.HTTPException) as exc:
        result["error"] = f"request failed: {type(exc).__name__}: {exc}"
        return result
    finally:
        result["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
        conn.close()


def summarize(rows: list[dict]) -> dict:
    groups: dict[str, dict] = {}
    for key in ("language", "domain", "language_domain"):
        for src in SOURCES:
            for dom in DOMAINS:
                if key == "language":
                    label = src
                elif key == "domain":
                    label = dom
                else:
                    label = f"{src}/{dom}"
                groups[f"{key}:{label}"] = {"total": 0, "success": 0, "failed": 0,
                                            "total_ms": 0.0, "avg_ms": 0.0}

    def add(label, row, ok):
        g = groups[label]
        g["total"] += 1
        g["success" if ok else "failed"] += 1
        g["total_ms"] = round(g["total_ms"] + row["latency_ms"], 2)
        g["avg_ms"] = round(g["total_ms"] / g["total"], 2)

    for row in rows:
        ok = row["error"] is None
        add(f"language:{row['source']}", row, ok)
        add(f"domain:{row['domain']}", row, ok)
        add(f"language_domain:{row['source']}/{row['domain']}", row, ok)
    return groups


def run(port: int, cases_path: Path, out_path: Path, timeout: float,
        allow_mock: bool = False) -> tuple[int, dict]:
    cases = load_cases(cases_path)
    rows = []
    for case in cases:
        res = translate_once(port, case["text"], case["source"], timeout, allow_mock)
        row = dict(case)
        row.update(res)
        rows.append(row)
    failed = sum(1 for r in rows if r["error"] is not None)
    report = {
        "endpoint": f"http://{HOST}:{port}/v1/translate",
        "total": len(rows),
        "success": len(rows) - failed,
        "failed": failed,
        "groups": summarize(rows),
        "results": rows,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    return (1 if failed else 0), report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PAI-TR M0 benchmark")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--allow-mock", action="store_true",
                        help="仅用于测试：允许 backend=mock（正常模式必须拒绝 mock）")
    args = parser.parse_args(argv)
    code, report = run(args.port, args.cases, args.out, args.timeout, args.allow_mock)
    print(f"total={report['total']} success={report['success']} failed={report['failed']} "
          f"report={args.out}", file=sys.stderr)
    for row in report["results"]:
        if row["error"]:
            print(f"FAIL {row['id']}: {row['error']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())

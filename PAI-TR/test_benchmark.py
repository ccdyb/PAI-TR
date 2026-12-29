import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import benchmark

CASES = Path(__file__).with_name("cases.jsonl")


class _Handler(http.server.BaseHTTPRequestHandler):
    mode = "ok"

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        assert self.path == "/v1/translate"
        assert payload["target"] == "zh-CN" and payload["source"] in ("en", "ja")
        mode = self.server.mode
        if mode == "timeout":
            time.sleep(1.0)
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mode == "http500":
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = {"translation": "译文", "model": "fake-model",
                "backend": "mock" if mode == "mock" else "real"}
        if mode == "empty":
            body["translation"] = "   "
        data = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeServer:
    def __init__(self, mode="ok"):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.mode = mode
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class BenchmarkTests(unittest.TestCase):
    def test_cases_file_shape(self):
        cases = benchmark.load_cases(CASES)
        self.assertEqual(len(cases), 12)
        counts = {}
        for c in cases:
            self.assertTrue(c["reference"])
            counts[(c["source"], c["domain"])] = counts.get((c["source"], c["domain"]), 0) + 1
        for src in ("en", "ja"):
            for dom in ("web", "academic", "news"):
                self.assertEqual(counts[(src, dom)], 2)

    def test_success_real_backend(self):
        with FakeServer("ok") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 2.0)
        self.assertIsNone(res["error"])
        self.assertEqual(res["translation"], "译文")
        self.assertEqual(res["backend"], "real")

    def test_normal_mode_rejects_mock(self):
        with FakeServer("mock") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 2.0)
            self.assertIn("mock", res["error"])
            allowed = benchmark.translate_once(srv.port, "Hello", "en", 2.0, allow_mock=True)
            self.assertIsNone(allowed["error"])

    def test_empty_response(self):
        with FakeServer("empty") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 2.0)
        self.assertEqual(res["translation"], "   ")
        self.assertEqual(res["error"], "empty translation")

    def test_timeout(self):
        with FakeServer("timeout") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 0.3)
        self.assertIn("timeout", res["error"])

    def test_offline(self):
        with mock.patch.object(benchmark.http.client.HTTPConnection, "connect",
                               side_effect=ConnectionRefusedError(10061, "Connection refused")):
            res = benchmark.translate_once(18080, "Hello", "en", 1.0)
        self.assertEqual(
            res["error"],
            "request failed: ConnectionRefusedError: [Errno 10061] Connection refused",
        )
        self.assertEqual(res["translation"], "")
        self.assertEqual(res["backend"], "")
        self.assertNotIn("timeout", res["error"])

    def _load_text(self, tmp, text):
        path = Path(tmp) / "cases.jsonl"
        path.write_text(text, encoding="utf-8")
        return benchmark.load_cases(path)

    def test_load_cases_rejects_empty_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "no cases"):
                self._load_text(tmp, "")
            with self.assertRaisesRegex(ValueError, "no cases"):
                self._load_text(tmp, "\n   \n")

    def test_load_cases_rejects_invalid_domain_and_source(self):
        rows = benchmark.load_cases(CASES)
        with tempfile.TemporaryDirectory() as tmp:
            for field, bad in (("domain", "medical"), ("source", "fr")):
                case = dict(rows[0], **{field: bad})
                with self.assertRaisesRegex(ValueError, f"invalid {field}") as ctx:
                    self._load_text(tmp, json.dumps(case, ensure_ascii=False) + "\n")
                self.assertIn(":1:", str(ctx.exception))
                case = dict(rows[0], **{field: None})
                with self.assertRaisesRegex(ValueError, f"invalid {field}"):
                    self._load_text(tmp, json.dumps(case, ensure_ascii=False) + "\n")

    def test_load_cases_rejects_empty_text(self):
        rows = benchmark.load_cases(CASES)
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("", "   ", "\n\t"):
                case = dict(rows[0], text=bad)
                with self.assertRaisesRegex(ValueError, "empty text") as ctx:
                    self._load_text(tmp, json.dumps(case, ensure_ascii=False) + "\n")
                self.assertIn(":1:", str(ctx.exception))

    def test_load_cases_rejects_duplicate_id(self):
        rows = benchmark.load_cases(CASES)
        with tempfile.TemporaryDirectory() as tmp:
            dup = dict(rows[1], id=rows[0]["id"])
            text = "\n".join(json.dumps(c, ensure_ascii=False) for c in (rows[0], dup)) + "\n"
            with self.assertRaisesRegex(ValueError, "duplicate id") as ctx:
                self._load_text(tmp, text)
            self.assertIn(":2:", str(ctx.exception))

    def test_redirect_not_followed(self):
        with FakeServer("redirect") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 2.0)
        self.assertIn("HTTP 302", res["error"])

    def test_http_error(self):
        with FakeServer("http500") as srv:
            res = benchmark.translate_once(srv.port, "Hello", "en", 2.0)
        self.assertIn("HTTP 500", res["error"])

    def test_run_all_ok_report(self):
        with FakeServer("ok") as srv, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            code, report = benchmark.run(srv.port, CASES, out, 2.0)
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(report["success"], 12)
        self.assertEqual(saved["failed"], 0)
        self.assertEqual(len(saved["results"]), 12)
        for row in saved["results"]:
            self.assertEqual(set(row), {"id", "domain", "source", "text", "reference",
                                        "translation", "model", "backend", "latency_ms", "error"})
        self.assertEqual(saved["groups"]["language:en"]["success"], 6)
        self.assertEqual(saved["groups"]["domain:news"]["total"], 4)
        self.assertEqual(saved["groups"]["language_domain:ja/web"]["success"], 2)

    def test_run_failure_exit_code(self):
        with FakeServer("mock") as srv, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            code, report = benchmark.run(srv.port, CASES, out, 2.0)
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(report["success"], 0)
        self.assertEqual(saved["failed"], 12)
        self.assertTrue(all("mock" in r["error"] for r in saved["results"]))


if __name__ == "__main__":
    unittest.main()

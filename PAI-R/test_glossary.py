#!/usr/bin/env python3
"""Glossary storage tests for managed and standalone adapters."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

import glossary
import server as adapter
from test_model_switch import FixtureBase


class ParseTests(unittest.TestCase):
    def test_parse_and_reject_duplicates(self):
        parsed = glossary.parse_glossary_text("API = 应用程序接口\nmachine learning = 机器学习\n")
        self.assertEqual(parsed["text"], "API = 应用程序接口\nmachine learning = 机器学习")
        self.assertEqual(len(parsed["terms"]), 2)
        with self.assertRaises(glossary.GlossaryError):
            glossary.parse_glossary_text("API = 接口\napi = 应用")

    def test_prepare_restore_english_boundary(self):
        terms = glossary.parse_glossary_text("cat = 猫\ncategory = 类别")["terms"]
        prep = glossary.prepare_glossary("The category includes one cat.", terms)
        self.assertTrue(prep["changed"])
        self.assertNotIn("category", prep["text"])
        restored_ok, restored = glossary.restore_glossary(prep["text"], prep)
        self.assertTrue(restored_ok)
        self.assertIn("类别", restored)
        self.assertIn("猫", restored)


class StandaloneGlossaryTests(unittest.TestCase):
    def setUp(self):
        self.server = adapter.AdapterServer(0, 9)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_standalone_glossary_unavailable(self):
        status, body = self.request("GET", "/v1/glossary")
        self.assertEqual(status, 503)
        self.assertEqual(body["error"]["code"], "glossary_unavailable")
        status, body = self.request(
            "POST", "/v1/glossary", {"text": "API = 接口"}, {"X-PAI-TR": "1"}
        )
        self.assertEqual(status, 503)


class ManagedGlossaryTests(FixtureBase):
    def setUp(self):
        super().setUp()
        self.start_health = self.manager.start("HY-MT1.5-1.8B-Q4_K_M")
        self._glossary_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._glossary_tmp.cleanup)
        self.httpd = adapter.AdapterServer(
            0,
            self.port,
            model_manager=self.manager,
            glossary_path=Path(self._glossary_tmp.name) / "glossary.txt",
        )
        self.adapter_port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_adapter)

    def _stop_adapter(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=10)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_roundtrip_and_auth(self):
        status, body = self.request("GET", "/v1/glossary")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"text": "", "count": 0})

        status, body = self.request("POST", "/v1/glossary", {"text": "API = 接口"})
        self.assertEqual(status, 403)

        status, body = self.request(
            "POST",
            "/v1/glossary",
            {"text": "API = 接口\nmachine learning = 机器学习"},
            {"X-PAI-TR": "1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertTrue(Path(self.httpd.glossary_path).is_file())

        status, body = self.request("GET", "/v1/glossary")
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertIn("machine learning = 机器学习", body["text"])

        status, body = self.request(
            "POST", "/v1/glossary", {"text": "bad line"}, {"X-PAI-TR": "1"}
        )
        self.assertEqual(status, 400)
        status, body = self.request("GET", "/v1/glossary")
        self.assertEqual(body["count"], 2)

        status, body = self.request(
            "POST",
            "/v1/glossary",
            {"text": "API = 接口"},
            {"X-PAI-TR": "1", "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)

    def test_string_glossary_path(self):
        path = str(Path(self._glossary_tmp.name) / "string-glossary.txt")
        httpd = adapter.AdapterServer(
            0,
            self.port,
            model_manager=self.manager,
            glossary_path=path,
        )
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            conn.request("GET", "/v1/glossary")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["count"], 0)
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            conn.request(
                "POST",
                "/v1/glossary",
                json.dumps({"text": "cache = 高速缓存"}, ensure_ascii=False).encode("utf-8"),
                {"Content-Type": "application/json", "X-PAI-TR": "1"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["count"], 1)
            self.assertTrue(Path(path).is_file())
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()

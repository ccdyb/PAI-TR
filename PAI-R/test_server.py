#!/usr/bin/env python3
"""Tests for server.py using a local mock upstream (no third-party packages)."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import server as adapter

PROMPT_PREFIX = "将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释："


class MockUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = None

        self.server.received.append(
            {"path": self.path, "body": body, "raw": raw.decode("utf-8", "replace")}
        )

        status, payload = self.server.responder(body)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # The timeout test closes the adapter connection before this reply.
            self.close_connection = True


class MockUpstream:
    def __init__(self, responder):
        self.responder = responder
        self.received = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstreamHandler)
        self.httpd.daemon_threads = True
        self.httpd.responder = responder
        self.httpd.received = self.received
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def ok_responder(text="你好"):
    def responder(body):
        return 200, {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "model": "hy-mt",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
        }

    return responder


def make_response(content="你好", finish_reason="stop"):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "hy-mt",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
    }


class AdapterTestBase(unittest.TestCase):
    responder = staticmethod(ok_responder())

    def setUp(self):
        self.upstream = MockUpstream(AdapterTestBase.responder).start()
        self.server = adapter.AdapterServer(0, self.upstream.port)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.stop()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=55)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = (
                body if isinstance(body, (bytes, str)) else json.dumps(body, ensure_ascii=False)
            )
            if isinstance(data, str):
                data = data.encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw
        finally:
            conn.close()


class HappyPathTests(AdapterTestBase):
    def test_auto_source_uses_multilingual_prompt(self):
        text = "바람이 창문을 두드린다"
        status, _ = self.request(
            "POST", "/v1/translate", {"text": text, "source": "auto", "target": "zh-CN"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.upstream.received[0]["body"], adapter.build_payload(text))

    def test_translate_success(self):
        status, raw = self.request(
            "POST",
            "/v1/translate",
            {"text": "Hello world", "source": "en", "target": "zh-CN"},
        )
        self.assertEqual(status, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(
            body,
            {
                "translation": "你好",
                "model": "HY-MT1.5-1.8B-Q4_K_M",
                "backend": "real",
            },
        )

    def test_upstream_request_shape(self):
        text = "今日はいい天気ですね"
        status, _ = self.request(
            "POST",
            "/v1/translate",
            {"text": text, "source": "ja", "target": "zh-CN"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.upstream.received), 1)
        req = self.upstream.received[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        payload = req["body"]
        self.assertEqual(payload["model"], "hy-mt")
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["max_tokens"], 1536)
        self.assertIs(payload["stream"], False)
        self.assertEqual(len(payload["messages"]), 1)
        msg = payload["messages"][0]
        self.assertEqual(msg["role"], "user")
        self.assertEqual(msg["content"], PROMPT_PREFIX + "\n\n" + text)


class ValidationTests(AdapterTestBase):
    def _post(self, body, headers=None):
        return self.request("POST", "/v1/translate", body, headers)

    def assert_no_upstream_call(self):
        self.assertEqual(len(self.upstream.received), 0)

    def test_rejects_external_origin(self):
        status, _ = self._post(
            {"text": "hi", "source": "en", "target": "zh-CN"},
            {"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assert_no_upstream_call()

    def test_allows_no_origin(self):
        status, _ = self._post({"text": "hi", "source": "en", "target": "zh-CN"})
        self.assertEqual(status, 200)

    def test_allows_chrome_extension_origin(self):
        status, _ = self._post(
            {"text": "hi", "source": "en", "target": "zh-CN"},
            {"Origin": "chrome-extension://abcdefghijklmnop"},
        )
        self.assertEqual(status, 200)

    def test_rejects_bad_host(self):
        status, _ = self._post(
            {"text": "hi", "source": "en", "target": "zh-CN"},
            {"Host": "localhost:%d" % self.port},
        )
        self.assertEqual(status, 403)
        self.assert_no_upstream_call()

    def test_rejects_missing_text(self):
        for body in (
            {"source": "en", "target": "zh-CN"},
            {"text": 123, "source": "en", "target": "zh-CN"},
            {"text": "", "source": "en", "target": "zh-CN"},
            {"text": "a" * 1501, "source": "en", "target": "zh-CN"},
        ):
            status, _ = self._post(body)
            self.assertEqual(status, 400, body)
        self.assert_no_upstream_call()

    def test_accepts_boundary_lengths(self):
        status, _ = self._post({"text": "a", "source": "en", "target": "zh-CN"})
        self.assertEqual(status, 200)
        status, _ = self._post({"text": "a" * 1500, "source": "en", "target": "zh-CN"})
        self.assertEqual(status, 200)

    def test_rejects_invalid_source_target(self):
        for body in (
            {"text": "hi", "source": "fr", "target": "zh-CN"},
            {"text": "hi", "source": "en", "target": "en"},
            {"text": "hi", "source": "en"},
        ):
            status, _ = self._post(body)
            self.assertEqual(status, 400, body)
        self.assert_no_upstream_call()

    def test_rejects_invalid_json(self):
        status, _ = self.request("POST", "/v1/translate", b"not json")
        self.assertEqual(status, 400)
        self.assert_no_upstream_call()

    def test_rejects_unknown_path(self):
        status, _ = self.request("POST", "/v1/other", {"text": "hi"})
        self.assertEqual(status, 404)

    def test_rejects_get_translate(self):
        status, _ = self.request("GET", "/v1/translate")
        self.assertEqual(status, 404)

    def test_health_ok(self):
        status, raw = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["status"], "ok")

    def test_does_not_log_source_text(self):
        sentinel = "SENTINEL_TEXT_DO_NOT_LOG"
        self._post({"text": sentinel, "source": "en", "target": "zh-CN"})
        self._post(
            {"text": "hi", "source": "en", "target": "zh-CN"},
            {"Origin": "https://evil.example"},
        )
        logged = self._captured_logs.getvalue()
        self.assertNotIn(sentinel, logged)
        self.assertNotIn("hi", logged)

    def setUp(self):
        super().setUp()
        import io

        self._captured_logs = io.StringIO()
        self._old_stderr = sys.stderr
        sys.stderr = self._captured_logs

    def tearDown(self):
        sys.stderr = self._old_stderr
        super().tearDown()


class ErrorResponseTests(AdapterTestBase):
    responder = staticmethod(lambda body: (200, make_response("\u4f60\u597d")))

    def _post(self):
        return self.request(
            "POST",
            "/v1/translate",
            {"text": "hi", "source": "en", "target": "zh-CN"},
        )

    def test_finish_reason_length_is_rejected(self):
        self.upstream.httpd.responder = lambda body: (
            200,
            make_response("part", finish_reason="length"),
        )
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_finish_reason_null_is_rejected(self):
        self.upstream.httpd.responder = lambda body: (
            200,
            make_response("x", finish_reason=None),
        )
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_empty_content_is_rejected(self):
        self.upstream.httpd.responder = lambda body: (200, make_response(""))
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_whitespace_content_is_rejected(self):
        self.upstream.httpd.responder = lambda body: (200, make_response("   \n"))
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_upstream_non_200(self):
        self.upstream.httpd.responder = lambda body: (500, {"error": "boom"})
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_upstream_invalid_json(self):
        self.upstream.httpd.responder = lambda body: (200, "not-an-object")
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_upstream_no_choices(self):
        self.upstream.httpd.responder = lambda body: (200, {"choices": []})
        status, _ = self._post()
        self.assertEqual(status, 502)

    def test_upstream_unavailable(self):
        # Point the adapter at a port with nothing listening.
        self.server.llama_port = self._free_port()
        status, _ = self._post()
        self.assertEqual(status, 503)

    def test_upstream_timeout(self):
        def slow(body):
            import time

            time.sleep(2.0)
            return 200, make_response("late")

        self.upstream.httpd.responder = slow
        old_timeout = adapter.LLAMA_TIMEOUT
        adapter.LLAMA_TIMEOUT = 0.2
        try:
            status, _ = self._post()
        finally:
            adapter.LLAMA_TIMEOUT = old_timeout
        self.assertEqual(status, 504)

    def _free_port(self):
        import socket

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port


class ProcessStartupTests(unittest.TestCase):
    def test_cli_serves_health(self):
        import socket
        import time

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        proc = subprocess.Popen(
            [
                sys.executable,
                adapter.__file__,
                "--port",
                str(port),
                "--llama-port",
                "1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 10
            ok = False
            while time.time() < deadline:
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                    conn.request("GET", "/health")
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    if resp.status == 200:
                        ok = True
                        break
                except OSError:
                    time.sleep(0.1)
            self.assertTrue(ok, "server did not become ready")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()

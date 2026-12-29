#!/usr/bin/env python3
"""M3 model-switch tests using a lightweight fake llama process.

These tests never launch the real GGUF models.  A tiny local fake HTTP server
is spawned in place of llama-server.exe via ModelManager's command_builder.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import model_manager
import run as launcher
import server as adapter
from model_manager import ALLOWED_MODELS, DEFAULT_MODEL, TRIAL_MODEL, ModelManager

FAKE_LLAMA_SOURCE = r'''
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--model", required=True)
parser.add_argument("--mode", default="ok")
args = parser.parse_args()

stem = os.path.splitext(os.path.basename(args.model))[0]
mode = args.mode

if mode == "fail":
    sys.exit(2)

if mode == "crash":
    ready_at = time.monotonic() + 9999.0
    threading.Timer(0.25, lambda: os._exit(3)).start()
elif mode == "slow":
    ready_at = time.monotonic() + 0.6
else:
    ready_at = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self):
        # A connect-only port probe can reset before a request line exists.
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def log_message(self, format, *args):
        return

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        # The mock upstream handles one request per connection.
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            if time.monotonic() < ready_at:
                self.send_json(503, {"status": "loading", "model": stem})
            else:
                self.send_json(200, {"status": "ok", "model": stem})
            return
        if self.path == "/v1/models":
            self.send_json(
                200,
                {
                    "object": "list",
                    "data": [{"id": "fake:" + stem, "object": "model"}],
                },
            )
            return
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        if self.path != "/v1/chat/completions":
            self.send_json(404, {"error": "not found"})
            return
        body = json.loads(raw.decode("utf-8")) if raw else {}
        if mode == "slowtranslate":
            time.sleep(0.4)
        self.send_json(
            200,
            {
                "id": "fake",
                "model": body.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "tr:" + stem,
                        },
                        "finish_reason": "stop",
                    }
                ],
            },
        )


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


try:
    httpd = Server(("127.0.0.1", args.port), Handler)
except OSError:
    sys.exit(5)

try:
    httpd.serve_forever()
except KeyboardInterrupt:
    pass
'''


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FixtureBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        (self.base / "llama").mkdir()
        (self.base / "models").mkdir()
        self.exe = self.base / "llama" / "llama-server.exe"
        self.exe.write_bytes(b"fake")
        self.models_dir = self.base / "models"
        for model in ALLOWED_MODELS:
            (self.models_dir / (model + ".gguf")).write_bytes(b"stub")
        self.fake_script = self.base / "fake_llama.py"
        self.fake_script.write_text(FAKE_LLAMA_SOURCE, encoding="utf-8")
        self.port = free_port()
        self.modes = {model: "ok" for model in ALLOWED_MODELS}
        self.manager = ModelManager(
            self.port,
            base_dir=str(self.base),
            llama_exe=str(self.exe),
            models_dir=str(self.models_dir),
            health_timeout=5.0,
            poll_interval=0.05,
            stop_timeout=3.0,
            probe_timeout=0.5,
            command_builder=self.command_builder,
        )
        self.addCleanup(self.manager.stop)

    def command_builder(self, model_path: str):
        stem = Path(model_path).stem
        return [
            sys.executable,
            str(self.fake_script),
            "--port",
            str(self.port),
            "--model",
            model_path,
            "--mode",
            self.modes.get(stem, "ok"),
        ]


class LifecycleTests(FixtureBase):
    def test_startup_missing_trial_falls_back_to_default(self):
        (self.models_dir / (TRIAL_MODEL + ".gguf")).unlink()
        health = self.manager.start(TRIAL_MODEL)
        self.assertEqual(health["model"], DEFAULT_MODEL)
        self.assertEqual(health["models"], list(ALLOWED_MODELS))
        self.assertTrue(health["revision"])
        self.assertIn("missing", self.manager.last_startup_error)
        self.assertIs(self.manager.current_model, DEFAULT_MODEL)

    def test_startup_default_missing_fails(self):
        (self.models_dir / (DEFAULT_MODEL + ".gguf")).unlink()
        with self.assertRaises(model_manager.ModelFileMissingError):
            self.manager.start(DEFAULT_MODEL)
        self.assertIsNone(self.manager.current_model)
        self.assertIsNone(self.manager._proc)

    def test_stop_releases_only_owned_process(self):
        self.manager.start(DEFAULT_MODEL)
        proc = self.manager._proc
        self.assertIsNotNone(proc)
        self.assertIsNone(proc.poll())
        self.manager.stop()
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(self.manager.current_model)


class ManagedHttpTests(FixtureBase):
    def setUp(self):
        super().setUp()
        self.start_health = self.manager.start(DEFAULT_MODEL)
        self.httpd = adapter.AdapterServer(
            0, self.port, model_manager=self.manager
        )
        self.adapter_port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()
        self.addCleanup(self._stop_adapter)

    def _stop_adapter(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(
        self,
        method,
        path,
        body=None,
        headers=None,
        auto_content_type=True,
    ):
        conn = http.client.HTTPConnection("127.0.0.1", self.adapter_port, timeout=10)
        hdrs = {"Content-Type": "application/json"} if auto_content_type else {}
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = body if isinstance(body, (bytes, str)) else json.dumps(
                body, ensure_ascii=False
            )
            if isinstance(data, str):
                data = data.encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def get_health(self):
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        return body

    def translate(self, revision=None, text="hello"):
        body = {"text": text, "source": "en", "target": "zh-CN"}
        if revision is not None:
            body["revision"] = revision
        return self.request("POST", "/v1/translate", body)

    def post_model(self, model, headers=None):
        hdrs = {
            "Content-Type": "application/json",
            "X-PAI-TR": "1",
        }
        if headers:
            hdrs.update(headers)
        return self.request(
            "POST",
            "/v1/model",
            {"model": model},
            headers=hdrs,
            auto_content_type=False,
        )

    def assert_error(self, status, body, expected_status, code=None):
        self.assertEqual(status, expected_status, body)
        self.assertIn("error", body)
        self.assertIn("code", body["error"])
        self.assertIn("message", body["error"])
        if code is not None:
            self.assertEqual(body["error"]["code"], code)

    def test_health_and_translate_shape(self):
        health = self.get_health()
        self.assertEqual(
            set(health),
            {
                "status",
                "backend",
                "model",
                "models",
                "revision",
                "device",
                "llama_exe",
                "asr",
            },
        )
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["backend"], "real")
        # The fake command builder path reports the CPU backend.
        self.assertEqual(health["device"], "cpu")
        self.assertTrue(health["llama_exe"])
        self.assertEqual(health["model"], DEFAULT_MODEL)
        self.assertEqual(health["models"], list(ALLOWED_MODELS))
        self.assertIsInstance(health["revision"], str)
        self.assertTrue(health["revision"])

        status, body = self.translate(health["revision"])
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body,
            {
                "translation": "tr:" + DEFAULT_MODEL,
                "model": DEFAULT_MODEL,
                "backend": "real",
                "revision": health["revision"],
            },
        )

    def test_switch_to_trial_and_back_keeps_one_process(self):
        health1 = self.get_health()
        first_proc = self.manager._proc

        status, switched = self.post_model(TRIAL_MODEL)
        self.assertEqual(status, 200, switched)
        self.assertEqual(switched, self.get_health())
        self.assertEqual(switched["model"], TRIAL_MODEL)
        self.assertEqual(switched["models"], list(ALLOWED_MODELS))
        self.assertNotEqual(switched["revision"], health1["revision"])
        self.assertIsNotNone(first_proc.poll())
        second_proc = self.manager._proc
        self.assertIsNone(second_proc.poll())

        status, translated = self.translate(switched["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], TRIAL_MODEL)
        self.assertEqual(translated["translation"], "tr:" + TRIAL_MODEL)
        self.assertEqual(translated["revision"], switched["revision"])

        status, back = self.post_model(DEFAULT_MODEL)
        self.assertEqual(status, 200, back)
        self.assertEqual(back["model"], DEFAULT_MODEL)
        self.assertNotEqual(back["revision"], switched["revision"])
        self.assertIsNotNone(second_proc.poll())

        status, translated = self.translate(back["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], DEFAULT_MODEL)
        self.assertEqual(translated["translation"], "tr:" + DEFAULT_MODEL)

    def test_switch_to_same_model_generates_new_revision(self):
        health = self.get_health()
        status, again = self.post_model(DEFAULT_MODEL)
        self.assertEqual(status, 200, again)
        self.assertEqual(again["model"], DEFAULT_MODEL)
        self.assertNotEqual(again["revision"], health["revision"])
        self.assertEqual(again, self.get_health())

    def test_model_switch_auth_headers_and_origin(self):
        health = self.get_health()

        status, body = self.post_model(
            TRIAL_MODEL, headers={"Origin": "https://evil.example"}
        )
        self.assert_error(status, body, 403, "forbidden_origin")

        status, body = self.post_model(
            TRIAL_MODEL, headers={"Host": "localhost:%d" % self.adapter_port}
        )
        self.assert_error(status, body, 403, "forbidden_host")

        status, body = self.request(
            "POST",
            "/v1/model",
            {"model": TRIAL_MODEL},
            headers={"Content-Type": "application/json"},
            auto_content_type=False,
        )
        self.assert_error(status, body, 403, "forbidden_tr_header")

        status, body = self.post_model(
            TRIAL_MODEL, headers={"X-PAI-TR": "0"}
        )
        self.assert_error(status, body, 403, "forbidden_tr_header")

        status, body = self.post_model(
            TRIAL_MODEL, headers={"Content-Type": "text/plain"}
        )
        self.assert_error(status, body, 415, "unsupported_media_type")

        status, body = self.request(
            "POST",
            "/v1/model",
            {"model": TRIAL_MODEL},
            headers={"X-PAI-TR": "1"},
            auto_content_type=False,
        )
        self.assert_error(status, body, 415, "unsupported_media_type")

        self.assertEqual(self.get_health(), health)

        status, body = self.post_model(
            TRIAL_MODEL,
            headers={"Origin": "chrome-extension://abcdefghijklmnop"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["model"], TRIAL_MODEL)

    def test_invalid_model_and_extra_fields_rejected(self):
        health = self.get_health()
        for bad in (
            "",
            "hy-mt",
            "Hy-MT2-1.8B-Q4_K_M",
            "../" + TRIAL_MODEL,
            TRIAL_MODEL + " ",
            123,
            None,
        ):
            status, body = self.post_model(bad)
            self.assert_error(status, body, 400, "invalid_model")

        status, body = self.request(
            "POST",
            "/v1/model",
            {"model": TRIAL_MODEL, "path": "C:/tmp/evil.gguf"},
            headers={"X-PAI-TR": "1"},
        )
        self.assert_error(status, body, 400, "invalid_request")
        self.assertEqual(self.get_health(), health)

    def test_revision_mismatch_is_409_and_does_not_call_upstream(self):
        health1 = self.get_health()
        status, body = self.translate("stale")
        self.assert_error(status, body, 409, "revision_mismatch")

        status, body = self.request(
            "POST",
            "/v1/translate",
            {
                "text": "hello",
                "source": "en",
                "target": "zh-CN",
                "revision": 123,
            },
        )
        self.assert_error(status, body, 400, "invalid_revision")

        status, switched = self.post_model(TRIAL_MODEL)
        self.assertEqual(status, 200, switched)
        status, body = self.translate(health1["revision"])
        self.assert_error(status, body, 409, "revision_mismatch")

        status, body = self.translate(switched["revision"])
        self.assertEqual(status, 200, body)
        self.assertEqual(body["model"], TRIAL_MODEL)
        status, body = self.translate()
        self.assertEqual(status, 200, body)
        self.assertEqual(body["model"], TRIAL_MODEL)

    def test_missing_model_file_keeps_old_model_and_revision(self):
        health = self.get_health()
        old_proc = self.manager._proc
        (self.models_dir / (TRIAL_MODEL + ".gguf")).unlink()

        status, body = self.post_model(TRIAL_MODEL)
        self.assert_error(status, body, 404, "model_file_missing")
        self.assertEqual(self.get_health(), health)
        self.assertIs(self.manager._proc, old_proc)
        self.assertIsNone(old_proc.poll())

        status, translated = self.translate(health["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], DEFAULT_MODEL)

    def test_startup_failure_rolls_back_old_model(self):
        health = self.get_health()
        self.modes[TRIAL_MODEL] = "fail"
        status, body = self.post_model(TRIAL_MODEL)
        self.assert_error(status, body, 503, "model_start_failed")
        self.assertEqual(self.get_health(), health)
        self.assertEqual(self.manager.current_model, DEFAULT_MODEL)
        self.assertIsNone(self.manager._proc.poll())

        status, translated = self.translate(health["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], DEFAULT_MODEL)
        self.assertEqual(translated["translation"], "tr:" + DEFAULT_MODEL)

    def test_crash_before_ready_rolls_back_old_model(self):
        health = self.get_health()
        self.modes[TRIAL_MODEL] = "crash"
        status, body = self.post_model(TRIAL_MODEL)
        self.assert_error(status, body, 503, "model_start_failed")
        self.assertEqual(self.get_health(), health)
        self.assertEqual(self.manager.current_model, DEFAULT_MODEL)
        self.assertIsNone(self.manager._proc.poll())

        status, translated = self.translate(health["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], DEFAULT_MODEL)

    def test_switch_blocks_concurrent_translation_no_model_mix(self):
        health1 = self.get_health()
        old_proc = self.manager._proc
        self.modes[TRIAL_MODEL] = "slow"
        switch_result = {}

        def do_switch():
            switch_result["value"] = self.post_model(TRIAL_MODEL)

        switch_thread = threading.Thread(target=do_switch)
        switch_thread.start()

        deadline = time.time() + 3
        while time.time() < deadline:
            proc = self.manager._proc
            if (
                old_proc.poll() is not None
                and proc is not None
                and proc is not old_proc
            ):
                break
            time.sleep(0.01)
        else:
            self.fail("switch did not start a new llama process")

        stale_result = {}
        current_result = {}

        def stale_translate():
            stale_result["value"] = self.translate(health1["revision"])

        def current_translate():
            current_result["value"] = self.translate()

        stale_thread = threading.Thread(target=stale_translate)
        current_thread = threading.Thread(target=current_translate)
        stale_thread.start()
        current_thread.start()
        switch_thread.join(timeout=5)
        stale_thread.join(timeout=5)
        current_thread.join(timeout=5)
        self.assertFalse(switch_thread.is_alive())
        self.assertFalse(stale_thread.is_alive())
        self.assertFalse(current_thread.is_alive())

        switch_status, switched = switch_result["value"]
        self.assertEqual(switch_status, 200, switched)
        self.assertEqual(switched["model"], TRIAL_MODEL)
        self.assertNotEqual(switched["revision"], health1["revision"])

        stale_status, stale_body = stale_result["value"]
        self.assert_error(stale_status, stale_body, 409, "revision_mismatch")

        current_status, current_body = current_result["value"]
        self.assertEqual(current_status, 200, current_body)
        self.assertEqual(current_body["model"], TRIAL_MODEL)
        self.assertEqual(current_body["revision"], switched["revision"])
        self.assertEqual(current_body["translation"], "tr:" + TRIAL_MODEL)

    def test_translation_holds_mutex_while_switching(self):
        health1 = self.get_health()
        entered = threading.Event()
        release = threading.Event()
        translation_result = {}

        def slow_upstream(port, text):
            entered.set()
            release.wait(2)
            return "slow-translation"

        def do_translate():
            try:
                translation_result["value"] = self.manager.translate(
                    "hello", health1["revision"], slow_upstream
                )
            except Exception as exc:  # pragma: no cover - assertion below
                translation_result["error"] = exc

        translate_thread = threading.Thread(target=do_translate)
        translate_thread.start()
        self.assertTrue(entered.wait(2))

        switch_result = {}

        def do_switch():
            switch_result["value"] = self.manager.switch(TRIAL_MODEL)

        switch_thread = threading.Thread(target=do_switch)
        switch_thread.start()
        time.sleep(0.15)
        self.assertTrue(switch_thread.is_alive())
        self.assertNotIn("value", switch_result)

        release.set()
        translate_thread.join(timeout=3)
        switch_thread.join(timeout=5)
        self.assertFalse(translate_thread.is_alive())
        self.assertFalse(switch_thread.is_alive())
        self.assertNotIn("error", translation_result)
        translation, model, revision = translation_result["value"]
        self.assertEqual(translation, "slow-translation")
        self.assertEqual(model, DEFAULT_MODEL)
        self.assertEqual(revision, health1["revision"])
        self.assertEqual(switch_result["value"]["model"], TRIAL_MODEL)
        self.assertNotEqual(
            switch_result["value"]["revision"], health1["revision"]
        )
        health_after_switch = self.get_health()
        self.assertEqual(
            {key: value for key, value in health_after_switch.items() if key != "asr"},
            switch_result["value"],
        )
        self.assertIn("asr", health_after_switch)

    def test_concurrent_switches_are_serialized(self):
        health1 = self.get_health()
        self.modes[TRIAL_MODEL] = "slow"
        results = {}

        def switch_to(name, model):
            results[name] = self.post_model(model)

        t1 = threading.Thread(target=switch_to, args=("trial", TRIAL_MODEL))
        t2 = threading.Thread(target=switch_to, args=("default", DEFAULT_MODEL))
        t1.start()
        t2.start()
        t1.join(timeout=6)
        t2.join(timeout=6)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(results["trial"][0], 200, results["trial"])
        self.assertEqual(results["default"][0], 200, results["default"])
        revisions = {
            results["trial"][1]["revision"],
            results["default"][1]["revision"],
        }
        self.assertEqual(len(revisions), 2)
        self.assertNotIn(health1["revision"], revisions)

        final = self.get_health()
        final_response = None
        for status, body in results.values():
            if body["revision"] == final["revision"]:
                final_response = body
                break
        self.assertIsNotNone(final_response)
        self.assertEqual(final_response, final)
        self.assertEqual(final["model"], final_response["model"])
        status, translated = self.translate(final["revision"])
        self.assertEqual(status, 200, translated)
        self.assertEqual(translated["model"], final["model"])
        self.assertEqual(translated["translation"], "tr:" + final["model"])


class StandaloneCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        script = base / "fake_llama.py"
        script.write_text(FAKE_LLAMA_SOURCE, encoding="utf-8")
        model_file = base / (DEFAULT_MODEL + ".gguf")
        model_file.write_bytes(b"stub")
        self.upstream_port = free_port()
        self.proc = subprocess.Popen(
            [
                sys.executable,
                str(script),
                "--port",
                str(self.upstream_port),
                "--model",
                str(model_file),
                "--mode",
                "ok",
            ],
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self._stop_upstream)
        self._wait_upstream()

        self.httpd = adapter.AdapterServer(0, self.upstream_port)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()
        self.addCleanup(self._stop_adapter)

    def _stop_upstream(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)

    def _stop_adapter(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def _wait_upstream(self):
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection(
                    "127.0.0.1", self.upstream_port, timeout=1
                )
                conn.request("GET", "/health")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    return
            except OSError:
                time.sleep(0.05)
        self.fail("fake upstream did not become ready")

    def request(self, method, path, body=None, headers=None, content_type=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Content-Type": "application/json"} if content_type else {}
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def test_standalone_old_shape_and_rejects_switch(self):
        status, health = self.request("GET", "/health")
        self.assertEqual(status, 200, health)
        self.assertIn("asr", health)
        self.assertEqual(
            {key: value for key, value in health.items() if key != "asr"},
            {
                "status": "ok",
                "model": "HY-MT1.5-1.8B-Q4_K_M",
                "backend": "real",
            },
        )

        status, body = self.request(
            "POST",
            "/v1/translate",
            {"text": "hi", "source": "en", "target": "zh-CN"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(
            body,
            {
                "translation": "tr:" + DEFAULT_MODEL,
                "model": "HY-MT1.5-1.8B-Q4_K_M",
                "backend": "real",
            },
        )

        status, body = self.request(
            "POST",
            "/v1/model",
            {"model": TRIAL_MODEL},
            headers={"X-PAI-TR": "1"},
        )
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "model_control_unavailable")

        status, models = self.request("GET", "/v1/models")
        self.assertEqual(status, 200, models)
        self.assertEqual(
            models["data"][0]["id"], "fake:" + DEFAULT_MODEL
        )

    def test_standalone_model_label_override(self):
        httpd = adapter.AdapterServer(
            0, self.upstream_port, model_label="Hy-MT2-1.8B-Q4_K_M"
        )
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            health = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(health["model"], "Hy-MT2-1.8B-Q4_K_M")
            self.assertNotIn("revision", health)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)


class RunArgumentTests(unittest.TestCase):
    def test_no_argument_defaults_remain_compatible(self):
        args = launcher._parse_args([])
        self.assertEqual(args.model, DEFAULT_MODEL)
        self.assertEqual(args.port, 18761)
        self.assertEqual(args.llama_port, 18762)

    def test_explicit_model_and_ports(self):
        args = launcher._parse_args(
            [
                "--model",
                TRIAL_MODEL,
                "--port",
                "19001",
                "--llama-port",
                "19002",
            ]
        )
        self.assertEqual(args.model, TRIAL_MODEL)
        self.assertEqual(args.port, 19001)
        self.assertEqual(args.llama_port, 19002)

    def test_rejects_model_outside_whitelist(self):
        with self.assertRaises(SystemExit):
            launcher._parse_args(["--model", "Hy-MT2-1.8B-Q4_K_M"])
        with self.assertRaises(SystemExit):
            launcher._parse_args(["--port", "18761", "--llama-port", "18761"])


if __name__ == "__main__":
    unittest.main()

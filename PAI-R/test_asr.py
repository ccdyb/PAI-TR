#!/usr/bin/env python3
"""Tests for local ASR HTTP endpoints and engine using fakes only."""

from __future__ import annotations

import base64
import http.client
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

import asr_engine
import server as adapter
from test_server import MockUpstream, ok_responder


class FakeEngine:
    def __init__(self):
        self.started = []
        self.chunks = []
        self.stopped = []
        self.closed = False
        self.active = None
        self.counter = 0

    def status(self):
        return {
            "available": True,
            "state": "active" if self.active else "idle",
            "languages": ["en", "ja"],
            "default_language": "en",
            "model": "fake-asr",
            "backend": "vulkan",
            "warmed": False,
            "session_active": bool(self.active),
            "language": self.active[1] if self.active else None,
            "error": None,
            "models": {},
        }

    def start(self, language="en"):
        self.counter += 1
        session_id = "sess-%d" % self.counter
        self.active = (session_id, language)
        self.started.append((language, session_id))
        return {
            "session_id": session_id,
            "language": language,
            "model": "fake-asr",
            "backend": "vulkan",
            "supports_streaming": True,
            "warmed": True,
        }

    def chunk(self, session_id, pcm16):
        if not self.active or self.active[0] != session_id:
            raise asr_engine.ASRError(
                "ASR session not found", status=404, code="session_not_found"
            )
        self.chunks.append((session_id, len(pcm16)))
        return {
            "session_id": session_id,
            "language": self.active[1],
            "text": "hello",
            "committed": "hello",
            "tentative": "",
            "final": False,
        }

    def stop(self, session_id):
        if not self.active or self.active[0] != session_id:
            raise asr_engine.ASRError(
                "ASR session not found", status=404, code="session_not_found"
            )
        language = self.active[1]
        self.active = None
        self.stopped.append(session_id)
        return {
            "session_id": session_id,
            "language": language,
            "text": "hello final",
            "committed": "hello final",
            "tentative": "",
            "final": True,
        }

    def close(self):
        self.closed = True


class UnavailableEngine(FakeEngine):
    def status(self):
        payload = super().status()
        payload.update({"available": False, "state": "unavailable"})
        return payload

    def start(self, language="en"):
        raise asr_engine.ASRError(
            "local ASR is not available", status=503, code="asr_unavailable"
        )


class AsrHttpTestBase(unittest.TestCase):
    engine_cls = FakeEngine

    def setUp(self):
        self.upstream = MockUpstream(ok_responder()).start()
        self.engine = self.engine_cls()
        self.server = adapter.AdapterServer(
            0, self.upstream.port, asr_engine=self.engine
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.stop()

    def request(self, method, path, body=None, headers=None, content_type="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        hdrs = {}
        if content_type is not None:
            hdrs["Content-Type"] = content_type
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            if isinstance(body, bytes):
                data = body
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw
        finally:
            conn.close()

    def asr_post(self, path, body, extra_headers=None, tr_header=True):
        headers = {"X-PAI-TR": "1"} if tr_header else {}
        if extra_headers:
            headers.update(extra_headers)
        return self.request("POST", path, body, headers)


class AsrHttpTests(AsrHttpTestBase):
    def test_health_keeps_translation_fields_and_reports_asr(self):
        status, raw = self.request("GET", "/health")
        self.assertEqual(status, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["backend"], "real")
        self.assertEqual(body["model"], adapter.RESPONSE_MODEL)
        self.assertEqual(body["asr"], self.engine.status())

    def test_existing_translate_still_works(self):
        status, raw = self.request(
            "POST",
            "/v1/translate",
            {"text": "hello", "source": "en", "target": "zh-CN"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["translation"], "你好")

    def test_start_chunk_stop_round_trip(self):
        status, raw = self.asr_post("/v1/asr/start", {"language": "en"})
        self.assertEqual(status, 200)
        start = json.loads(raw.decode("utf-8"))
        self.assertTrue(start["session_id"])
        self.assertEqual(start["language"], "en")

        raw_pcm = struct.pack("<hh", 100, -100)
        status, raw = self.asr_post(
            "/v1/asr/chunk",
            {
                "session_id": start["session_id"],
                "audio": base64.b64encode(raw_pcm).decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        chunk = json.loads(raw.decode("utf-8"))
        self.assertEqual(chunk["text"], "hello")
        self.assertEqual(self.engine.chunks, [(start["session_id"], 4)])

        status, raw = self.asr_post(
            "/v1/asr/stop", {"session_id": start["session_id"]}
        )
        self.assertEqual(status, 200)
        stop = json.loads(raw.decode("utf-8"))
        self.assertTrue(stop["final"])
        self.assertEqual(stop["text"], "hello final")
        status, raw = self.asr_post(
            "/v1/asr/chunk",
            {
                "session_id": start["session_id"],
                "audio": base64.b64encode(raw_pcm).decode("ascii"),
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "session_not_found")

    def test_asr_headers_and_origin(self):
        status, _ = self.asr_post("/v1/asr/start", {"language": "en"}, tr_header=False)
        self.assertEqual(status, 403)
        status, _ = self.request(
            "POST",
            "/v1/asr/start",
            {"language": "en"},
            {"X-PAI-TR": "1"},
            content_type="text/plain",
        )
        self.assertEqual(status, 415)
        status, _ = self.asr_post(
            "/v1/asr/start",
            {"language": "en"},
            {"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        status, _ = self.asr_post(
            "/v1/asr/start",
            {"language": "en"},
            {"Host": "localhost:%d" % self.port},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.engine.started, [])

    def test_chunk_body_limit_relaxed_but_bounded(self):
        status, raw = self.asr_post("/v1/asr/start", {"language": "en"})
        self.assertEqual(status, 200)
        session_id = json.loads(raw.decode("utf-8"))["session_id"]
        # 64 KiB PCM16 -> ~87 KiB JSON, larger than the normal 64 KiB limit.
        large_ok = base64.b64encode(b"\x00\x00" * (32 * 1024)).decode("ascii")
        body = {"session_id": session_id, "audio": large_ok}
        self.assertGreater(len(json.dumps(body)), 64 * 1024)
        status, raw = self.asr_post("/v1/asr/chunk", body)
        self.assertEqual(status, 200)
        status, raw = self.asr_post(
            "/v1/asr/chunk",
            {
                "session_id": session_id,
                "audio": base64.b64encode(
                    b"\x00\x00" * (asr_engine.MAX_ASR_CHUNK_BYTES // 2 + 1)
                ).decode("ascii"),
            },
        )
        self.assertEqual(status, 413)
        status, raw = self.asr_post(
            "/v1/asr/chunk",
            {"session_id": session_id, "audio": "A" * 300000},
        )
        self.assertEqual(status, 413)

    def test_invalid_asr_payloads(self):
        status, raw = self.asr_post("/v1/asr/start", {"language": "en"})
        self.assertEqual(status, 200)
        status, raw = self.asr_post("/v1/asr/chunk", {"session_id": "nope", "audio": "AAA="})
        self.assertEqual(status, 404)
        status, raw = self.asr_post("/v1/asr/chunk", {"session_id": "nope", "audio": "!!!"})
        self.assertEqual(status, 400)
        status, raw = self.asr_post("/v1/asr/chunk", {"session_id": "nope", "audio": "AAA"})
        self.assertEqual(status, 400)
        status, raw = self.asr_post("/v1/asr/start", {"language": 3})
        self.assertEqual(status, 400)
        status, raw = self.asr_post("/v1/asr/start", {"language": "en", "extra": 1})
        self.assertEqual(status, 400)
        status, raw = self.asr_post("/v1/asr/stop", {})
        self.assertEqual(status, 400)


class AsrUnavailableTests(AsrHttpTestBase):
    engine_cls = UnavailableEngine

    def test_start_reports_unavailable(self):
        status, raw = self.asr_post("/v1/asr/start", {"language": "en"})
        self.assertEqual(status, 503)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["error"]["code"], "asr_unavailable")
        status, raw = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw.decode("utf-8"))["asr"]["available"])


class FakeCapabilities:
    def __init__(self, supports_streaming):
        self.supports_streaming = supports_streaming


class FakeStream:
    def __init__(self, session):
        self.session = session
        self.samples = 0
        self.finalized = False
        self.reset_called = False

    def feed(self, pcm):
        self.samples += len(pcm)

    def finalize(self):
        self.finalized = True

    def text(self):
        if self.finalized:
            return SimpleNamespace(
                full="final hello", committed="final hello", tentative="", display="final hello"
            )
        if self.samples >= 8000:
            return SimpleNamespace(
                full="hello there", committed="hello", tentative="there", display="hello there"
            )
        if self.samples >= 1000:
            return SimpleNamespace(full="hello", committed="hello", tentative="", display="hello")
        return SimpleNamespace(full="", committed="", tentative="", display="")

    def reset(self):
        self.reset_called = True


class FakeSession:
    def __init__(self, model):
        self.model = model
        self.closed = False
        self.streams = []
        self.run_calls = []

    def stream(self, language=None):
        stream = FakeStream(self)
        self.model.stream_languages.append(language)
        self.streams.append(stream)
        return stream

    def run(self, pcm, timestamps="auto", language=None):
        self.run_calls.append((len(pcm), language))
        self.model.run_calls.append((len(pcm), language))
        return SimpleNamespace(text="Windowed text")

    def close(self):
        self.closed = True


class FakeModel:
    def __init__(self, supports_streaming):
        self.capabilities = FakeCapabilities(supports_streaming)
        self.sessions = []
        self.stream_languages = []
        self.run_calls = []
        self.closed = False

    def session(self):
        session = FakeSession(self)
        self.sessions.append(session)
        return session

    def close(self):
        self.closed = True


class AsrEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for spec in asr_engine.MODEL_SPECS.values():
            (self.dir / spec["filename"]).write_bytes(b"fake")
        self.factory_calls = []
        self.models = []

    def tearDown(self):
        self.tmp.cleanup()

    def make_engine(self, streaming=True):
        def factory(path, backend):
            self.factory_calls.append((Path(path), backend))
            model = FakeModel(streaming)
            self.models.append(model)
            return model

        return asr_engine.ASREngine(
            model_dir=self.dir,
            backend="vulkan",
            model_factory=factory,
        )

    def test_streaming_load_warmup_and_single_session(self):
        engine = self.make_engine(streaming=True)
        status = engine.status()
        self.assertTrue(status["available"])
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["model"], "parakeet-unified-en-0.6b-Q8_0")
        self.assertFalse(status["warmed"])

        first = engine.start("en")
        self.assertEqual(first["language"], "en")
        self.assertTrue(first["warmed"])
        self.assertEqual(len(self.factory_calls), 1)
        self.assertEqual(self.factory_calls[0][1], "vulkan")
        model = self.models[0]
        warmup_session = model.sessions[0]
        self.assertTrue(warmup_session.closed)
        self.assertTrue(warmup_session.streams[0].finalized)
        self.assertTrue(warmup_session.streams[0].reset_called)
        active_session = model.sessions[-1]
        self.assertFalse(active_session.closed)

        chunk = engine.chunk(first["session_id"], struct.pack("<hh", 1000, -1000) * 4000)
        self.assertEqual(chunk["text"], "hello there")
        self.assertEqual(chunk["committed"], "hello")
        self.assertEqual(chunk["tentative"], "there")
        self.assertEqual(model.stream_languages[0], "en")

        second = engine.start("en")
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual(len(self.factory_calls), 1)
        self.assertTrue(active_session.closed)
        self.assertTrue(active_session.streams[-1].reset_called)
        self.assertEqual(engine.status()["state"], "active")
        with self.assertRaises(asr_engine.ASRError) as old_ctx:
            engine.chunk(first["session_id"], b"\x00\x00")
        self.assertEqual(old_ctx.exception.status, 404)

        stopped = engine.stop(second["session_id"])
        self.assertTrue(stopped["final"])
        self.assertEqual(stopped["text"], "final hello")
        self.assertTrue(model.sessions[-1].closed)
        self.assertEqual(engine.status()["state"], "ready")
        self.assertFalse(engine.status()["session_active"])

        with self.assertRaises(asr_engine.ASRError) as ctx:
            engine.chunk(second["session_id"], b"\x00\x00")
        self.assertEqual(ctx.exception.status, 404)
        engine.close()
        self.assertTrue(model.closed)

    def test_windowed_nonstream_language(self):
        engine = self.make_engine(streaming=False)
        started = engine.start("ja")
        self.assertFalse(started["supports_streaming"])
        model = self.models[0]
        self.assertEqual(model.stream_languages, [])
        self.assertGreaterEqual(len(model.run_calls), 1)  # warmup
        active = model.sessions[-1]
        audio = struct.pack("<hh", 0, 0) * 2000  # 4000 samples
        chunk = engine.chunk(started["session_id"], audio)
        self.assertEqual(chunk["text"], "")
        chunk = engine.chunk(started["session_id"], audio)
        self.assertEqual(chunk["text"], "Windowed text")
        self.assertEqual(chunk["committed"], "")
        self.assertEqual(chunk["tentative"], "Windowed text")
        self.assertEqual(active.run_calls[-1][1], "ja")
        stopped = engine.stop(started["session_id"])
        self.assertTrue(stopped["final"])
        self.assertEqual(stopped["text"], "Windowed text")
        engine.close()

    def test_unsupported_or_missing_model(self):
        engine = self.make_engine(streaming=True)
        with self.assertRaises(asr_engine.ASRError) as ctx:
            engine.start("fr")
        self.assertEqual(ctx.exception.status, 400)
        engine.close()

        with tempfile.TemporaryDirectory() as empty:
            missing = asr_engine.ASREngine(
                model_dir=empty,
                backend="vulkan",
                model_factory=lambda path, backend: FakeModel(True),
            )
            status = missing.status()
            self.assertFalse(status["available"])
            self.assertEqual(status["state"], "unavailable")
            with self.assertRaises(asr_engine.ASRError) as ctx:
                missing.start("en")
            self.assertEqual(ctx.exception.status, 503)
            missing.close()

    def test_pcm16_conversion_and_validation(self):
        pcm = asr_engine.pcm16_to_float32(struct.pack("<hh", 0, -32768))
        self.assertEqual(list(pcm), [0.0, -1.0])
        for bad in (b"", b"\x00", b"\x00" * (asr_engine.MAX_ASR_CHUNK_BYTES + 2)):
            with self.assertRaises(asr_engine.ASRError):
                asr_engine.pcm16_to_float32(bad)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""PAI-R local translation adapter.

Serves translation and health on 127.0.0.1. The managed launcher also
enables local model changes. Translation stays on the local llama.cpp server.

Usage:
    python server.py --port 18761 --llama-port 18762
"""

from __future__ import annotations

import argparse
import base64
import binascii
import http.client
import json
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from asr_engine import (
    ASREngine,
    ASRError,
    MAX_ASR_CHUNK_BYTES,
)
from glossary import GlossaryError, default_path, load_glossary, save_glossary
from model_manager import ALLOWED_MODELS, ModelError

MAX_BODY_BYTES = 64 * 1024  # 64 KiB is plenty for 1500 characters of text.
MAX_ASR_BODY_BYTES = 256 * 1024  # JSON envelope + base64 audio, still bounded.
MAX_ASR_AUDIO_BYTES = MAX_ASR_CHUNK_BYTES
LLAMA_TIMEOUT = 30.0
ALLOWED_ORIGIN_PREFIX = "chrome-extension://"
ALLOWED_SOURCE = ("en", "ja", "auto")
ALLOWED_TARGET = "zh-CN"
MIN_TEXT_LEN = 1
MAX_TEXT_LEN = 1500

MODEL_NAME = "hy-mt"
RESPONSE_MODEL = "HY-MT1.5-1.8B-Q4_K_M"
RESPONSE_BACKEND = "real"

PROMPT_PREFIX = (
    "将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释："
)


class UpstreamError(Exception):
    """Raised when the llama.cpp backend cannot be reached or misbehaves."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def fetch_upstream_models(port: int):
    """Read the upstream llama.cpp /v1/models payload for standalone mode."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=LLAMA_TIMEOUT)
    try:
        conn.request(
            "GET",
            "/v1/models",
            headers={"Accept": "application/json", "Connection": "close"},
        )
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read()
    except (socket.timeout, TimeoutError):
        raise UpstreamError("upstream timeout", status=504)
    except (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError):
        raise UpstreamError("upstream unavailable", status=503)
    except (OSError, http.client.HTTPException):
        raise UpstreamError("upstream unavailable", status=503)
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if status != 200:
        raise UpstreamError("upstream returned status %d" % status, status=502)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UpstreamError("upstream returned invalid JSON", status=502)
    if not isinstance(payload, dict):
        raise UpstreamError("upstream returned unexpected payload", status=502)
    return payload


def build_prompt(text: str) -> str:
    return PROMPT_PREFIX + "\n\n" + text


def build_payload(text: str) -> dict:
    return {
        "model": MODEL_NAME,
        "messages": [
            {"role": "user", "content": build_prompt(text)},
        ],
        "temperature": 0,
        "max_tokens": 1536,
        "stream": False,
    }


def call_upstream(port: int, text: str) -> str:
    """Call llama.cpp on 127.0.0.1:port and return the translated text.

    Raises UpstreamError with an appropriate HTTP status code for any
    non-success outcome.
    """
    payload = json.dumps(build_payload(text), ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=LLAMA_TIMEOUT)
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read()
    except (socket.timeout, TimeoutError):
        raise UpstreamError("upstream timeout", status=504)
    except (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError):
        raise UpstreamError("upstream unavailable", status=503)
    except (OSError, http.client.HTTPException):
        raise UpstreamError("upstream unavailable", status=503)
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if status != 200:
        raise UpstreamError("upstream returned status %d" % status, status=502)

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UpstreamError("upstream returned invalid JSON", status=502)

    if not isinstance(data, dict):
        raise UpstreamError("upstream returned unexpected payload", status=502)

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise UpstreamError("upstream returned no choices", status=502)

    first = choices[0]
    if not isinstance(first, dict):
        raise UpstreamError("upstream returned malformed choice", status=502)

    finish_reason = first.get("finish_reason")
    if finish_reason == "length":
        raise UpstreamError("upstream response truncated", status=502)
    if finish_reason != "stop":
        raise UpstreamError(
            "upstream did not finish normally: %r" % (finish_reason,), status=502
        )

    message = first.get("message")
    if not isinstance(message, dict):
        raise UpstreamError("upstream returned no message", status=502)

    content = message.get("content")
    if not isinstance(content, str) or content.strip() == "":
        raise UpstreamError("upstream returned empty translation", status=502)

    return content


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PAIR-Adapter/1.0"
    sys_version = ""

    # Silence default request logging on stderr, but never log request bodies.
    def log_message(self, format, *args):  # noqa: A002 - name fixed by base class
        return

    def handle(self):
        # An HTTP/1.1 client can close a pooled connection between requests.
        # On Windows this can be a reset rather than a clean end of stream.
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    # ---- helpers ---------------------------------------------------------

    def _expected_host(self) -> str:
        return "127.0.0.1:%d" % self.server.server_address[1]

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        return host.strip().lower() == self._expected_host().lower()

    def _origin_ok(self) -> bool:
        if "Origin" not in self.headers:
            return True
        origin = self.headers.get("Origin", "").strip()
        return origin == "" or origin.startswith(ALLOWED_ORIGIN_PREFIX)

    def _is_external_origin(self) -> bool:
        if "Origin" not in self.headers:
            return False
        origin = self.headers.get("Origin", "").strip()
        return origin != "" and not origin.startswith(ALLOWED_ORIGIN_PREFIX)

    def _manager(self):
        return getattr(self.server, "model_manager", None)

    def _asr_engine(self):
        return getattr(self.server, "asr_engine", None)

    def _asr_status(self) -> dict:
        engine = self._asr_engine()
        if engine is None:
            return {
                "available": False,
                "state": "unavailable",
                "languages": [],
                "session_active": False,
                "error": "ASR engine is not configured",
            }
        try:
            return engine.status()
        except Exception:
            return {
                "available": False,
                "state": "error",
                "languages": [],
                "session_active": False,
                "error": "ASR status unavailable",
            }

    def _health_payload(self, payload: dict) -> dict:
        result = dict(payload)
        result["asr"] = self._asr_status()
        return result

    def _model_label(self) -> str:
        return getattr(self.server, "model_label", RESPONSE_MODEL) or RESPONSE_MODEL

    def _content_type_json(self) -> bool:
        value = self.headers.get("Content-Type", "")
        return value.split(";", 1)[0].strip().lower() == "application/json"

    def _tr_header_ok(self) -> bool:
        return self.headers.get("X-PAI-TR", "").strip() == "1"

    def _send_json(self, status: int, obj: dict, close: bool = False) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # HEAD must not carry a body; other methods do.
        is_head = getattr(self, "command", None) == "HEAD"
        if close or is_head:
            # Do not let a keep-alive client reuse a connection whose request
            # body may be unread or partially read.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if is_head:
            return
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        if close:
            self._drain_unread_body_quietly()

    def _drain_unread_body_quietly(self) -> None:
        """Drain a small unread body before closing to avoid a Windows RST.

        Windows can discard an already-written error response if the socket is
        closed while request bytes are still unread.  This only drains a
        bounded Content-Length with a short timeout; errors are already sent.
        """
        if getattr(self, "_request_body_read", False):
            return
        if getattr(self, "command", None) != "POST":
            return
        length = self.headers.get("Content-Length")
        if length is None:
            return
        try:
            remaining = int(length)
        except ValueError:
            return
        if remaining <= 0 or remaining > 1024 * 1024:
            return
        old_timeout = None
        try:
            old_timeout = self.connection.gettimeout()
            self.connection.settimeout(0.1)
            while remaining > 0:
                chunk = self.rfile.read(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except Exception:
            pass
        finally:
            try:
                self.connection.settimeout(old_timeout)
            except Exception:
                pass

    def _send_error_json(
        self, status: int, code: str, message: str, close: bool = False
    ) -> None:
        # Error replies always close the connection so we never have to
        # re-read or discard a request body we may already have consumed.
        self._send_json(
            status, {"error": {"code": code, "message": message}}, close=True
        )

    def _send_model_error(self, exc: ModelError) -> None:
        self._send_error_json(exc.status, exc.code, str(exc), close=True)

    def _send_upstream_error(self, exc: UpstreamError) -> None:
        code = {
            503: "upstream_unavailable",
            504: "upstream_timeout",
            502: "upstream_error",
        }.get(exc.status, "upstream_error")
        self._send_error_json(exc.status, code, str(exc), close=True)

    def _reject(self, status: int, code: str, message: str) -> None:
        # Reply immediately and close; the body may already have been read
        # (e.g. invalid JSON), so draining again would block forever.
        self._send_error_json(status, code, message)

    def _drain_body(self) -> None:
        # Unused: error responses close the connection instead of draining.
        return

    def _read_json_body(self, max_bytes: int = MAX_BODY_BYTES):
        """Return (data, True) on success or (None, False) after replying."""
        length = self.headers.get("Content-Length")
        if length is None:
            self._reject(411, "length_required", "Content-Length required")
            return None, False
        try:
            n = int(length)
        except ValueError:
            self._reject(400, "bad_request", "invalid Content-Length")
            return None, False
        if n < 0:
            self._reject(400, "bad_request", "invalid Content-Length")
            return None, False
        if n > max_bytes:
            self._reject(413, "payload_too_large", "request body too large")
            return None, False

        try:
            raw = self.rfile.read(n) if n else b""
        except Exception:
            self._reject(400, "bad_request", "could not read body")
            return None, False
        self._request_body_read = True

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._reject(400, "invalid_json", "body must be valid JSON")
            return None, False
        if not isinstance(data, dict):
            self._reject(400, "invalid_json", "body must be a JSON object")
            return None, False
        return data, True

    # ---- HTTP methods ----------------------------------------------------

    def do_GET(self):
        if not self._host_ok():
            self._reject(403, "forbidden_host", "invalid Host header")
            return
        if self._is_external_origin():
            self._reject(403, "forbidden_origin", "origin not allowed")
            return
        path = self.path.split("?", 1)[0]
        if path == "/health":
            try:
                payload = self._build_health_payload()
            except ModelError as exc:
                self._send_model_error(exc)
                return
            self._send_json(200, payload)
            return
        if path == "/v1/glossary":
            self._handle_glossary_get()
            return
        if path == "/v1/models":
            manager = self._manager()
            if manager is not None:
                try:
                    health = manager.health()
                except ModelError as exc:
                    self._send_model_error(exc)
                    return
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": model,
                                "object": "model",
                                "owned_by": "local",
                            }
                            for model in ALLOWED_MODELS
                        ],
                        "active": health["model"],
                        "revision": health["revision"],
                    },
                )
                return
            try:
                payload = fetch_upstream_models(self.server.llama_port)
            except UpstreamError as exc:
                self._send_upstream_error(exc)
                return
            self._send_json(200, payload)
            return
        self._reject(404, "not_found", "not found")

    def do_POST(self):
        self._request_body_read = False
        if not self._host_ok():
            self._reject(403, "forbidden_host", "invalid Host header")
            return
        if self._is_external_origin():
            self._reject(403, "forbidden_origin", "origin not allowed")
            return
        path = self.path.split("?", 1)[0]
        if path == "/v1/model":
            self._handle_model_switch()
            return
        if path == "/v1/glossary":
            self._handle_glossary_set()
            return
        if path in ("/v1/asr/start", "/v1/asr/chunk", "/v1/asr/stop"):
            self._handle_asr(path)
            return
        if path != "/v1/translate":
            self._reject(404, "not_found", "not found")
            return
        self._handle_translate()

    def _build_health_payload(self) -> dict:
        manager = self._manager()
        if manager is not None:
            payload = manager.health()
        else:
            payload = {
                "status": "ok",
                "model": self._model_label(),
                "backend": RESPONSE_BACKEND,
            }
        return self._health_payload(payload)

    def _handle_model_switch(self):
        manager = self._manager()
        if manager is None:
            self._reject(
                503,
                "model_control_unavailable",
                "model switching is not available on this adapter",
            )
            return
        if not self._content_type_json():
            self._reject(
                415,
                "unsupported_media_type",
                "Content-Type must be application/json",
            )
            return
        if not self._tr_header_ok():
            self._reject(
                403,
                "forbidden_tr_header",
                "X-PAI-TR: 1 header required",
            )
            return
        data, ok = self._read_json_body()
        if not ok:
            return
        if set(data.keys()) - {"model"}:
            self._reject(
                400, "invalid_request", "body must contain only the model field"
            )
            return
        model = data.get("model")
        if not isinstance(model, str) or model not in ALLOWED_MODELS:
            self._reject(
                400, "invalid_model", "model is not in the allowed whitelist"
            )
            return
        try:
            payload = manager.switch(model)
        except ModelError as exc:
            self._send_model_error(exc)
            return
        self._send_json(200, self._health_payload(payload))

    def _require_asr_headers(self) -> bool:
        if not self._content_type_json():
            self._reject(
                415,
                "unsupported_media_type",
                "Content-Type must be application/json",
            )
            return False
        if not self._tr_header_ok():
            self._reject(
                403,
                "forbidden_tr_header",
                "X-PAI-TR: 1 header required",
            )
            return False
        return True

    def _send_asr_error(self, exc: ASRError) -> None:
        self._send_error_json(exc.status, exc.code, str(exc), close=True)

    def _handle_asr(self, path: str):
        if not self._require_asr_headers():
            return
        engine = self._asr_engine()
        if engine is None:
            self._reject(503, "asr_unavailable", "local ASR is not available")
            return

        if path == "/v1/asr/start":
            data, ok = self._read_json_body()
            if not ok:
                return
            if set(data.keys()) - {"language"}:
                self._reject(
                    400, "invalid_request", "body must contain only the language field"
                )
                return
            language = data.get("language", "en")
            if not isinstance(language, str):
                self._reject(400, "invalid_language", "language must be a string")
                return
            try:
                result = engine.start(language)
            except ASRError as exc:
                self._send_asr_error(exc)
                return
            except Exception:
                self._reject(503, "asr_unavailable", "local ASR is not available")
                return
            self._send_json(200, result)
            return

        if path == "/v1/asr/chunk":
            data, ok = self._read_json_body(MAX_ASR_BODY_BYTES)
            if not ok:
                return
            if set(data.keys()) - {"session_id", "audio"}:
                self._reject(
                    400,
                    "invalid_request",
                    "body must contain only session_id and audio fields",
                )
                return
            session_id = data.get("session_id")
            audio_b64 = data.get("audio")
            if not isinstance(session_id, str) or not session_id:
                self._reject(400, "invalid_session", "session_id must be a non-empty string")
                return
            if len(session_id) > 128:
                self._reject(400, "invalid_session", "session_id is too long")
                return
            if not isinstance(audio_b64, str) or not audio_b64:
                self._reject(400, "invalid_audio", "audio must be a non-empty base64 string")
                return
            try:
                raw_audio = base64.b64decode(audio_b64, validate=True)
            except (binascii.Error, ValueError):
                self._reject(400, "invalid_audio", "audio must be valid base64")
                return
            if not raw_audio:
                self._reject(400, "invalid_audio", "audio chunk is empty")
                return
            if len(raw_audio) % 2:
                self._reject(400, "invalid_audio", "PCM16 audio length must be even")
                return
            if len(raw_audio) > MAX_ASR_AUDIO_BYTES:
                self._reject(413, "payload_too_large", "audio chunk is too large")
                return
            try:
                result = engine.chunk(session_id, raw_audio)
            except ASRError as exc:
                self._send_asr_error(exc)
                return
            except Exception:
                self._reject(502, "asr_inference_failed", "ASR inference failed")
                return
            self._send_json(200, result)
            return

        data, ok = self._read_json_body()
        if not ok:
            return
        if set(data.keys()) - {"session_id"}:
            self._reject(
                400, "invalid_request", "body must contain only the session_id field"
            )
            return
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            self._reject(400, "invalid_session", "session_id must be a non-empty string")
            return
        if len(session_id) > 128:
            self._reject(400, "invalid_session", "session_id is too long")
            return
        try:
            result = engine.stop(session_id)
        except ASRError as exc:
            self._send_asr_error(exc)
            return
        except Exception:
            self._reject(502, "asr_inference_failed", "ASR finalization failed")
            return
        self._send_json(200, result)

    def _glossary_path(self):
        return getattr(self.server, "glossary_path", None)

    def _handle_glossary_get(self):
        if self._manager() is None or self._glossary_path() is None:
            self._reject(
                503,
                "glossary_unavailable",
                "glossary storage is not available on this adapter",
            )
            return
        try:
            parsed = load_glossary(self._glossary_path())
        except GlossaryError as exc:
            self._reject(500, "glossary_invalid", str(exc))
            return
        except OSError:
            self._reject(500, "glossary_unreadable", "glossary file could not be read")
            return
        self._send_json(200, {"text": parsed["text"], "count": len(parsed["terms"])})

    def _handle_glossary_set(self):
        if self._manager() is None or self._glossary_path() is None:
            self._reject(
                503,
                "glossary_unavailable",
                "glossary storage is not available on this adapter",
            )
            return
        if not self._content_type_json():
            self._reject(
                415,
                "unsupported_media_type",
                "Content-Type must be application/json",
            )
            return
        if not self._tr_header_ok():
            self._reject(
                403,
                "forbidden_tr_header",
                "X-PAI-TR: 1 header required",
            )
            return
        data, ok = self._read_json_body()
        if not ok:
            return
        if set(data.keys()) - {"text"}:
            self._reject(400, "invalid_request", "body must contain only the text field")
            return
        text = data.get("text")
        if not isinstance(text, str):
            self._reject(400, "invalid_text", "text must be a string")
            return
        try:
            parsed = save_glossary(self._glossary_path(), text)
        except GlossaryError as exc:
            self._reject(400, "invalid_glossary", str(exc))
            return
        except OSError:
            self._reject(500, "glossary_unwritable", "glossary file could not be written")
            return
        self._send_json(200, {"text": parsed["text"], "count": len(parsed["terms"])})

    def _handle_translate(self):
        data, ok = self._read_json_body()
        if not ok:
            return

        text = data.get("text")
        if not isinstance(text, str):
            self._reject(400, "invalid_text", "text must be a string")
            return
        if len(text) < MIN_TEXT_LEN or len(text) > MAX_TEXT_LEN:
            self._reject(
                400, "invalid_text", "text must be 1-1500 characters"
            )
            return

        source = data.get("source")
        if source not in ALLOWED_SOURCE:
            self._reject(400, "invalid_source", "source must be en, ja or auto")
            return

        target = data.get("target")
        if target != ALLOWED_TARGET:
            self._reject(400, "invalid_target", "target must be zh-CN")
            return

        manager = self._manager()
        if manager is not None:
            if "revision" in data and not isinstance(data["revision"], str):
                self._reject(
                    400, "invalid_revision", "revision must be a string"
                )
                return
            revision = data.get("revision") if "revision" in data else None
            try:
                translation, model, current_revision = manager.translate(
                    text, revision, call_upstream
                )
            except ModelError as exc:
                self._send_model_error(exc)
                return
            except UpstreamError as exc:
                self._send_upstream_error(exc)
                return
            self._send_json(
                200,
                {
                    "translation": translation,
                    "model": model,
                    "backend": RESPONSE_BACKEND,
                    "revision": current_revision,
                },
            )
            return

        try:
            translation = call_upstream(self.server.llama_port, text)
        except UpstreamError as exc:
            self._send_upstream_error(exc)
            return

        self._send_json(
            200,
            {
                "translation": translation,
                "model": self._model_label(),
                "backend": RESPONSE_BACKEND,
            },
        )

    def do_PUT(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._method_not_allowed()

    def do_PATCH(self):
        self._method_not_allowed()

    def do_HEAD(self):
        self._method_not_allowed()

    def do_OPTIONS(self):
        self._method_not_allowed()

    def _method_not_allowed(self):
        # Never drain here: the request body may be large or streaming and
        # the connection is closed after the error reply anyway.
        self._send_error_json(
            405, "method_not_allowed", "method not allowed", close=True
        )


class AdapterServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        port: int,
        llama_port: int,
        model_manager=None,
        model_label: str | None = None,
        glossary_path=None,
        asr_engine=None,
    ):
        super().__init__(("127.0.0.1", port), Handler)
        self.llama_port = llama_port
        self.model_manager = model_manager
        self.model_label = model_label or RESPONSE_MODEL
        self.asr_engine = asr_engine if asr_engine is not None else ASREngine()
        if glossary_path is not None:
            self.glossary_path = Path(glossary_path)
        elif model_manager is not None:
            self.glossary_path = default_path()
        else:
            self.glossary_path = None

    def server_close(self):
        try:
            super().server_close()
        finally:
            engine = getattr(self, "asr_engine", None)
            if engine is not None:
                try:
                    engine.close()
                except Exception:
                    pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PAI-R local translation adapter")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--llama-port", type=int, required=True)
    parser.add_argument(
        "--model",
        default=None,
        help="response model label for standalone mode (does not change paths)",
    )
    parser.add_argument(
        "--asr-backend",
        default=None,
        help="transcribe.cpp backend for local ASR (default: vulkan)",
    )
    parser.add_argument(
        "--asr-model-dir",
        default=None,
        help="directory containing the local ASR GGUF models",
    )
    args = parser.parse_args(argv)

    if not (0 < args.port < 65536 and 0 < args.llama_port < 65536):
        parser.error("ports must be between 1 and 65535")
    model_label = None
    if args.model is not None:
        label = args.model.strip()
        if (
            not label
            or len(label) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in label)
        ):
            parser.error(
                "--model must be a non-empty printable label of at most 128 characters"
            )
        model_label = label

    asr_engine = ASREngine(
        model_dir=args.asr_model_dir,
        backend=args.asr_backend,
    )
    server = AdapterServer(
        args.port,
        args.llama_port,
        model_label=model_label,
        asr_engine=asr_engine,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

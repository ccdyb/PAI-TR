#!/usr/bin/env python3
"""Local in-memory speech recognition engine for PAI-R.

The HTTP adapter in server.py exposes this engine through /v1/asr/*.  Audio is
accepted as 16 kHz mono PCM16, converted to float32 in memory, and passed to
transcribe.cpp.  Nothing is written to disk: no raw audio, transcript history,
or request logs.

English uses Parakeet Unified EN 0.6B (native streaming).  Japanese is wired to
Cohere Transcribe Nano, whose non-streaming model is driven by a bounded
in-memory rolling window.  Models are loaded lazily and warmed up once before
the first session is reported ready.
"""

from __future__ import annotations

import array
import importlib.util
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16000
MAX_ASR_CHUNK_BYTES = 128 * 1024  # 128 KiB PCM16 ~= 4.096 seconds at 16 kHz.
MAX_WINDOW_SECONDS = 20
MIN_NONSTREAM_RUN_SAMPLES = 8000  # 0.5 seconds between windowed decodes.
WARMUP_SECONDS = 1.0

MODEL_SPECS = {
    "en": {
        "filename": "parakeet-unified-en-0.6b-Q8_0.gguf",
        "label": "parakeet-unified-en-0.6b-Q8_0",
        "stream_hint": True,
    },
    "ja": {
        "filename": "cohere-transcribe-2.0-nano-Q8_0.gguf",
        "label": "cohere-transcribe-2.0-nano-Q8_0",
        "stream_hint": False,
    },
}

ALLOWED_LANGUAGES = tuple(MODEL_SPECS)


class ASRError(Exception):
    """An ASR failure with an HTTP status and stable machine-readable code."""

    def __init__(self, message: str, status: int = 503, code: str = "asr_unavailable"):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class LoadedModel:
    language: str
    label: str
    path: Path
    backend: str
    model: object
    supports_streaming: bool
    load_ms: float
    warmup_ms: float


@dataclass
class ActiveSession:
    session_id: str
    language: str
    loaded: LoadedModel
    session: object
    stream: object | None
    window: array.array
    total_samples: int = 0
    last_run_samples: int = 0
    window_text: str = ""
    last_text: str = ""


def pcm16_to_float32(data: bytes, max_bytes: int = MAX_ASR_CHUNK_BYTES) -> array.array:
    """Convert little-endian PCM16 bytes to a 16 kHz float32 array."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ASRError("audio must be bytes", status=400, code="invalid_audio")
    raw = bytes(data)
    if not raw:
        raise ASRError("audio chunk is empty", status=400, code="invalid_audio")
    if len(raw) % 2:
        raise ASRError("PCM16 audio length must be even", status=400, code="invalid_audio")
    if len(raw) > max_bytes:
        raise ASRError("audio chunk is too large", status=413, code="payload_too_large")
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return array.array("f", (sample / 32768.0 for sample in samples))


def default_model_dir(base_dir: Path | None = None) -> Path:
    """Use the configured ASR directory or models/asr next to this module."""
    env_dir = os.environ.get("PAI_R_ASR_MODEL_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    base = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
    return base / "models" / "asr"


def default_backend() -> str:
    backend = os.environ.get("PAI_R_ASR_BACKEND", "").strip()
    return backend or "vulkan"


class ASREngine:
    """One-at-a-time local ASR sessions with lazy model loading and warmup."""

    def __init__(
        self,
        model_dir: str | os.PathLike | None = None,
        backend: str | None = None,
        model_factory=None,
        specs: dict | None = None,
    ):
        self.model_dir = Path(model_dir) if model_dir is not None else default_model_dir()
        self.backend = (backend or default_backend()).strip() or "vulkan"
        self._model_factory = model_factory
        self._specs = specs or MODEL_SPECS
        self._op_lock = threading.RLock()
        self._meta_lock = threading.Lock()
        self._module = None
        self._module_error = None
        self._model_factory_callable = None
        self._models: dict[str, LoadedModel] = {}
        self._active: ActiveSession | None = None
        self._state = "idle"
        self._last_error: str | None = None

    # ---- status / configuration -----------------------------------------

    def _runtime_available(self) -> bool:
        if self._model_factory is not None:
            return True
        if self._module_error:
            return False
        if self._module is not None:
            return True
        try:
            return importlib.util.find_spec("transcribe_cpp") is not None
        except (ImportError, ValueError):
            return False

    def _path_for(self, language: str) -> Path:
        return self.model_dir / self._specs[language]["filename"]

    def available_languages(self) -> list[str]:
        runtime = self._runtime_available()
        result = []
        for language in self._specs:
            if runtime and self._path_for(language).is_file():
                result.append(language)
        return result

    def status(self) -> dict:
        languages = self.available_languages()
        with self._meta_lock:
            loaded = dict(self._models)
            active = self._active
            state = self._state
            last_error = self._last_error
        if last_error:
            state = "error"
        elif active is not None:
            state = "active"
        elif state == "loading":
            state = "loading"
        elif loaded:
            state = "ready"
        elif languages:
            state = "idle"
        else:
            state = "unavailable"

        default_language = "en" if "en" in languages else (languages[0] if languages else "en")
        loaded_default = loaded.get(default_language)
        current_label = (
            loaded_default.label
            if loaded_default is not None
            else self._specs[default_language]["label"]
        )
        if active is not None:
            current_label = active.loaded.label

        models = {}
        for language, spec in self._specs.items():
            loaded_model = loaded.get(language)
            model_available = language in languages
            models[language] = {
                "label": loaded_model.label if loaded_model else spec["label"],
                "available": model_available,
                "loaded": loaded_model is not None,
                "warmed": bool(loaded_model is not None and loaded_model.warmup_ms >= 0),
                "supports_streaming": (
                    loaded_model.supports_streaming
                    if loaded_model is not None
                    else bool(spec.get("stream_hint", False))
                ),
                "backend": loaded_model.backend if loaded_model else self.backend,
            }

        warmed = any(
            language in loaded for language in self._specs
        )
        return {
            "available": bool(languages),
            "state": state,
            "languages": languages,
            "default_language": default_language,
            "model": current_label,
            "backend": self.backend,
            "warmed": warmed,
            "session_active": active is not None,
            "language": active.language if active is not None else None,
            "error": last_error,
            "models": models,
        }

    # ---- model loading / warmup -----------------------------------------

    def _ensure_runtime(self):
        if self._model_factory is not None:
            if self._model_factory_callable is None:
                def factory(path, backend):
                    return self._model_factory(path, backend)

                self._model_factory_callable = factory
            return
        if self._model_factory_callable is not None:
            return
        try:
            import transcribe_cpp  # noqa: F401 - imported lazily on first start.
        except Exception as exc:
            self._module_error = type(exc).__name__
            raise ASRError(
                "local ASR runtime is unavailable",
                status=503,
                code="asr_unavailable",
            )
        self._module = transcribe_cpp
        try:
            # Silence native model/decoder logging; request/audio text never
            # goes through this callback.
            transcribe_cpp.set_log_callback(None)
        except Exception:
            pass

        def factory(path, backend):
            return transcribe_cpp.Model(str(path), backend=backend)

        self._model_factory_callable = factory

    @staticmethod
    def _supports_streaming(model) -> bool:
        capabilities = getattr(model, "capabilities", None)
        return bool(getattr(capabilities, "supports_streaming", False))

    def _warmup(self, model, language: str, supports_streaming: bool) -> float:
        start = time.perf_counter()
        samples = int(SAMPLE_RATE * WARMUP_SECONDS)
        silence = array.array("f", [0.0]) * samples
        session = model.session()
        try:
            if supports_streaming:
                stream = session.stream(language=language)
                try:
                    step = 2560  # 160 ms
                    for offset in range(0, len(silence), step):
                        stream.feed(silence[offset:offset + step])
                    stream.finalize()
                    stream.text()
                finally:
                    stream.reset()
            else:
                session.run(silence, timestamps="none", language=language)
        finally:
            session.close()
        return time.perf_counter() - start

    def _load_model(self, language: str) -> LoadedModel:
        existing = self._models.get(language)
        if existing is not None:
            return existing
        self._ensure_runtime()
        path = self._path_for(language)
        if not path.is_file():
            raise ASRError(
                "ASR model file is missing",
                status=503,
                code="asr_unavailable",
            )
        load_start = time.perf_counter()
        model = None
        try:
            model = self._model_factory_callable(path, self.backend)
            load_ms = (time.perf_counter() - load_start) * 1000.0
            supports_streaming = self._supports_streaming(model)
            warmup_ms = self._warmup(model, language, supports_streaming) * 1000.0
        except ASRError:
            if model is not None:
                self._close_model_quietly(model)
            raise
        except Exception as exc:
            if model is not None:
                self._close_model_quietly(model)
            raise ASRError(
                "failed to load or warm up ASR model: %s" % type(exc).__name__,
                status=503,
                code="asr_unavailable",
            )
        loaded = LoadedModel(
            language=language,
            label=self._specs[language]["label"],
            path=path,
            backend=self.backend,
            model=model,
            supports_streaming=supports_streaming,
            load_ms=round(load_ms, 1),
            warmup_ms=round(warmup_ms, 1),
        )
        self._models[language] = loaded
        return loaded

    @staticmethod
    def _close_model_quietly(model) -> None:
        try:
            close = getattr(model, "close", None)
            if callable(close):
                close()
        except Exception:
            pass

    # ---- session lifecycle ----------------------------------------------

    def _end_active(self, finalize: bool) -> dict | None:
        """End the current session.  Caller must hold _op_lock."""
        active = self._active
        if active is None:
            return None
        self._active = None
        result = None
        try:
            result = self._finish_session(active, finalize=finalize)
        except Exception:
            result = None
        finally:
            try:
                active.session.close()
            except Exception:
                pass
            loaded = active.loaded
            with self._meta_lock:
                self._state = "ready" if loaded is not None else "idle"
        return result

    def _finish_session(self, active: ActiveSession, finalize: bool) -> dict:
        text = active.last_text
        committed = active.last_text
        tentative = ""
        if active.stream is not None:
            try:
                if finalize:
                    active.stream.finalize()
                tx = active.stream.text() if finalize else None
                if tx is not None:
                    text = (tx.display or "").strip()
                    committed = text
                    tentative = ""
            except Exception as exc:
                raise ASRError(
                    "ASR finalization failed",
                    status=502,
                    code="asr_inference_failed",
                ) from exc
            finally:
                try:
                    active.stream.reset()
                except Exception:
                    pass
            if not finalize:
                committed = ""
                tentative = ""
        else:
            if finalize and len(active.window) > 0:
                if active.total_samples != active.last_run_samples or not active.last_text:
                    try:
                        result = active.session.run(
                            active.window,
                            timestamps="none",
                            language=active.language,
                        )
                        text = (getattr(result, "text", "") or "").strip()
                        active.window_text = text
                    except Exception as exc:
                        raise ASRError(
                            "ASR finalization failed",
                            status=502,
                            code="asr_inference_failed",
                        ) from exc
                else:
                    text = active.window_text or active.last_text
                committed = text
                tentative = ""
        return {
            "session_id": active.session_id,
            "language": active.language,
            "text": text,
            "committed": committed,
            "tentative": tentative,
            "final": bool(finalize),
        }

    def start(self, language: str = "en") -> dict:
        if not isinstance(language, str) or language not in self._specs:
            raise ASRError(
                "language must be one of: %s" % ", ".join(self._specs),
                status=400,
                code="unsupported_language",
            )
        with self._op_lock:
            self._end_active(finalize=False)
            with self._meta_lock:
                self._state = "loading"
                self._last_error = None
            try:
                loaded = self._load_model(language)
                session = loaded.model.session()
                stream = session.stream(language=language) if loaded.supports_streaming else None
                active = ActiveSession(
                    session_id=secrets.token_hex(12),
                    language=language,
                    loaded=loaded,
                    session=session,
                    stream=stream,
                    window=array.array("f"),
                )
                with self._meta_lock:
                    self._active = active
                    self._state = "active"
                return {
                    "session_id": active.session_id,
                    "language": language,
                    "model": loaded.label,
                    "backend": loaded.backend,
                    "supports_streaming": loaded.supports_streaming,
                    "warmed": True,
                    "load_ms": loaded.load_ms,
                    "warmup_ms": loaded.warmup_ms,
                }
            except ASRError as exc:
                with self._meta_lock:
                    self._state = "error"
                    self._last_error = str(exc)
                raise
            except Exception as exc:
                with self._meta_lock:
                    self._state = "error"
                    self._last_error = "failed to start ASR session"
                raise ASRError(
                    "failed to start ASR session",
                    status=503,
                    code="asr_unavailable",
                ) from exc

    def chunk(self, session_id: str, pcm16: bytes) -> dict:
        if not isinstance(session_id, str) or not session_id:
            raise ASRError("session_id is required", status=400, code="invalid_request")
        floats = pcm16_to_float32(pcm16)
        with self._op_lock:
            active = self._active
            if active is None or active.session_id != session_id:
                raise ASRError("ASR session not found", status=404, code="session_not_found")
            try:
                if active.stream is not None:
                    active.stream.feed(floats)
                    tx = active.stream.text()
                    text = (tx.display or "").strip()
                    committed = (tx.committed or "").strip()
                    tentative = (tx.tentative or "").strip()
                    active.last_text = text
                    return {
                        "session_id": session_id,
                        "language": active.language,
                        "text": text,
                        "committed": committed,
                        "tentative": tentative,
                        "final": False,
                    }

                active.window.extend(floats)
                max_samples = SAMPLE_RATE * MAX_WINDOW_SECONDS
                if len(active.window) > max_samples:
                    del active.window[: len(active.window) - max_samples]
                active.total_samples += len(floats)
                if (
                    active.total_samples - active.last_run_samples
                    >= MIN_NONSTREAM_RUN_SAMPLES
                ):
                    result = active.session.run(
                        active.window,
                        timestamps="none",
                        language=active.language,
                    )
                    active.last_run_samples = active.total_samples
                    active.window_text = (getattr(result, "text", "") or "").strip()
                    active.last_text = active.window_text
                return {
                    "session_id": session_id,
                    "language": active.language,
                    "text": active.last_text,
                    "committed": "",
                    "tentative": active.last_text,
                    "final": False,
                }
            except ASRError:
                raise
            except Exception as exc:
                self._end_active(finalize=False)
                with self._meta_lock:
                    self._state = "error"
                    self._last_error = "ASR inference failed"
                raise ASRError(
                    "ASR inference failed",
                    status=502,
                    code="asr_inference_failed",
                ) from exc

    def stop(self, session_id: str) -> dict:
        if not isinstance(session_id, str) or not session_id:
            raise ASRError("session_id is required", status=400, code="invalid_request")
        with self._op_lock:
            active = self._active
            if active is None or active.session_id != session_id:
                raise ASRError("ASR session not found", status=404, code="session_not_found")
            try:
                result = self._finish_session(active, finalize=True)
            except ASRError:
                self._active = None
                try:
                    active.session.close()
                except Exception:
                    pass
                with self._meta_lock:
                    self._state = "error"
                    self._last_error = "ASR finalization failed"
                raise
            self._active = None
            try:
                active.session.close()
            except Exception:
                pass
            with self._meta_lock:
                self._state = "ready" if self._models else "idle"
            return result

    def close(self) -> None:
        with self._op_lock:
            self._end_active(finalize=False)
            for loaded in list(self._models.values()):
                self._close_model_quietly(loaded.model)
            self._models.clear()
            with self._meta_lock:
                self._state = "idle"

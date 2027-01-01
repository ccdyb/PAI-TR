#!/usr/bin/env python3
"""Single-process llama-server lifecycle manager for PAI-R.

Only the two fixed model stems in ALLOWED_MODELS are accepted.  The manager
serializes model switches and upstream translations behind one lock and keeps
at most one llama-server process alive at a time.
"""

from __future__ import annotations

import http.client
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time

from windows_job import WindowsJob, WindowsJobError

DEFAULT_MODEL = "Hy-MT3-1.8B-Q4_K_M"
TRIAL_MODEL = "HY-MT1.5-1.8B-Q4_K_M"
ALLOWED_MODELS = (DEFAULT_MODEL, TRIAL_MODEL)

LLAMA_HOST = "127.0.0.1"
LLAMA_HEALTH_TIMEOUT = 300.0
LLAMA_POLL_INTERVAL = 0.5
LLAMA_STOP_TIMEOUT = 10.0
LLAMA_PROBE_TIMEOUT = 2.0

GPU_BACKEND = "gpu"
CPU_BACKEND = "cpu"
BACKENDS = (GPU_BACKEND, CPU_BACKEND)
CUDA_FLAVOR = "cuda"
VULKAN_FLAVOR = "vulkan"
_SOFTWARE_GPU_MARKERS = (
    "llvmpipe",
    "swiftshader",
    "microsoft basic render driver",
)
# All model layers are offloaded on the GPU backend; llama.cpp clamps this to
# the model's layer count (33/33 for Hy-MT 1.8B on the RTX 5060 Laptop GPU).
GPU_OFFLOAD_LAYERS = 99
CPU_OFFLOAD_LAYERS = 0

# Environment variable that forces the CPU path ("1", "true", "cpu", "0",
# "false", "gpu" ...).  ``None`` means "not set" -> default GPU-first policy.
DEVICE_ENV = "PAI_R_DEVICE"


def parse_force_cpu_flag(value: str | None) -> bool:
    """Interpret a forced-CPU flag value; empty/None means not forced."""
    if value is None:
        return False
    text = str(value).strip().lower()
    if text in ("", "0", "false", "no", "off", "gpu", "auto", "cuda", "vulkan"):
        return False
    if text in ("1", "true", "yes", "on", "cpu", "force-cpu", "force_cpu"):
        return True
    raise ValueError("unknown forced CPU value: %r" % (value,))


def build_llama_args(
    port: int,
    *,
    device: str = CPU_BACKEND,
    log_file: str | None = None,
) -> list[str]:
    """Fixed offline/no-ui loopback arguments for llama-server.

    ``device="gpu"`` offloads every model layer to the GPU; ``device="cpu"``
    keeps the original ``-ngl 0`` CPU path.  When ``log_file`` is given the
    server writes its log there instead of discarding it, so the actual
    backend can be confirmed from the startup log.  Log verbosity 4 is
    required: the default level 3 omits ``offloaded N/N layers to GPU``.
    """
    if device not in BACKENDS:
        raise ValueError("unknown llama device %r" % (device,))
    ngl = GPU_OFFLOAD_LAYERS if device == GPU_BACKEND else CPU_OFFLOAD_LAYERS
    args = [
        "--offline",
        "--no-ui",
        "--host",
        LLAMA_HOST,
        "--port",
        str(port),
        "-a",
        "hy-mt",
        "-t",
        "6",
        "-np",
        "1",
        "-c",
        "4096",
        "-ngl",
        str(ngl),
    ]
    if log_file:
        args.extend(["-lv", "4", "--log-file", log_file])
    else:
        args.append("--log-disable")
    return args


def _scan_log_file(path: str | None, offset: int = 0) -> str:
    """Return the log text written after ``offset`` (empty on any error)."""
    if not path:
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(16 * 1024 * 1024)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _file_size(path: str | None) -> int:
    if not path:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def gpu_loaded_from_log(text: str) -> bool:
    """True when a llama-server startup log shows the model ran on CUDA or Vulkan."""
    device_line: bool | None = None
    offloaded = False
    for line in text.splitlines():
        if "offloaded" in line and "layer" in line:
            # e.g. "load_tensors: offloaded 33/33 layers to GPU"
            parts = line.replace("/", " ").split()
            numbers = [p for p in parts if p.isdigit()]
            if (
                "GPU" in line
                and len(numbers) >= 2
                and int(numbers[0]) > 0
                and numbers[0] == numbers[1]
            ):
                offloaded = True
        if "using device CUDA" in line or "using device Vulkan" in line:
            device_line = True
        elif "> no usable GPU" in line.lower():
            device_line = False
    if device_line is None:
        return offloaded
    return device_line and offloaded


class ModelError(Exception):
    """Base error with an HTTP status and stable machine-readable code."""

    status = 503
    code = "model_unavailable"

    def __init__(
        self,
        message: str,
        status: int | None = None,
        code: str | None = None,
    ):
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


class InvalidModelError(ModelError):
    def __init__(self, message: str = "model is not in the allowed whitelist"):
        super().__init__(message, status=400, code="invalid_model")


class ModelFileMissingError(ModelError):
    def __init__(self, message: str = "model file is missing"):
        super().__init__(message, status=404, code="model_file_missing")


class ModelStartError(ModelError):
    def __init__(
        self,
        message: str,
        status: int = 503,
        code: str = "model_start_failed",
    ):
        super().__init__(message, status=status, code=code)


class ModelUnavailableError(ModelError):
    def __init__(self, message: str = "active model is not running"):
        super().__init__(message, status=503, code="model_unavailable")


class RevisionMismatchError(ModelError):
    def __init__(self, message: str = "revision does not match active model"):
        super().__init__(message, status=409, code="revision_mismatch")


def _new_revision() -> str:
    # Opaque to clients; a fresh value is generated for every successful
    # startup or model switch.
    return secrets.token_urlsafe(18)


def _port_open(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


class ModelManager:
    """Own exactly one llama-server child process and switch it safely."""

    def __init__(
        self,
        llama_port: int,
        *,
        base_dir: str | None = None,
        llama_exe: str | None = None,
        models_dir: str | None = None,
        health_timeout: float = LLAMA_HEALTH_TIMEOUT,
        poll_interval: float = LLAMA_POLL_INTERVAL,
        stop_timeout: float = LLAMA_STOP_TIMEOUT,
        probe_timeout: float = LLAMA_PROBE_TIMEOUT,
        command_builder=None,
        force_cpu: bool | None = None,
        gpu_llama_exe: str | None = None,
        vulkan_llama_exe: str | None = None,
        cpu_llama_exe: str | None = None,
        gpu_probe_timeout: float | None = None,
    ):
        if not 0 < int(llama_port) < 65536:
            raise ValueError("llama_port must be between 1 and 65535")
        base = os.path.abspath(
            base_dir or os.path.dirname(os.path.abspath(__file__))
        )
        fallback_exe = os.path.abspath(
            llama_exe or os.path.join(base, "llama", "llama-server.exe")
        )
        gpu_exe = os.path.abspath(
            gpu_llama_exe or os.path.join(base, "llama-cuda", "llama-server.exe")
        )
        vulkan_exe = os.path.abspath(
            vulkan_llama_exe
            or os.path.join(base, "llama-vulkan", "llama-server.exe")
        )
        cpu_exe = os.path.abspath(cpu_llama_exe) if cpu_llama_exe else fallback_exe
        self.base_dir = base
        self.llama_port = int(llama_port)
        self.gpu_llama_exe = gpu_exe
        self.vulkan_llama_exe = vulkan_exe
        self.cpu_llama_exe = cpu_exe
        # Backwards compatible attribute: the CPU (fallback) executable.
        self.llama_exe = cpu_exe
        self.models_dir = os.path.abspath(
            models_dir or os.path.join(base, "models")
        )
        self.health_timeout = float(health_timeout)
        self.poll_interval = float(poll_interval)
        self.stop_timeout = float(stop_timeout)
        self.probe_timeout = float(probe_timeout)
        self.command_builder = command_builder
        if force_cpu is None:
            try:
                force_cpu = parse_force_cpu_flag(os.environ.get(DEVICE_ENV))
            except ValueError as exc:
                raise ValueError("invalid %s: %s" % (DEVICE_ENV, exc)) from exc
        self.force_cpu = bool(force_cpu)
        self.gpu_probe_timeout = float(
            gpu_probe_timeout
            if gpu_probe_timeout is not None
            else max(30.0, min(120.0, self.health_timeout))
        )

        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._job: WindowsJob | None = None
        self._running = False
        self.current_model: str | None = None
        self.revision: str | None = None
        self.last_startup_error: str | None = None
        # Last GPU attempt failure (reason) when it fell back to CPU.
        self.last_gpu_error: str | None = None
        # Actual backend of the running process: "gpu", "cpu" or None.
        self.active_backend: str | None = None
        # Active GPU flavor when active_backend == "gpu": "cuda", "vulkan", or None.
        self.active_gpu_backend: str | None = None
        self._current_gpu_exe: str | None = None
        self._log_path: str | None = None
        self._uses_fake_spawner = False
        # Injected for tests: () -> bool, False means "no usable GPU device".
        self.gpu_check = self._probe_gpu_device
        self.vulkan_check = self._probe_vulkan_device

    # ---- backend selection ------------------------------------------------

    def _probe_device_exe(self, exe: str, prefix: str) -> bool:
        """Run ``llama-server --list-devices`` and look for a hardware GPU."""
        if not os.path.isfile(exe):
            return False
        try:
            result = subprocess.run(
                [exe, "--list-devices"],
                cwd=self.base_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if os.name == "nt"
                else 0,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        if result.returncode != 0:
            return False
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith(prefix) and ":" in stripped:
                lower = stripped.lower()
                if any(marker in lower for marker in _SOFTWARE_GPU_MARKERS):
                    continue
                return True
        return False

    def _probe_gpu_device(self) -> bool:
        """Run ``llama-cuda\\llama-server --list-devices`` for a CUDA device."""
        return self._probe_device_exe(self.gpu_llama_exe, "CUDA")

    def _probe_vulkan_device(self) -> bool:
        """Run ``llama-vulkan\\llama-server --list-devices`` for a Vulkan GPU."""
        return self._probe_device_exe(self.vulkan_llama_exe, "Vulkan")

    def _gpu_candidates(self) -> list[tuple[str, str]]:
        """Available GPU builds in priority order: CUDA first, then Vulkan."""
        candidates: list[tuple[str, str]] = []
        if os.path.isfile(self.gpu_llama_exe):
            candidates.append((CUDA_FLAVOR, self.gpu_llama_exe))
        if os.path.isfile(self.vulkan_llama_exe) and os.path.normcase(
            self.vulkan_llama_exe
        ) != os.path.normcase(self.gpu_llama_exe):
            candidates.append((VULKAN_FLAVOR, self.vulkan_llama_exe))
        return candidates

    def backend_order(self) -> list[str]:
        """Return the backends to try in order for the next model start."""
        if self.command_builder is not None:
            # Tests inject a fake llama command; no real GPU is involved.
            return [CPU_BACKEND]
        if self.force_cpu:
            return [CPU_BACKEND]
        if not self._gpu_candidates():
            return [CPU_BACKEND]
        if not os.path.isfile(self.cpu_llama_exe):
            # Without a CPU fallback the GPU path is still worth trying.
            return [GPU_BACKEND]
        return [GPU_BACKEND, CPU_BACKEND]

    def _llama_exe_for(self, backend: str) -> str:
        if backend == GPU_BACKEND:
            return self._current_gpu_exe or self.gpu_llama_exe
        return self.cpu_llama_exe

    def _active_exe_locked(self) -> str:
        """Executable of the currently running llama-server process."""
        proc = self._proc
        if proc is not None and proc.args:
            first = proc.args[0] if isinstance(proc.args, (list, tuple)) else None
            if isinstance(first, str):
                return first
        if self.command_builder is not None:
            return self.llama_exe
        return self._llama_exe_for(self.active_backend or CPU_BACKEND)

    # ---- validation and command construction ----------------------------

    def _model_path(self, model: str) -> str:
        if not isinstance(model, str) or model not in ALLOWED_MODELS:
            raise InvalidModelError("unknown model %r" % (model,))
        return os.path.join(self.models_dir, model + ".gguf")

    def _validate_target(self, model: str) -> str:
        path = self._model_path(model)
        if not os.path.isfile(path):
            raise ModelFileMissingError(
                "model file missing: %s" % os.path.basename(path)
            )
        return path

    def _build_command(
        self, model_path: str, backend: str = CPU_BACKEND
    ) -> list[str]:
        if self.command_builder is not None:
            command = self.command_builder(model_path)
            if not isinstance(command, (list, tuple)) or not command:
                raise ModelStartError("invalid llama command from builder")
            return [str(part) for part in command]
        exe = self._llama_exe_for(backend)
        if not os.path.isfile(exe):
            raise ModelStartError(
                "llama executable missing: %s"
                % os.path.relpath(exe, self.base_dir),
                status=503,
                code="llama_executable_missing",
            )
        args = build_llama_args(
            self.llama_port, device=backend, log_file=self._log_path
        )
        return [exe, "-m", model_path, *args]

    def _ensure_job_locked(self) -> WindowsJob:
        if self._job is None:
            try:
                self._job = WindowsJob()
            except WindowsJobError as exc:
                raise ModelStartError(
                    "could not create Windows job object: %s" % exc,
                    status=503,
                    code="model_job_failed",
                ) from exc
        return self._job

    # ---- process helpers ------------------------------------------------

    def _process_alive_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _terminate_process(self, proc: subprocess.Popen | None) -> None:
        # Close only the job we created. A replacement gets its own job,
        # including on a failed switch followed by rollback.
        job, self._job = self._job, None
        if job is not None:
            job.close()
        if proc is None or proc.poll() is not None:
            return
        try:
            if job is None:
                proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=self.stop_timeout)
            return
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=self.stop_timeout)
        except Exception:
            pass

    def _stop_current_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._running = False
        self.active_backend = None
        self.active_gpu_backend = None
        self._current_gpu_exe = None
        self._terminate_process(proc)

    def _llama_health_ok(self) -> bool:
        try:
            conn = http.client.HTTPConnection(
                LLAMA_HOST, self.llama_port, timeout=self.probe_timeout
            )
            try:
                conn.request(
                    "GET",
                    "/health",
                    headers={"Accept": "application/json", "Connection": "close"},
                )
                resp = conn.getresponse()
                resp.read()
                return resp.status == 200
            finally:
                conn.close()
        except (OSError, http.client.HTTPException):
            return False

    def _spawn_locked(self, model_path: str, backend: str) -> subprocess.Popen:
        command = self._build_command(model_path, backend)
        return self._spawn_command_locked(command)

    def _spawn_command_locked(self, command: list[str]) -> subprocess.Popen:
        kwargs = {
            "cwd": self.base_dir,
            "stdin": subprocess.DEVNULL,
            # llama.cpp still mirrors -lv 4 logs to stderr; keep the launcher
            # window quiet and rely on --log-file for GPU verification.
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
            job = self._ensure_job_locked()
            try:
                return job.spawn(command, **kwargs)
            except WindowsJobError as exc:
                raise ModelStartError(
                    "could not bind llama-server to Windows job: %s" % exc,
                    status=503,
                    code="model_job_failed",
                ) from exc
            except OSError as exc:
                raise ModelStartError(
                    "could not start llama-server: %s" % exc,
                    status=503,
                    code="model_start_failed",
                ) from exc
        try:
            return subprocess.Popen(command, **kwargs)
        except OSError as exc:
            raise ModelStartError(
                "could not start llama-server: %s" % exc,
                status=503,
                code="model_start_failed",
            ) from exc

    def _wait_port_free_locked(self) -> None:
        # Never mistake another listener (or a dying previous process) on
        # the llama port for our freshly started model.
        wait_deadline = time.monotonic() + min(2.0, self.stop_timeout)
        while _port_open(LLAMA_HOST, self.llama_port):
            if time.monotonic() >= wait_deadline:
                raise ModelStartError(
                    "llama port %d is already in use" % self.llama_port,
                    status=503,
                    code="llama_port_in_use",
                )
            time.sleep(0.05)

    def _prepare_log_file_locked(self) -> int:
        """Create/truncate the per-start llama log; return the read offset.

        The file is emptied so the server's new startup log starts at
        offset 0.
        """
        if self.command_builder is not None:
            return 0
        if self._uses_fake_spawner:
            # Tests replace _spawn_locked with a fake; their fake server
            # receives the same --log-file option and truncates/writes it.
            if not self._log_path:
                fd, path = tempfile.mkstemp(prefix="pai-r-test-", suffix=".log")
                os.close(fd)
                self._log_path = path
            return 0
        if not self._log_path:
            try:
                fd, path = tempfile.mkstemp(prefix="pai-r-llama-", suffix=".log")
                os.close(fd)
                self._log_path = path
            except OSError:
                self._log_path = None
                return 0
        try:
            with open(self._log_path, "wb"):
                pass
        except OSError:
            pass
        return 0

    def _start_backend_locked(self, model_path: str, backend: str) -> None:
        """Spawn one llama-server and wait until it reports healthy.

        Returns the offset of the previous log content (the server writes
        its startup log after it).  Any failure terminates the process.
        """
        proc: subprocess.Popen | None = None
        log_offset = self._prepare_log_file_locked()
        # Whether our process answered /health on its own port; only those
        # answers may be reported together with a llama log excerpt.
        own_server_ready = False
        # command_builder tests never pass --log-file; fake spawners do.
        with_log = self.command_builder is None
        try:
            self._wait_port_free_locked()
            proc = self._spawn_locked(model_path, backend)
            self._proc = proc
            self.active_backend = backend

            deadline = time.monotonic() + self.health_timeout
            while True:
                code = proc.poll()
                if code is not None:
                    raise ModelStartError(
                        "model process exited before ready (exit code %s)" % code,
                        status=503,
                        code="model_start_failed",
                    )
                if self._llama_health_ok() and proc.poll() is None:
                    own_server_ready = True
                    return log_offset
                if time.monotonic() >= deadline:
                    raise ModelStartError(
                        "model did not become ready in %.1f seconds"
                        % self.health_timeout,
                        status=504,
                        code="model_start_timeout",
                    )
                time.sleep(self.poll_interval)
        except ModelStartError as exc:
            self._terminate_process(proc)
            if self._proc is proc:
                self._proc = None
                self.active_backend = None
            self._running = False
            if not with_log:
                raise
            if backend == GPU_BACKEND and proc is not None:
                excerpt = self._log_excerpt(log_offset)
                if excerpt:
                    raise ModelStartError(
                        "%s [llama log: %s]" % (exc, excerpt),
                        status=exc.status,
                        code=exc.code,
                    ) from exc
            raise
        except BaseException:
            self._terminate_process(proc)
            if self._proc is proc:
                self._proc = None
                self.active_backend = None
            self._running = False
            raise

    def _log_excerpt(self, offset: int, limit: int = 300) -> str:
        """Last few warning/error lines of the GPU startup (else last lines)."""
        text = _scan_log_file(self._log_path, offset)
        lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            # llama.cpp log lines: "<time> <level-char> <component>: message"
            body = stripped.split(None, 2)
            level = body[1] if len(body) > 1 else ""
            if level in ("E", "W") or "error" in stripped.lower():
                lines.append(stripped)
        if not lines:
            lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return ""
        return " | ".join(lines[-3:])[-limit:]

    def _verify_gpu_loaded_locked(self, log_offset: int) -> None:
        """Confirm from the startup log that the GPU server really used CUDA.

        llama.cpp always loads the CUDA backend from ggml-cuda.dll before the
        server reports ready, so a CUDA build that reports ready with an
        empty or CPU-only log means the layers were not offloaded.
        """
        if self.command_builder is not None or os.name != "nt":
            return
        if not self._log_path or not os.path.isfile(self._log_path):
            raise ModelStartError(
                "CUDA build produced no startup log; GPU offload not confirmed",
                status=503,
                code="gpu_not_used",
            )
        text = _scan_log_file(self._log_path, log_offset)
        if not text or not gpu_loaded_from_log(text):
            raise ModelStartError(
                "CUDA build reported no GPU offload in its startup log",
                status=503,
                code="gpu_not_used",
            )

    def _start_locked(self, model_path: str) -> None:
        """Start the model on the best available backend.

        Order: GPU (CUDA llama-server, then Vulkan llama-server, each with all
        layers offloaded) then the existing CPU llama-server.  A forced CPU
        setting or missing GPU builds go straight to CPU.  Any GPU failure is
        recorded in ``last_gpu_error`` and the next candidate / CPU path is
        tried.
        """
        self.last_gpu_error = None
        order = self.backend_order()
        if not order:
            raise ModelStartError("no llama backend is available", status=503)
        errors: list[tuple[str, ModelStartError]] = []
        for backend in order:
            if backend == GPU_BACKEND:
                gpu_errors: list[ModelStartError] = []
                for flavor, exe in self._gpu_candidates():
                    self._current_gpu_exe = exe
                    try:
                        check_fn = (
                            self.gpu_check
                            if flavor == CUDA_FLAVOR
                            else self.vulkan_check
                        )
                        if not check_fn():
                            label = "CUDA" if flavor == CUDA_FLAVOR else "Vulkan"
                            raise ModelStartError(
                                "%s llama-server reports no usable GPU device" % label,
                                status=503,
                                code="gpu_unavailable",
                            )
                        log_offset = self._start_backend_locked(
                            model_path, GPU_BACKEND
                        )
                        try:
                            self._verify_gpu_loaded_locked(log_offset)
                        except ModelStartError:
                            # The GPU process is up but does not offload layers;
                            # stop it before trying the next backend.
                            self._stop_current_locked()
                            raise
                        self.active_backend = GPU_BACKEND
                        self.active_gpu_backend = flavor
                        self.last_gpu_error = None
                        return
                    except ModelStartError as exc:
                        gpu_errors.append(exc)
                        self._current_gpu_exe = None
                        continue
                if gpu_errors:
                    combined = (
                        gpu_errors[0]
                        if len(gpu_errors) == 1
                        else ModelStartError(
                            "; ".join(str(e) for e in gpu_errors),
                            status=503,
                            code="gpu_unavailable",
                        )
                    )
                    errors.append((GPU_BACKEND, combined))
                    self.last_gpu_error = str(combined)
                continue
            try:
                self._current_gpu_exe = None
                self._start_backend_locked(model_path, backend)
                self.active_backend = backend
                self.active_gpu_backend = None
                return
            except ModelStartError as exc:
                errors.append((backend, exc))
                continue
        if len(errors) == 1:
            raise errors[0][1]
        raise ModelStartError(
            "all backends failed (%s)"
            % "; ".join("%s: %s" % (backend, exc) for backend, exc in errors),
            status=503,
            code="model_start_failed",
        )

    def _ensure_active_locked(self) -> None:
        if (
            not self._running
            or self.current_model is None
            or self.revision is None
            or not self._process_alive_locked()
        ):
            raise ModelUnavailableError()

    def _health_locked(self) -> dict:
        self._ensure_active_locked()
        backend = self.active_backend or CPU_BACKEND
        payload = {
            "status": "ok",
            "backend": "real",
            "model": self.current_model,
            "models": list(ALLOWED_MODELS),
            "revision": self.revision,
            "device": backend,
            "llama_exe": self._active_exe_locked(),
        }
        if backend == GPU_BACKEND and self.active_gpu_backend:
            payload["gpu_backend"] = self.active_gpu_backend
        return payload

    # ---- public lifecycle / API -----------------------------------------

    def start(self, model: str | None = None) -> dict:
        """Start the requested model (or the default), returning health.

        If the requested non-default model cannot be started, the default old
        model is started as a fallback and ``last_startup_error`` records the
        failure for the caller to report.
        """
        target = DEFAULT_MODEL if model is None else model
        with self._lock:
            if self._proc is not None:
                raise ModelError(
                    "model manager is already started",
                    status=409,
                    code="model_manager_already_started",
                )
            self.last_startup_error = None
            try:
                path = self._validate_target(target)
                self._start_locked(path)
            except InvalidModelError:
                raise
            except (ModelFileMissingError, ModelStartError) as exc:
                if target == DEFAULT_MODEL:
                    raise
                self.last_startup_error = str(exc)
                try:
                    fallback_path = self._validate_target(DEFAULT_MODEL)
                    self._start_locked(fallback_path)
                except ModelError as fallback_exc:
                    raise ModelStartError(
                        "failed to start %s (%s); fallback %s failed (%s)"
                        % (target, exc, DEFAULT_MODEL, fallback_exc),
                        status=503,
                        code="model_start_failed",
                    ) from fallback_exc
                self.current_model = DEFAULT_MODEL
                self.revision = _new_revision()
                self._running = True
                return self._health_locked()
            else:
                self.current_model = target
                self.revision = _new_revision()
                self._running = True
                return self._health_locked()

    def switch(self, model: str) -> dict:
        """Switch to a whitelisted model, rolling back on failure."""
        with self._lock:
            path = self._validate_target(model)
            if self.current_model is None:
                self._start_locked(path)
                self.current_model = model
                self.revision = _new_revision()
                self._running = True
                return self._health_locked()

            old_model = self.current_model
            if (
                old_model == model
                and self._process_alive_locked()
                and self._llama_health_ok()
            ):
                self.revision = _new_revision()
                return self._health_locked()

            # One llama process only: stop the old one before starting the new
            # one.  The lock makes translations wait for the outcome.
            self._stop_current_locked()
            try:
                self._start_locked(path)
            except ModelError as exc:
                try:
                    old_path = self._validate_target(old_model)
                    self._start_locked(old_path)
                except ModelError as rollback_exc:
                    self.current_model = None
                    self._running = False
                    raise ModelError(
                        "failed to switch to %s (%s); rollback to %s failed (%s)"
                        % (model, exc, old_model, rollback_exc),
                        status=503,
                        code="model_rollback_failed",
                    ) from rollback_exc
                self.current_model = old_model
                self._running = True
                # Revision stays unchanged: the visible model did not change.
                raise
            self.current_model = model
            self._running = True
            self.revision = _new_revision()
            return self._health_locked()

    def health(self) -> dict:
        with self._lock:
            return self._health_locked()

    def is_active(self) -> bool:
        """True while this manager's own llama process is still alive."""
        with self._lock:
            return (
                self._running
                and self.current_model is not None
                and self._process_alive_locked()
            )

    def translate(self, text: str, revision: str | None, upstream):
        """Run one translation while holding the same lock as switching."""
        with self._lock:
            self._ensure_active_locked()
            if revision is not None and revision != self.revision:
                raise RevisionMismatchError()
            model = self.current_model
            current_revision = self.revision
            translation = upstream(self.llama_port, text)
            return translation, model, current_revision

    def stop(self) -> None:
        with self._lock:
            self._stop_current_locked()
            self.current_model = None
            self.revision = None

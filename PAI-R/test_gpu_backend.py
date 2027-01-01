#!/usr/bin/env python3
"""GPU-first backend selection tests (no real GPU or GGUF needed).

The fake "llama-server" executables are copies of the Python interpreter
placed at the GPU and CPU executable paths, so the code under test can tell
the two builds apart only by path.  A fake server script replaces llama-server's
behaviour through ``_spawn_locked``.
"""

from __future__ import annotations

import io
import os
import shutil
import socket
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import model_manager
import run as launcher
from model_manager import (
    ALLOWED_MODELS,
    CPU_BACKEND,
    DEFAULT_MODEL,
    DEVICE_ENV,
    GPU_BACKEND,
    ModelManager,
    build_llama_args,
    gpu_loaded_from_log,
    parse_force_cpu_flag,
)

GPU_LOG = """\
0.00.083.976 I ggml_cuda_init: found 1 CUDA devices (Total VRAM: 8150 MiB):
0.00.107.134 I   Device 0: NVIDIA GeForce RTX 5060 Laptop GPU, compute capability 12.0, VMM: yes, VRAM: 8150 MiB
0.00.212.345 I llama_prepare_model_devices: using device CUDA0 (NVIDIA GeForce RTX 5060 Laptop GPU) (0000:02:00.0) - 7033 MiB free
0.00.903.534 I load_tensors: offloaded 33/33 layers to GPU
0.00.903.538 I load_tensors:        CUDA0 model buffer size =  1281.11 MiB
0.01.532.337 I srv  server_run_i: model loaded
"""

VULKAN_LOG = """\
0.00.090.100 I ggml_vulkan: Found 1 Vulkan devices:
0.00.110.200 I   Vulkan0: AMD Radeon RX 7800 XT | uma: 0 | fp16: 1
0.00.212.345 I llama_prepare_model_devices: using device Vulkan0 (AMD Radeon RX 7800 XT) - 15000 MiB free
0.00.903.534 I load_tensors: offloaded 33/33 layers to GPU
0.00.903.538 I load_tensors:     Vulkan0 model buffer size =  1281.11 MiB
0.01.532.337 I srv  server_run_i: model loaded
"""

CPU_LOG = """\
0.00.107.134 I   Device 0: NVIDIA GeForce RTX 5060 Laptop GPU, compute capability 12.0, VMM: yes, VRAM: 8150 MiB
0.00.200.000 I llama_model_loader: loaded meta data
0.00.903.534 I load_tensors: offloaded 0/33 layers to GPU
0.00.903.538 I load_tensors:   CPU_Mapped model buffer size =  1281.11 MiB
0.01.532.337 I srv  server_run_i: model loaded
"""

# Fake llama-server.  Writes a chosen startup log into --log-file (when given)
# and then serves /health.  ``--mode`` is taken from the test environment.
FAKE_SERVER = textwrap.dedent(
    """\
    import argparse, os, sys, time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    # The launcher passes the real GPU/CPU executable as argv[0] and the
    # server arguments after the fake script path.
    argv0 = os.environ.get("PAI_TEST_ARGV0") or sys.argv[0]
    on_gpu = os.path.normcase(os.path.abspath(argv0)) == os.path.normcase(os.environ["PAI_TEST_GPU_EXE"])
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log-file", default=None)
    args, _unknown = parser.parse_known_args()
    if args.log_file:
        with open(args.log_file, "wb") as handle:
            handle.write((os.environ.get("PAI_TEST_GPU_LOG", "") if on_gpu else os.environ.get("PAI_TEST_CPU_LOG", "")).encode("utf-8"))
    if on_gpu and os.environ.get("PAI_TEST_GPU_MODE") == "hang":
        time.sleep(60)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a):
            return
        def handle(self):
            try:
                super().handle()
            except ConnectionResetError:
                pass
        def do_GET(self):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    Server(("127.0.0.1", args.port), Handler).serve_forever()
    """
)


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class BuildArgsTests(unittest.TestCase):
    def test_gpu_args_offload_all_layers(self):
        args = build_llama_args(18762, device=GPU_BACKEND)
        ngl = args[args.index("-ngl") + 1]
        self.assertNotEqual(ngl, "0")
        self.assertGreater(int(ngl), 0)
        # Unchanged fixed options.
        for flag, value in (
            ("--host", "127.0.0.1"),
            ("--port", "18762"),
            ("-t", "6"),
            ("-np", "1"),
            ("-c", "4096"),
            ("-a", "hy-mt"),
        ):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.assertIn("--offline", args)
        self.assertIn("--no-ui", args)
        self.assertIn("--log-disable", args)

    def test_cpu_args_keep_zero_offload(self):
        args = build_llama_args(18762, device=CPU_BACKEND)
        self.assertEqual(args[args.index("-ngl") + 1], "0")

    def test_log_file_replaces_log_disable(self):
        args = build_llama_args(1, device=GPU_BACKEND, log_file="x.log")
        self.assertNotIn("--log-disable", args)
        self.assertEqual(args[args.index("--log-file") + 1], "x.log")
        self.assertEqual(args[args.index("-lv") + 1], "4")

    def test_unknown_device_rejected(self):
        with self.assertRaises(ValueError):
            build_llama_args(1, device="tpu")


class LogDetectionTests(unittest.TestCase):
    def test_gpu_log_detected(self):
        self.assertTrue(gpu_loaded_from_log(GPU_LOG))
        self.assertTrue(gpu_loaded_from_log(VULKAN_LOG))

    def test_cpu_log_not_detected(self):
        self.assertFalse(gpu_loaded_from_log(CPU_LOG))

    def test_empty_or_cuda_init_only_not_detected(self):
        self.assertFalse(gpu_loaded_from_log(""))
        self.assertFalse(gpu_loaded_from_log(GPU_LOG.splitlines()[0]))


class EnvFlagTests(unittest.TestCase):
    def test_force_cpu_values(self):
        for value in (None, "", "0", "false", "no", "off", "gpu", "auto", "cuda", "vulkan"):
            self.assertFalse(parse_force_cpu_flag(value), value)
        for value in ("1", "true", "TRUE", "yes", "on", "cpu", "CPU"):
            self.assertTrue(parse_force_cpu_flag(value), value)
        with self.assertRaises(ValueError):
            parse_force_cpu_flag("maybe")


class FakeBackendFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        (self.base / "llama").mkdir()
        (self.base / "llama-cuda").mkdir()
        (self.base / "models").mkdir()
        self.cpu_exe = self.base / "llama" / "llama-server.exe"
        self.gpu_exe = self.base / "llama-cuda" / "llama-server.exe"
        # The copies are launched by the fake spawner and immediately replace
        # themselves with the fake Python server (sys.executable resolves to
        # the base installation, see the launcher below).
        shutil.copyfile(sys.executable, self.base / "cpulauncher.exe")
        shutil.copyfile(self.base / "cpulauncher.exe", self.cpu_exe)
        shutil.copyfile(self.base / "cpulauncher.exe", self.gpu_exe)
        (self.base / "cpulauncher.exe").unlink()
        # Prevent the copied python.exe from creating __pycache__ dirs in the
        # temp tree on exit.
        self.fake_script = self.base / "fake_server.py"
        self.fake_script.write_text(FAKE_SERVER, encoding="utf-8")
        for model in ALLOWED_MODELS:
            (self.base / "models" / (model + ".gguf")).write_bytes(b"stub")
        self.port = free_port()
        self.spawned: list[list[str]] = []
        env = {
            "PAI_TEST_GPU_EXE": str(self.gpu_exe),
            "PAI_TEST_GPU_LOG": GPU_LOG,
            "PAI_TEST_CPU_LOG": CPU_LOG,
        }
        env_patch = mock.patch.dict(os.environ, env)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _make_manager(self, **overrides):
        kwargs = dict(
            base_dir=str(self.base),
            gpu_llama_exe=str(self.gpu_exe),
            cpu_llama_exe=str(self.cpu_exe),
            models_dir=str(self.base / "models"),
            health_timeout=8.0,
            poll_interval=0.05,
            stop_timeout=3.0,
            probe_timeout=0.5,
            force_cpu=False,
        )
        kwargs.update(overrides)
        manager = ModelManager(self.port, **kwargs)
        manager.gpu_check = lambda: True
        manager._uses_fake_spawner = True

        def spawn(model_path, backend):
            command = manager._build_command(model_path, backend)
            self.spawned.append(command)
            exe, rest = command[0], command[1:]
            # Run the fake server (with this interpreter) in place of the GPU
            # or CPU executable; the fake learns which one it "is" from the
            # environment so it can emit the matching startup log.
            os.environ["PAI_TEST_ARGV0"] = exe
            # Keep argv[0] as the real GPU/CPU executable path for
            # ModelManager (proc.args) while the child runs the fake server.
            return manager._spawn_command_locked(
                [exe] + self.describe_as(exe) + rest
            )

        def describe_as(exe):
            return [
                "-c",
                "import os,runpy,sys; os.environ['PAI_TEST_ARGV0']=%r; "
                "runpy.run_path(%r, run_name='__main__')" % (exe, str(self.fake_script)),
            ]

        self.describe_as = describe_as
        manager._spawn_locked = spawn
        self.addCleanup(manager.stop)
        return manager

    @staticmethod
    def _norm(path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))


class BackendSelectionTests(FakeBackendFixture):
    def test_default_prefers_gpu(self):
        manager = self._make_manager()
        self.assertFalse(manager.force_cpu)
        self.assertEqual(manager.backend_order(), [GPU_BACKEND, CPU_BACKEND])
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "gpu")
        self.assertEqual(manager.active_backend, "gpu")
        self.assertEqual(self._norm(health["llama_exe"]), self._norm(self.gpu_exe))
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self._norm(self.spawned[0][0]), self._norm(self.gpu_exe))
        self.assertGreater(int(self.spawned[0][self.spawned[0].index("-ngl") + 1]), 0)
        self.assertIsNone(manager.last_gpu_error)

    def test_gpu_device_probe_failure_falls_back_to_cpu(self):
        manager = self._make_manager()
        manager.gpu_check = lambda: False
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(manager.active_backend, "cpu")
        self.assertEqual(self._norm(health["llama_exe"]), self._norm(self.cpu_exe))
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self._norm(self.spawned[0][0]), self._norm(self.cpu_exe))
        self.assertEqual(self.spawned[0][self.spawned[0].index("-ngl") + 1], "0")
        self.assertIn("GPU", manager.last_gpu_error)

    def test_gpu_missing_executable_uses_cpu_directly(self):
        manager = self._make_manager(gpu_llama_exe=str(self.base / "missing" / "llama-server.exe"))
        self.assertEqual(manager.backend_order(), [CPU_BACKEND])
        self.assertEqual(manager.start(DEFAULT_MODEL)["device"], "cpu")
        self.assertEqual(len(self.spawned), 1)

    def test_gpu_executable_broken_falls_back_to_cpu(self):
        # A broken CUDA build (e.g. missing CUDA 13.5 DLLs) cannot be launched.
        self.gpu_exe.write_bytes(b"MZ broken")
        manager = self._make_manager()
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(manager.active_backend, "cpu")
        self.assertEqual(self._norm(health["llama_exe"]), self._norm(self.cpu_exe))
        self.assertIsNotNone(manager.last_gpu_error)
        exes = [self._norm(command[0]) for command in self.spawned]
        self.assertEqual(exes, [self._norm(self.gpu_exe), self._norm(self.cpu_exe)])

    def test_gpu_start_timeout_falls_back_to_cpu(self):
        os.environ["PAI_TEST_GPU_MODE"] = "hang"
        self.addCleanup(os.environ.pop, "PAI_TEST_GPU_MODE", None)
        manager = self._make_manager(health_timeout=1.5)
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(manager.active_backend, "cpu")
        self.assertEqual(len(self.spawned), 2)
        self.assertEqual(self._norm(self.spawned[-1][0]), self._norm(self.cpu_exe))
        self.assertIn("ready", manager.last_gpu_error)

    def test_gpu_log_without_offload_is_rejected_and_cpu_used(self):
        os.environ["PAI_TEST_GPU_LOG"] = CPU_LOG
        manager = self._make_manager()
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(manager.active_backend, "cpu")
        self.assertEqual(len(self.spawned), 2)
        self.assertEqual(self._norm(self.spawned[-1][0]), self._norm(self.cpu_exe))
        self.assertIn("GPU", manager.last_gpu_error)

    def test_gpu_start_error_reported_with_log_excerpt(self):
        os.environ["PAI_TEST_GPU_LOG"] = "0.1 E srv: failed to initialise CUDA device\n"
        os.environ["PAI_TEST_GPU_MODE"] = "hang"
        self.addCleanup(os.environ.pop, "PAI_TEST_GPU_MODE", None)
        manager = self._make_manager(health_timeout=1.5)
        manager.start(DEFAULT_MODEL)
        self.assertIn("failed to initialise CUDA", manager.last_gpu_error)

    def test_force_cpu_never_tries_gpu(self):
        manager = self._make_manager(force_cpu=True)
        self.assertEqual(manager.backend_order(), [CPU_BACKEND])
        health = manager.start(DEFAULT_MODEL)
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self._norm(self.spawned[0][0]), self._norm(self.cpu_exe))
        self.assertEqual(self.spawned[0][self.spawned[0].index("-ngl") + 1], "0")
        self.assertIsNone(manager.last_gpu_error)

    def test_env_var_forces_cpu(self):
        with mock.patch.dict(os.environ, {DEVICE_ENV: "cpu"}):
            manager = self._make_manager(force_cpu=None)
        self.assertTrue(manager.force_cpu)
        self.assertEqual(manager.backend_order(), [CPU_BACKEND])

    def test_force_cpu_model_switch_stays_on_cpu(self):
        manager = self._make_manager(force_cpu=True)
        manager.start(DEFAULT_MODEL)
        health = manager.switch(ALLOWED_MODELS[1])
        self.assertEqual(health["model"], ALLOWED_MODELS[1])
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(len(self.spawned), 2)
        for command in self.spawned:
            self.assertEqual(command[command.index("-ngl") + 1], "0")

    def test_both_backends_fail_reports_all(self):
        self.cpu_exe.write_bytes(b"MZ broken")
        self.gpu_exe.write_bytes(b"MZ broken")
        manager = self._make_manager()
        self.addCleanup(manager.stop)
        with self.assertRaises(model_manager.ModelStartError) as ctx:
            manager.start(DEFAULT_MODEL)
        self.assertIn("gpu", str(ctx.exception))
        self.assertIn("cpu", str(ctx.exception))

    def test_switching_after_gpu_fallback_uses_cpu(self):
        manager = self._make_manager()
        manager.gpu_check = lambda: False
        manager.start(DEFAULT_MODEL)
        health = manager.switch(ALLOWED_MODELS[1])
        self.assertEqual(health["device"], "cpu")
        self.assertEqual(self._norm(health["llama_exe"]), self._norm(self.cpu_exe))

    def test_vulkan_only_backend_used_when_cuda_missing(self):
        vk_dir = self.base / "llama-vulkan"
        vk_dir.mkdir()
        vk_exe = vk_dir / "llama-server.exe"
        shutil.copyfile(self.cpu_exe, vk_exe)
        with mock.patch.dict(
            os.environ,
            {"PAI_TEST_GPU_EXE": str(vk_exe), "PAI_TEST_GPU_LOG": VULKAN_LOG},
        ):
            manager = self._make_manager(
                gpu_llama_exe=str(self.base / "missing" / "llama-server.exe"),
                vulkan_llama_exe=str(vk_exe),
            )
            manager.vulkan_check = lambda: True
            self.assertEqual(manager.backend_order(), [GPU_BACKEND, CPU_BACKEND])
            health = manager.start(DEFAULT_MODEL)
            self.assertEqual(health["device"], "gpu")
            self.assertEqual(health["gpu_backend"], "vulkan")
            self.assertEqual(self._norm(health["llama_exe"]), self._norm(vk_exe))

    def test_cuda_failure_falls_back_to_vulkan_before_cpu(self):
        vk_dir = self.base / "llama-vulkan"
        vk_dir.mkdir()
        vk_exe = vk_dir / "llama-server.exe"
        shutil.copyfile(self.cpu_exe, vk_exe)
        with mock.patch.dict(
            os.environ,
            {"PAI_TEST_GPU_EXE": str(vk_exe), "PAI_TEST_GPU_LOG": VULKAN_LOG},
        ):
            manager = self._make_manager(vulkan_llama_exe=str(vk_exe))
            manager.gpu_check = lambda: False
            manager.vulkan_check = lambda: True
            health = manager.start(DEFAULT_MODEL)
            self.assertEqual(health["device"], "gpu")
            self.assertEqual(health["gpu_backend"], "vulkan")
            self.assertEqual(self._norm(health["llama_exe"]), self._norm(vk_exe))
            self.assertIsNone(manager.last_gpu_error)


class LauncherFlagTests(unittest.TestCase):
    def test_force_cpu_flag_and_env(self):
        args = launcher._parse_args(["--force-cpu"])
        self.assertTrue(args.force_cpu)
        clean = {k: v for k, v in os.environ.items() if k != DEVICE_ENV}
        with mock.patch.dict(os.environ, clean, clear=True):
            self.assertTrue(launcher._resolve_force_cpu(args))
            self.assertFalse(launcher._resolve_force_cpu(launcher._parse_args([])))
        with mock.patch.dict(os.environ, {DEVICE_ENV: "1"}):
            self.assertTrue(launcher._resolve_force_cpu(launcher._parse_args([])))
        with mock.patch.dict(os.environ, {DEVICE_ENV: "cpu"}):
            self.assertTrue(launcher._resolve_force_cpu(launcher._parse_args([])))
        with mock.patch.dict(os.environ, {DEVICE_ENV: "1"}):
            self.assertFalse(launcher._resolve_force_cpu(launcher._parse_args(["--gpu"])))
        with mock.patch.dict(os.environ, {DEVICE_ENV: "cuda"}):
            self.assertTrue(launcher._resolve_force_cpu(launcher._parse_args(["--force-cpu"])))

    def test_force_cpu_and_gpu_mutually_exclusive(self):
        with self.assertRaises(SystemExit):
            launcher._parse_args(["--force-cpu", "--gpu"])

    def test_invalid_env_value_is_reported(self):
        with mock.patch.dict(os.environ, {DEVICE_ENV: "maybe"}):
            with self.assertRaises(SystemExit):
                launcher._resolve_force_cpu(launcher._parse_args([]))

    def test_backend_log_lines(self):
        class _Mgr:
            force_cpu = False
            last_gpu_error = None
            _log_path = None

        out = io.StringIO()
        with redirect_stdout(out):
            launcher._log_backend(
                _Mgr(),
                {"device": "gpu", "llama_exe": r"C:\x\llama-cuda\llama-server.exe"},
            )
        text = out.getvalue()
        self.assertIn("GPU", text)
        self.assertIn("llama-cuda", text)

        out = io.StringIO()
        with redirect_stdout(out):
            launcher._log_backend(
                _Mgr(),
                {"device": "gpu", "gpu_backend": "vulkan", "llama_exe": r"C:\x\llama-vulkan\llama-server.exe"},
            )
        text = out.getvalue()
        self.assertIn("GPU(Vulkan)", text)
        self.assertIn("llama-vulkan", text)

        _Mgr.last_gpu_error = "CUDA runtime missing"
        out = io.StringIO()
        with redirect_stdout(out):
            launcher._log_backend(
                _Mgr(),
                {"device": "cpu", "llama_exe": r"C:\x\llama\llama-server.exe"},
            )
        text = out.getvalue()
        self.assertIn("CPU", text)
        self.assertIn("CUDA runtime missing", text)

    def test_launcher_defaults_point_to_cuda_folder(self):
        self.assertTrue(
            launcher.GPU_LLAMA_EXE.endswith(
                os.path.join("llama-cuda", "llama-server.exe")
            )
        )
        self.assertTrue(
            launcher.LLAMA_EXE.endswith(os.path.join("llama", "llama-server.exe"))
        )


if __name__ == "__main__":
    unittest.main()

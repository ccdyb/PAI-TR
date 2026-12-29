#!/usr/bin/env python3
"""PAI-TR lifecycle tests: Windows job cleanup and duplicate-start detection."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import run as launcher
import windows_job
from model_manager import ALLOWED_MODELS, DEFAULT_MODEL, ModelManager, ModelStartError

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

FAKE_LLAMA_SOURCE = r'''
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--model", required=True)
args = parser.parse_args()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *a):
        return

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


try:
    Server(("127.0.0.1", args.port), Handler).serve_forever()
except KeyboardInterrupt:
    pass
'''

HELPER_SOURCE = r'''
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from model_manager import DEFAULT_MODEL, ModelManager

base_dir, port, fake = sys.argv[2], int(sys.argv[3]), sys.argv[4]


def builder(model_path):
    return [sys.executable, fake, "--port", str(port), "--model", model_path]


manager = ModelManager(
    port,
    base_dir=base_dir,
    llama_exe=str(Path(base_dir) / "llama" / "llama-server.exe"),
    models_dir=str(Path(base_dir) / "models"),
    health_timeout=5.0,
    poll_interval=0.05,
    stop_timeout=3.0,
    probe_timeout=0.5,
    command_builder=builder,
)
manager.start(DEFAULT_MODEL)
(Path(base_dir) / "child_pid.txt").write_text(
    str(manager._proc.pid), encoding="utf-8"
)
time.sleep(35)  # Fail-safe if the test runner disappears.
manager.stop()
'''


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def port_open(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.3)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


class _HealthServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _HealthHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def do_GET(self):
        self.server.requests.append((self.command, self.path))
        payload = self.server.payload
        body = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True


def managed_health(model=DEFAULT_MODEL, revision="test-revision") -> dict:
    return {
        "status": "ok",
        "backend": "real",
        "model": model,
        "models": list(ALLOWED_MODELS),
        "revision": revision,
    }


class DuplicateStartTests(unittest.TestCase):
    def _start_health_server(self, payload, status=200):
        httpd = _HealthServer(("127.0.0.1", 0), _HealthHandler)
        httpd.payload = payload
        httpd.status = status
        httpd.requests = []
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

        self.addCleanup(stop)
        return httpd

    def test_managed_service_health_is_recognized(self):
        llama_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        llama_sock.bind(("127.0.0.1", 0))
        llama_sock.listen(1)
        self.addCleanup(llama_sock.close)
        llama_port = llama_sock.getsockname()[1]

        httpd = self._start_health_server(managed_health())
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = launcher._preflight_ports(httpd.server_address[1], llama_port)
        self.assertEqual(code, 0)
        self.assertIn("已在运行", out.getvalue())
        self.assertIn("无需重复启动", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(httpd.requests, [("GET", "/health")])

    def test_foreign_adapter_service_is_safe_error(self):
        httpd = self._start_health_server(
            {"status": "ok", "model": DEFAULT_MODEL, "backend": "real"}
        )
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = launcher._preflight_ports(
                httpd.server_address[1], free_port()
            )
        self.assertEqual(code, 1)
        self.assertIn("端口已被占用", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_occupied_llama_port_is_safe_error(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        llama_port = sock.getsockname()[1]
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = launcher._preflight_ports(free_port(), llama_port)
        self.assertEqual(code, 1)
        self.assertIn(str(llama_port), err.getvalue())
        self.assertIn("不会结束任何已有进程", err.getvalue())

    def test_free_ports_allow_launch(self):
        self.assertIsNone(
            launcher._preflight_ports(free_port(), free_port())
        )

    def test_main_duplicate_start_returns_zero_without_spawning(self):
        httpd = self._start_health_server(
            managed_health(model=ALLOWED_MODELS[1], revision="dup")
        )
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(launcher, "_check_paths"), mock.patch.object(
            launcher, "ModelManager"
        ) as manager_cls, redirect_stdout(out), redirect_stderr(err):
            code = launcher.main(
                [
                    "--port",
                    str(httpd.server_address[1]),
                    "--llama-port",
                    str(free_port()),
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("已在运行", out.getvalue())
        manager_cls.assert_not_called()
        self.assertEqual(err.getvalue(), "")


class _LifecycleFixture(unittest.TestCase):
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

    def make_manager(self):
        def builder(model_path):
            return [
                sys.executable,
                str(self.fake_script),
                "--port",
                str(self.port),
                "--model",
                model_path,
            ]

        manager = ModelManager(
            self.port,
            base_dir=str(self.base),
            llama_exe=str(self.exe),
            models_dir=str(self.models_dir),
            health_timeout=5.0,
            poll_interval=0.05,
            stop_timeout=3.0,
            probe_timeout=0.5,
            command_builder=builder,
        )
        self.addCleanup(manager.stop)
        return manager


@unittest.skipUnless(os.name == "nt", "Windows Job Object tests")
class WindowsJobTests(_LifecycleFixture):
    def test_job_handle_is_not_inheritable(self):
        job = windows_job.WindowsJob()
        self.addCleanup(job.close)
        self.assertTrue(job.handle)
        self.assertFalse(job.is_inheritable())

    def test_closing_job_kills_child_process(self):
        job = windows_job.WindowsJob()
        self.addCleanup(job.close)
        proc = job.spawn(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertIsNone(proc.poll())
        job.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            self.fail("job close did not terminate the child process")
        self.assertIsNotNone(proc.poll())

    def test_spawn_failure_terminates_suspended_child(self):
        job = windows_job.WindowsJob()
        self.addCleanup(job.close)
        spawned = []

        def fail_assign(self, proc):
            spawned.append(proc)
            raise windows_job.WindowsJobError("simulated assign failure")

        with mock.patch.object(windows_job.WindowsJob, "assign", fail_assign):
            with self.assertRaises(windows_job.WindowsJobError):
                job.spawn(
                    [sys.executable, "-c", "import time; time.sleep(60)"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        self.assertEqual(len(spawned), 1)
        self.addCleanup(
            lambda: spawned[0].poll() is None and spawned[0].kill()
        )
        self.assertIsNotNone(spawned[0].poll())

    def test_manager_reports_job_failure_and_reaps_child(self):
        manager = self.make_manager()
        spawned = []

        def fail_assign(self, proc):
            spawned.append(proc)
            raise windows_job.WindowsJobError("simulated assign failure")

        with mock.patch.object(windows_job.WindowsJob, "assign", fail_assign):
            with self.assertRaises(ModelStartError) as ctx:
                manager.start(DEFAULT_MODEL)
        self.assertEqual(ctx.exception.code, "model_job_failed")
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())
        self.assertIsNone(manager._proc)
        self.assertFalse(manager.is_active())

    def test_force_killed_parent_does_not_leave_llama_child(self):
        import _winapi

        helper = self.base / "host.py"
        helper.write_text(HELPER_SOURCE, encoding="utf-8")
        proc = subprocess.Popen(
            [
                # Do not kill a venv redirector instead of the real host.
                sys._base_executable,
                str(helper),
                PROJECT_DIR,
                str(self.base),
                str(self.port),
                str(self.fake_script),
            ],
            cwd=PROJECT_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        pidfile = self.base / "child_pid.txt"
        child_pid = None
        child = None
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if pidfile.exists():
                    text = pidfile.read_text(encoding="utf-8").strip()
                    if text:
                        child_pid = int(text)
                        break
                if proc.poll() is not None:
                    err = (
                        proc.stderr.read().decode("utf-8", "replace")
                        if proc.stderr
                        else ""
                    )
                    self.fail(
                        "helper exited early (%s): %s"
                        % (proc.returncode, err)
                    )
                time.sleep(0.05)
            self.assertIsNotNone(child_pid, "helper did not report child pid")
            self.assertIsNone(proc.poll())
            # Hold a handle to our exact child across termination and cleanup.
            child = _winapi.OpenProcess(0x100000 | 1, False, child_pid)
            self.assertEqual(_winapi.WaitForSingleObject(child, 0), _winapi.WAIT_TIMEOUT)
            self.assertTrue(port_open(self.port))

            proc.kill()
            proc.wait(timeout=5)

            self.assertEqual(
                _winapi.WaitForSingleObject(child, 5000), _winapi.WAIT_OBJECT_0,
                "llama child survived forced parent kill",
            )
            self.assertFalse(
                port_open(self.port),
                "llama port stayed open after forced parent kill",
            )
        finally:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            if child is not None:
                try:
                    if _winapi.WaitForSingleObject(child, 0) == _winapi.WAIT_TIMEOUT:
                        _winapi.TerminateProcess(child, 1)
                finally:
                    _winapi.CloseHandle(child)
            if proc.stderr is not None:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()

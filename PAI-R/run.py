#!/usr/bin/env python3
"""PAI-R 本机一键启动器（M3，只用 Python 标准库）。

正式模式不再启动独立的 server.py 子进程，而是在本进程内启动
AdapterServer，并挂载 ModelManager 管理唯一的 llama-server 子进程：

1. 校验端口可用后，启动白名单模型（默认 Hy-MT3-1.8B-Q4_K_M）；
2. 等待 llama-server 的 /health 真正返回 200；
3. 在本进程启动 AdapterServer，供 Chrome 扩展查询 /health、
   切换 /v1/model 和翻译 /v1/translate；
4. 退出或 Ctrl+C 时只停止本脚本启动的 llama-server 子进程；Windows 下该
   子进程绑定到 kill-on-close Job Object，父进程被强杀或关闭窗口时也会回收。

支持 ``--model {具体stem} --port 18761 --llama-port 18762`` 便于独立测试；
不传参数时保持原默认端口和默认模型。不安装/注册自启，不访问外部网络，
不启动新窗口，不触碰其他进程。

默认优先使用 ``llama-cuda\\llama-server.exe``（CUDA 13.5 构建）并把模型层
卸载到 GPU；CUDA 运行库缺失或 GPU 启动失败时自动回退到 ``llama\\llama-server.exe``
（CPU）。``--force-cpu`` 或环境变量 ``PAI_R_DEVICE=cpu`` 可强制走 CPU 路径。
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import signal
import socket
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import stop_signal
from model_manager import (
    ALLOWED_MODELS,
    DEFAULT_MODEL,
    DEVICE_ENV,
    ModelError,
    ModelManager,
    parse_force_cpu_flag,
)
from server import AdapterServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LLAMA_EXE = os.path.join(BASE_DIR, "llama", "llama-server.exe")
GPU_LLAMA_EXE = os.path.join(BASE_DIR, "llama-cuda", "llama-server.exe")
VULKAN_LLAMA_EXE = os.path.join(BASE_DIR, "llama-vulkan", "llama-server.exe")
MODELS_DIR = os.path.join(BASE_DIR, "models")
SERVER_PY = os.path.join(BASE_DIR, "server.py")

LLAMA_HOST = "127.0.0.1"
ADAPTER_HOST = "127.0.0.1"
LLAMA_PORT = stop_signal.LLAMA_PORT
ADAPTER_PORT = stop_signal.ADAPTER_PORT


def _check_paths() -> None:
    # The CPU llama-server is the mandatory fallback; the CUDA build is
    # optional (missing it simply means the CPU path is used).
    missing = [p for p in (LLAMA_EXE, SERVER_PY) if not os.path.isfile(p)]
    if not os.path.isdir(MODELS_DIR):
        missing.append(MODELS_DIR)
    if missing:
        for path in missing:
            print("缺少必需文件: %s" % path, file=sys.stderr)
        raise SystemExit(1)


def _port_open(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


def _probe_managed_health(port: int, timeout: float = 2.0) -> dict | None:
    """Return the health payload only for this launcher's healthy service."""
    conn = http.client.HTTPConnection(ADAPTER_HOST, port, timeout=timeout)
    try:
        conn.request(
            "GET",
            "/health",
            headers={"Accept": "application/json", "Connection": "close"},
        )
        resp = conn.getresponse()
        status = resp.status
        raw = resp.read(64 * 1024)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if status != 200:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") != "ok" or data.get("backend") != "real":
        return None
    if data.get("model") not in ALLOWED_MODELS:
        return None
    if data.get("models") != list(ALLOWED_MODELS):
        return None
    revision = data.get("revision")
    if not isinstance(revision, str) or not revision:
        return None
    return data


def _preflight_ports(adapter_port: int, llama_port: int) -> int | None:
    """Return an exit code when startup must stop, or None to continue."""
    if _port_open(ADAPTER_HOST, adapter_port):
        health = _probe_managed_health(adapter_port)
        if health is not None:
            print(
                "PAI-TR 已在运行：http://%s:%d/v1/translate 正在正常提供服务"
                "（model=%s），无需重复启动。"
                % (ADAPTER_HOST, adapter_port, health["model"])
            )
            return 0
        print(
            "错误: 127.0.0.1:%d 端口已被占用，且未确认为本启动器托管的正常服务；"
            "请先手动停止占用进程（不会触碰其他进程）。" % adapter_port,
            file=sys.stderr,
        )
        return 1
    if _port_open(LLAMA_HOST, llama_port):
        print(
            "错误: 127.0.0.1:%d 端口已被占用，无法启动模型后端。"
            "本启动器不会结束任何已有进程（包括其他程序或上次异常退出残留的进程）；"
            "若本服务刚刚启动请稍候重试，否则请先手动停止占用该端口的进程。"
            % llama_port,
            file=sys.stderr,
        )
        return 1
    return None


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="PAI-R local translation launcher (single llama-server manager)"
    )
    parser.add_argument(
        "--model",
        choices=ALLOWED_MODELS,
        default=DEFAULT_MODEL,
        help="initial whitelisted model stem (default: %s)" % DEFAULT_MODEL,
    )
    parser.add_argument("--port", type=int, default=ADAPTER_PORT)
    parser.add_argument("--llama-port", type=int, default=LLAMA_PORT)
    parser.add_argument(
        "--force-cpu",
        action="store_true",
        help="强制使用 CPU 版 llama-server（-ngl 0），不做 GPU 尝试；"
        "等同于设置环境变量 %s=1" % DEVICE_ENV,
    )
    parser.add_argument(
        "--gpu",
        action="store_true",
        help="即使在环境中设置了 %s=cpu 也优先尝试 GPU（显式 --force-cpu 仍然生效）"
        % DEVICE_ENV,
    )
    args = parser.parse_args(argv)
    if args.force_cpu and args.gpu:
        parser.error("--force-cpu and --gpu are mutually exclusive")
    if not (0 < args.port < 65536 and 0 < args.llama_port < 65536):
        parser.error("ports must be between 1 and 65535")
    if args.port == args.llama_port:
        parser.error("--port and --llama-port must differ")
    return args


def _resolve_force_cpu(args) -> bool:
    """Decide the forced-CPU mode from CLI flags and the environment."""
    if getattr(args, "force_cpu", False):
        return True
    if getattr(args, "gpu", False):
        return False
    try:
        return parse_force_cpu_flag(os.environ.get(DEVICE_ENV))
    except ValueError as exc:
        raise SystemExit("错误: 环境变量 %s 无效: %s" % (DEVICE_ENV, exc))


def _backend_label(device, gpu_backend=None) -> str:
    """Human readable GPU/CPU label for logs (``/health`` uses "gpu"/"cpu")."""
    if device == "gpu":
        if gpu_backend == "vulkan":
            return "GPU(Vulkan)"
        return "GPU(CUDA)"
    return "CPU"


def _log_backend(manager, snapshot: dict) -> None:
    """Print which llama backend is actually in use and why."""
    device = snapshot.get("device")
    gpu_backend = snapshot.get("gpu_backend")
    print(
        "llama后端: %s (device=%s, 强制CPU=%s), llama可执行文件: %s"
        % (
            _backend_label(device, gpu_backend),
            device,
            "是" if manager.force_cpu else "否",
            snapshot.get("llama_exe", ""),
        )
    )
    if device != "gpu" and not manager.force_cpu:
        reason = manager.last_gpu_error or "未安装 GPU 加速包（llama-cuda / llama-vulkan）或本机无可用 GPU"
        print("GPU 未启用，原因: %s；已使用 CPU 回退（有独立显卡可重新运行 Setup-PAI-TR.cmd 自动开启 GPU 加速）。" % reason)
    if getattr(manager, "_log_path", None):
        print("llama 日志: %s" % manager._log_path)


def main(argv=None) -> int:
    args = _parse_args(argv)
    args.force_cpu = _resolve_force_cpu(args)
    _check_paths()

    # Reserve the instance before the slower port probes and model load.
    # Keep the signal alive until both servers have actually shut down.
    with ExitStack() as stack:
        try:
            requested = stack.enter_context(stop_signal.listen(args.port, args.llama_port))
        except FileExistsError:
            health = _probe_managed_health(args.port, timeout=1.0)
            if health:
                print("PAI-TR 已在运行（%s），无需重复启动。" % health["model"])
            else:
                print("PAI-TR 启动器已在运行，服务可能正在加载、忙碌或退出。请稍后在扩展中重连。")
            return 0
        except OSError as exc:
            print("无法创建本机停止信号：%s" % exc, file=sys.stderr)
            return 1
        return _serve(args, requested)


def _serve(args, requested) -> int:
    preflight = _preflight_ports(args.port, args.llama_port)
    if preflight is not None:
        return preflight
    if requested():
        return 0

    # 让 SIGTERM 走与 Ctrl+C 相同的清理路径（POSIX；Windows 由 terminate 处理）。
    if os.name != "nt" and hasattr(signal, "SIGTERM"):
        def _on_term(signum, frame):  # noqa: ARG001
            raise KeyboardInterrupt

        try:
            signal.signal(signal.SIGTERM, _on_term)
        except (ValueError, OSError):
            pass

    manager = ModelManager(
        args.llama_port,
        base_dir=BASE_DIR,
        llama_exe=LLAMA_EXE,
        gpu_llama_exe=GPU_LLAMA_EXE,
        vulkan_llama_exe=VULKAN_LLAMA_EXE,
        cpu_llama_exe=LLAMA_EXE,
        models_dir=MODELS_DIR,
        force_cpu=bool(getattr(args, "force_cpu", False)),
    )
    adapter = None
    adapter_thread = None
    try:
        try:
            snapshot = manager.start(args.model)
        except ModelError as exc:
            print("错误: 启动模型失败: %s" % exc, file=sys.stderr)
            return 1

        if requested():
            print("已收到停止请求，正在释放模型。")
            return 0

        if manager.last_startup_error:
            print(
                "错误: 请求模型 %s 启动失败（%s），已回退旧模型 %s。"
                % (args.model, manager.last_startup_error, snapshot["model"]),
                file=sys.stderr,
            )

        _log_backend(manager, snapshot)
        print(
            "启动适配服务: AdapterServer(127.0.0.1:%d, llama=127.0.0.1:%d), model=%s, "
            "llama后端=%s, llama可执行文件=%s"
            % (
                args.port,
                args.llama_port,
                snapshot["model"],
                _backend_label(snapshot.get("device"), snapshot.get("gpu_backend")),
                snapshot.get("llama_exe", ""),
            )
        )
        try:
            adapter = AdapterServer(
                args.port,
                args.llama_port,
                model_manager=manager,
                glossary_path=Path(BASE_DIR) / "data" / "glossary.txt",
            )
        except OSError as exc:
            print(
                "错误: 无法监听 127.0.0.1:%d: %s" % (args.port, exc),
                file=sys.stderr,
            )
            return 1

        adapter_thread = threading.Thread(
            target=adapter.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
        )
        adapter_thread.start()
        print(
            "就绪: http://%s:%d/v1/translate （model=%s, %s, revision=%s, Ctrl+C 停止）"
            % (
                ADAPTER_HOST,
                args.port,
                snapshot["model"],
                _backend_label(snapshot.get("device"), snapshot.get("gpu_backend")),
                snapshot["revision"],
            )
        )
        try:
            while adapter_thread.is_alive():
                if requested():
                    print("已收到停止请求，正在释放模型。")
                    return 0
                if not manager.is_active():
                    print(
                        "错误: llama-server 已退出，正在回收适配服务。",
                        file=sys.stderr,
                    )
                    return 1
                time.sleep(0.3)
            print("错误: 适配服务意外停止。", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            try:
                if os.name != "nt":
                    signal.signal(signal.SIGINT, signal.SIG_DFL)
            except (ValueError, OSError):
                pass
            print("\n收到 Ctrl+C，正在停止 ...")
            return 0
    except KeyboardInterrupt:
        try:
            if os.name != "nt":
                signal.signal(signal.SIGINT, signal.SIG_DFL)
        except (ValueError, OSError):
            pass
        print("\n收到 Ctrl+C，正在停止 ...")
        return 0
    finally:
        if adapter is not None:
            if adapter_thread is not None:
                try:
                    adapter.shutdown()
                except Exception:
                    pass
            try:
                adapter.server_close()
            except Exception:
                pass
        manager.stop()
        log_path = getattr(manager, "_log_path", None)
        if log_path:
            try:
                os.remove(log_path)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())

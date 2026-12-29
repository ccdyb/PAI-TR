#!/usr/bin/env python3
"""PAI-R 本机停止信号（仅标准库，Windows 使用命名事件）。

服务端用法::

    with stop_signal.listen(port, llama_port) as requested:
        ...
        if requested():
            ...  # 无阻塞：收到停止请求返回 True

命令行发送::

    python -X utf8 -u stop_signal.py --port 18761 --llama-port 18762

非 Windows 平台 listen() 提供 requested() 恒为 False 的空实现。
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import sys

ADAPTER_PORT = 18761
LLAMA_PORT = 18762

_IS_WINDOWS = os.name == "nt"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _ERROR_ALREADY_EXISTS = 183
    _ERROR_FILE_NOT_FOUND = 2
    _EVENT_MODIFY_STATE = 0x0002
    _WAIT_OBJECT_0 = 0x00000000

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateEventW.argtypes = [
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    _kernel32.CreateEventW.restype = wintypes.HANDLE
    _kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.OpenEventW.restype = wintypes.HANDLE
    _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.SetEvent.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _never_requested():
    return False


def _validate_ports(port, llama_port):
    for label, value in (("port", port), ("llama_port", llama_port)):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
            raise ValueError("%s 必须是 1..65535 的整数" % label)


def _event_name(port, llama_port):
    _validate_ports(port, llama_port)
    base = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:12]
    return "Local\\PAI-TR-%s-%d-%d" % (digest, port, llama_port)


@contextlib.contextmanager
def listen(port, llama_port):
    """创建本实例的停止信号事件，yield 无阻塞的 requested()。

    事件位于当前会话 Local\\，非继承、手动复位，名称由规范化模块目录和
    两个端口共同决定。若同目录同端口的事件已存在，进入时抛出
    FileExistsError，交由调用方处理（避免多实例误共享）。
    """
    if not _IS_WINDOWS:
        yield _never_requested
        return

    name = _event_name(port, llama_port)
    attrs = _SECURITY_ATTRIBUTES()
    attrs.nLength = ctypes.sizeof(attrs)
    attrs.lpSecurityDescriptor = None
    attrs.bInheritHandle = False

    handle = _kernel32.CreateEventW(ctypes.byref(attrs), True, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        raise FileExistsError(
            _ERROR_ALREADY_EXISTS,
            "停止信号事件已存在（同目录同端口实例运行中）: %s" % name,
        )
    try:
        yield lambda: _kernel32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0
    finally:
        _kernel32.CloseHandle(handle)


def send_stop(port, llama_port):
    """OpenEvent + SetEvent 发送停止请求；未运行返回 False。"""
    if not _IS_WINDOWS:
        return False

    name = _event_name(port, llama_port)
    handle = _kernel32.OpenEventW(_EVENT_MODIFY_STATE, False, name)
    if not handle:
        err = ctypes.get_last_error()
        if err == _ERROR_FILE_NOT_FOUND:
            return False
        raise ctypes.WinError(err)
    try:
        if not _kernel32.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _kernel32.CloseHandle(handle)
    return True


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="向 PAI-R 发送本机停止信号")
    parser.add_argument("--port", type=int, default=ADAPTER_PORT)
    parser.add_argument("--llama-port", type=int, default=LLAMA_PORT)
    args = parser.parse_args(argv)
    if not (0 < args.port < 65536 and 0 < args.llama_port < 65536):
        parser.error("ports must be between 1 and 65535")
    return args


def main(argv=None):
    args = _parse_args(argv)
    if not _IS_WINDOWS:
        print("停止信号仅支持 Windows。", file=sys.stderr)
        return 1
    try:
        sent = send_stop(args.port, args.llama_port)
    except OSError as exc:
        print("发送停止请求失败: %s" % exc, file=sys.stderr)
        return 1
    if not sent:
        print(
            "未发现运行中的 PAI-R 服务（端口 %d/%d），无需停止。"
            % (args.port, args.llama_port)
        )
        return 0
    print(
        "已发送停止请求（端口 %d/%d），PAI-R 正在优雅退出。"
        % (args.port, args.llama_port)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

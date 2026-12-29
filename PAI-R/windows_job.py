#!/usr/bin/env python3
"""Windows Job Object helper for PAI-R (standard library only).

A job with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE keeps each managed
llama-server bound to the owning Python process: when Python exits, is
forcibly terminated, or its console window is closed, Windows closes the
job handle and terminates every process still in the job.  The handle is
created non-inheritable so a child cannot keep the job alive.

Children are created suspended with subprocess.Popen, assigned to the job,
and only then resumed.  If the job cannot be created, assigned, or resumed,
the child is terminated immediately and WindowsJobError is raised.
"""

from __future__ import annotations

import os
import subprocess

IS_WINDOWS = os.name == "nt"

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_CREATE_SUSPENDED = 0x00000004
_HANDLE_FLAG_INHERIT = 0x00000001
_JobObjectExtendedLimitInformation = 9


class WindowsJobError(Exception):
    """Raised when a Windows Job Object cannot be created or used."""


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetHandleInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _kernel32.SetHandleInformation.restype = wintypes.BOOL
    _kernel32.GetHandleInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.GetHandleInformation.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long


def _process_handle(proc: subprocess.Popen) -> int:
    raw = getattr(proc, "_handle", None)
    if raw is None:
        raise WindowsJobError("process handle is unavailable")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise WindowsJobError("invalid process handle") from exc


class WindowsJob:
    """Own one kill-on-close Job Object handle."""

    def __init__(self):
        self._handle: int | None = None
        if not IS_WINDOWS:
            raise WindowsJobError("Windows Job Objects are only available on Windows")
        handle = _kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise WindowsJobError(
                "CreateJobObjectW failed (error %d)" % ctypes.get_last_error()
            )
        try:
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not _kernel32.SetInformationJobObject(
                handle,
                _JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                raise WindowsJobError(
                    "SetInformationJobObject failed (error %d)"
                    % ctypes.get_last_error()
                )
            if not _kernel32.SetHandleInformation(
                handle, _HANDLE_FLAG_INHERIT, 0
            ):
                raise WindowsJobError(
                    "SetHandleInformation failed (error %d)"
                    % ctypes.get_last_error()
                )
        except BaseException:
            _kernel32.CloseHandle(handle)
            raise
        self._handle = handle

    @property
    def handle(self) -> int | None:
        return self._handle

    def is_inheritable(self) -> bool:
        if not self._handle:
            raise WindowsJobError("Windows job is closed")
        flags = wintypes.DWORD(0)
        if not _kernel32.GetHandleInformation(
            self._handle, ctypes.byref(flags)
        ):
            raise WindowsJobError(
                "GetHandleInformation failed (error %d)"
                % ctypes.get_last_error()
            )
        return bool(flags.value & _HANDLE_FLAG_INHERIT)

    def spawn(self, command, **popen_kwargs) -> subprocess.Popen:
        """Start a suspended child, attach it to the job, then resume it."""
        if not self._handle:
            raise WindowsJobError("Windows job is closed")
        flags = int(popen_kwargs.pop("creationflags", 0) or 0)
        popen_kwargs["creationflags"] = flags | _CREATE_SUSPENDED
        proc = subprocess.Popen(command, **popen_kwargs)
        try:
            self.assign(proc)
            self.resume(proc)
        except BaseException:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5.0)
            except Exception:
                pass
            raise
        return proc

    def assign(self, proc: subprocess.Popen) -> None:
        if not self._handle:
            raise WindowsJobError("Windows job is closed")
        if not _kernel32.AssignProcessToJobObject(
            self._handle, _process_handle(proc)
        ):
            raise WindowsJobError(
                "AssignProcessToJobObject failed (error %d)"
                % ctypes.get_last_error()
            )

    def resume(self, proc: subprocess.Popen) -> None:
        status = _ntdll.NtResumeProcess(_process_handle(proc))
        if status != 0:
            raise WindowsJobError(
                "NtResumeProcess failed (status 0x%08X)" % (status & 0xFFFFFFFF)
            )

    def close(self) -> None:
        handle = self._handle
        self._handle = None
        if handle:
            try:
                _kernel32.CloseHandle(handle)
            except Exception:
                pass

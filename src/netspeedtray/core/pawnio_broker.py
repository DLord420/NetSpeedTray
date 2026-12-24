"""Read CPU Package / Core Max from the local NetSpeedTray PawnIO broker.

The broker owns all PawnIO access and exposes only a bounded, read-only JSON request
through a local named pipe. NetSpeedTray never opens the PawnIO device or reads MSRs.
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import sys
import time
from ctypes import wintypes
from typing import Optional, Tuple

logger = logging.getLogger("NetSpeedTray.PawnIOBroker")

_PIPE_PATH = r"\\.\pipe\NetSpeedTrayCpuTemp-v1"
_MAX_RESPONSE_BYTES = 4096
_MAX_SAMPLE_AGE_MS = 3500.0
_CONNECT_TIMEOUT_MS = 100
_RESPONSE_TIMEOUT_SEC = 0.25
_MISSING_PIPE_RETRY_SEC = 5.0
_TRANSIENT_RETRY_SEC = 1.0


def _parse_response(payload: bytes) -> Optional[Tuple[float, str]]:
    """Return a validated (Celsius, sensor label) pair from one broker JSON line."""
    try:
        response = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(response, dict) or response.get("ok") is not True:
        return None

    age_ms = response.get("age_ms")
    if (isinstance(age_ms, bool) or not isinstance(age_ms, (int, float))
            or not math.isfinite(age_ms) or age_ms < 0 or age_ms > _MAX_SAMPLE_AGE_MS):
        return None

    for key, label in (("package_c", "CPU Package"), ("core_max_c", "Core Max")):
        value = response.get(key)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or not 0.0 < value < 150.0):
            continue
        return float(value), label
    return None


class PawnIOBrokerClient:
    """Small bounded-time client for the broker's one-request/one-response named pipe."""

    def __init__(self) -> None:
        self._retry_at = 0.0

    @staticmethod
    def _request() -> bytes:
        if sys.platform != "win32":
            return b""

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle_type = wintypes.HANDLE
        invalid_handle = ctypes.c_void_p(-1).value

        wait_named_pipe = kernel32.WaitNamedPipeW
        wait_named_pipe.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
        wait_named_pipe.restype = wintypes.BOOL

        create_file = kernel32.CreateFileW
        create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, handle_type)
        create_file.restype = handle_type

        write_file = kernel32.WriteFile
        write_file.argtypes = (handle_type, wintypes.LPCVOID, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
        write_file.restype = wintypes.BOOL

        peek_named_pipe = kernel32.PeekNamedPipe
        peek_named_pipe.argtypes = (handle_type, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(wintypes.DWORD))
        peek_named_pipe.restype = wintypes.BOOL

        read_file = kernel32.ReadFile
        read_file.argtypes = (handle_type, wintypes.LPVOID, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
        read_file.restype = wintypes.BOOL

        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (handle_type,)
        close_handle.restype = wintypes.BOOL

        if not wait_named_pipe(_PIPE_PATH, _CONNECT_TIMEOUT_MS):
            error = ctypes.get_last_error()
            raise OSError(error, "PawnIO broker pipe is not available")

        handle = create_file(_PIPE_PATH, 0x80000000 | 0x40000000, 0, None, 3, 0, None)
        if handle is None or handle == invalid_handle:
            error = ctypes.get_last_error()
            raise OSError(error, "Could not open PawnIO broker pipe")

        try:
            request = ctypes.create_string_buffer(b"GET\n")
            written = wintypes.DWORD()
            if not write_file(handle, request, 4, ctypes.byref(written), None) or written.value != 4:
                error = ctypes.get_last_error()
                raise OSError(error, "Could not send request to PawnIO broker")

            deadline = time.monotonic() + _RESPONSE_TIMEOUT_SEC
            response = bytearray()
            while time.monotonic() < deadline:
                available = wintypes.DWORD()
                if not peek_named_pipe(handle, None, 0, None, ctypes.byref(available), None):
                    error = ctypes.get_last_error()
                    raise OSError(error, "Could not read PawnIO broker pipe")
                if available.value:
                    count = min(available.value, _MAX_RESPONSE_BYTES - len(response))
                    if count <= 0:
                        raise ValueError("PawnIO broker response exceeded its size limit")
                    buffer = ctypes.create_string_buffer(count)
                    received = wintypes.DWORD()
                    if not read_file(handle, buffer, count, ctypes.byref(received), None):
                        error = ctypes.get_last_error()
                        raise OSError(error, "Could not receive PawnIO broker response")
                    response.extend(buffer.raw[:received.value])
                    if b"\n" in response:
                        return bytes(response.split(b"\n", 1)[0])
                else:
                    time.sleep(0.005)
            raise TimeoutError("PawnIO broker did not respond within the time limit")
        finally:
            close_handle(handle)

    def read_cpu_temperature(self) -> Optional[Tuple[float, str]]:
        """Return a fresh broker temperature, or None when the broker is unavailable."""
        if sys.platform != "win32":
            return None
        now = time.monotonic()
        if now < self._retry_at:
            return None
        try:
            payload = self._request()
            reading = _parse_response(payload)
            if reading is None:
                self._retry_at = now + _TRANSIENT_RETRY_SEC
                return None
            self._retry_at = 0.0
            return reading
        except (OSError, TimeoutError, ValueError) as exc:
            # The service is optional. Back off when it is stopped or restarting so the
            # monitor's one-second loop never repeatedly waits on a missing pipe.
            self._retry_at = now + _MISSING_PIPE_RETRY_SEC
            logger.debug("PawnIO broker is unavailable: %s", exc)
            return None
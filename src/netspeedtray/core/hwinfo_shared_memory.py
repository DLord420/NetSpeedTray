"""Read CPU Package temperature from HWiNFO's read-only shared-memory interface.

HWiNFO must be running with Settings -> Shared Memory Support enabled.  This module
uses only the Windows API through ctypes; it does not install or load a hardware driver.
The mapping is opened and closed for each read so a crashed/restarted HWiNFO process does
not leave a stale section handle pinned in NetSpeedTray.
"""

from __future__ import annotations

import ctypes
import logging
import math
import struct
import sys
import time
from typing import Optional, Tuple

logger = logging.getLogger("NetSpeedTray.HWiNFO")

_MAPPING_NAME = "Global\\HWiNFO_SENS_SM2"
_SIGNATURE = b"HWiS"
_HEADER_SIZE = 48  # revision 1 appends dwPollingPeriod after the original 44-byte header
_MAX_MAPPING_BYTES = 16 * 1024 * 1024
_MAX_STALE_SEC = 10.0
_TEMP_READING_TYPE = 1


def _decode_string(data: bytes, offset: int, length: int, *, utf8: bool) -> str:
    raw = data[offset:offset + length].split(b"\0", 1)[0]
    encoding = "utf-8" if utf8 else "cp1252"
    return raw.decode(encoding, errors="replace").strip()


def _parse_header(header: bytes) -> Optional[dict]:
    """Validate and decode the 44-byte SM2 header plus revision-1 polling field."""
    if len(header) < 44 or header[:4] != _SIGNATURE:
        return None

    version, revision = struct.unpack_from("<II", header, 4)
    header_size = 48 if revision >= 1 else 44
    if len(header) < header_size:
        return None
    poll_time = struct.unpack_from("<q", header, 12)[0]
    polling_period_ms = struct.unpack_from("<I", header, 44)[0] if revision >= 1 else 0
    sensor_offset, sensor_size, sensor_count, reading_offset, reading_size, reading_count = (
        struct.unpack_from("<IIIIII", header, 20)
    )

    if version not in (1, 2):
        return None
    # The documented packed layouts are 264/316 bytes for v1 and 392/460 for v2.
    min_sensor_size, min_reading_size = ((264, 316) if version == 1 else (392, 460))
    if not (min_sensor_size <= sensor_size <= 4096):
        return None
    if not (min_reading_size <= reading_size <= 8192):
        return None
    if not (0 < sensor_count <= 4096 and 0 < reading_count <= 100000):
        return None
    if sensor_offset < header_size or reading_offset < header_size:
        return None

    required = max(
        sensor_offset + sensor_size * sensor_count,
        reading_offset + reading_size * reading_count,
    )
    if required > _MAX_MAPPING_BYTES:
        return None

    return {
        "version": version,
        "revision": revision,
        "poll_time": poll_time,
        "polling_period_ms": polling_period_ms,
        "sensor_offset": sensor_offset,
        "sensor_size": sensor_size,
        "sensor_count": sensor_count,
        "reading_offset": reading_offset,
        "reading_size": reading_size,
        "reading_count": reading_count,
        "required": required,
    }


def _select_cpu_temperature(data: bytes, header: dict) -> Optional[Tuple[float, str]]:
    """Return (Celsius, sensor label), preferring CPU Package then CPU Core Max.

    Both original and user-overridden names are checked. Version 2 also appends UTF-8
    copies of the original names, while the original ANSI/user fields remain in place.
    A reading is accepted only when its parent group identifies a CPU; this prevents a
    GPU reading with a coincidental "Core" label being mistaken for the CPU (#237).
    """
    version = header["version"]
    sensor_groups = []
    for index in range(header["sensor_count"]):
        base = header["sensor_offset"] + index * header["sensor_size"]
        original = _decode_string(data, base + 8, 128, utf8=False)
        user = _decode_string(data, base + 0x88, 128, utf8=False)
        names = [name for name in (user, original) if name]
        if version >= 2:
            utf8_original = _decode_string(data, base + 0x108, 128, utf8=True)
            if utf8_original and utf8_original not in names:
                names.append(utf8_original)
        sensor_groups.append(names)

    package: Optional[float] = None
    core_max: Optional[float] = None
    for index in range(header["reading_count"]):
        base = header["reading_offset"] + index * header["reading_size"]
        reading_type, sensor_index, _reading_id = struct.unpack_from("<III", data, base)
        if reading_type != _TEMP_READING_TYPE or sensor_index >= len(sensor_groups):
            continue

        group_names = sensor_groups[sensor_index]
        if not any(name.upper().startswith("CPU") for name in group_names):
            continue

        original = _decode_string(data, base + 0x0C, 128, utf8=False)
        user = _decode_string(data, base + 0x8C, 128, utf8=False)
        labels = [label for label in (user, original) if label]
        if version >= 2:
            utf8_original = _decode_string(data, base + 0x13C, 128, utf8=True)
            if utf8_original and utf8_original not in labels:
                labels.append(utf8_original)

        value = struct.unpack_from("<d", data, base + 0x11C)[0]
        if not math.isfinite(value) or not 0.0 < value < 150.0:
            continue

        normalized_labels = {label.strip().casefold() for label in labels}
        if "cpu package" in normalized_labels:
            package = value if package is None else max(package, value)
        elif "core max" in normalized_labels:
            core_max = value if core_max is None else max(core_max, value)

    if package is not None:
        return package, "CPU Package"
    if core_max is not None:
        return core_max, "Core Max"
    return None


class HWiNFOSharedMemoryReader:
    """Small, non-blocking reader for HWiNFO's SM2 shared-memory mapping."""

    def read_cpu_temperature(self) -> Optional[Tuple[float, str]]:
        """Return a fresh CPU Package/Core Max temperature, or None if unavailable."""
        if sys.platform != "win32":
            return None

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        file_map_read = 0x0004

        open_mapping = kernel32.OpenFileMappingW
        open_mapping.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p)
        open_mapping.restype = ctypes.c_void_p

        map_view = kernel32.MapViewOfFile
        map_view.argtypes = (
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_size_t,
        )
        map_view.restype = ctypes.c_void_p

        unmap_view = kernel32.UnmapViewOfFile
        unmap_view.argtypes = (ctypes.c_void_p,)
        unmap_view.restype = ctypes.c_int

        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (ctypes.c_void_p,)
        close_handle.restype = ctypes.c_int

        handle = open_mapping(file_map_read, False, _MAPPING_NAME)
        if not handle:
            return None

        view = None
        try:
            # A zero length maps the complete existing section. Read only the header first.
            view = map_view(handle, file_map_read, 0, 0, 0)
            if not view:
                return None

            header_bytes = ctypes.string_at(view, _HEADER_SIZE)
            header = _parse_header(header_bytes)
            if header is None:
                return None

            # HWiNFO's timestamp is Unix seconds. A stale mapping is common after the
            # Free-edition 12-hour shared-memory timeout or an abnormal process exit.
            age = time.time() - header["poll_time"]
            # Revision 1 publishes HWiNFO's configured poll period. Allow three cycles
            # plus a margin, so a user-selected slow poll interval is not misclassified.
            stale_after = max(
                _MAX_STALE_SEC,
                (header["polling_period_ms"] / 1000.0) * 3.0 + 5.0,
            )
            if age < -5.0 or age > stale_after:
                return None

            snapshot = ctypes.string_at(view, header["required"])
            # Recheck signature/timestamp after copying; reject a section being torn down.
            fresh_header = _parse_header(snapshot[:_HEADER_SIZE])
            if fresh_header is None or fresh_header["poll_time"] != header["poll_time"]:
                return None
            return _select_cpu_temperature(snapshot, header)
        except (OSError, ValueError, struct.error, OverflowError) as exc:
            logger.debug("HWiNFO shared-memory read failed: %s", exc)
            return None
        finally:
            if view:
                unmap_view(view)
            close_handle(handle)
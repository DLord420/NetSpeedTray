"""Tests for the HWiNFO SM2 shared-memory parser and CPU sensor selection."""

import struct
import time

import pytest

from netspeedtray.core.hwinfo_shared_memory import (
    HWiNFOSharedMemoryReader,
    _parse_header,
    _select_cpu_temperature,
)


def _snapshot(groups, readings, *, version=2, poll_time=None):
    """Build a small packed SM2 snapshot matching HWiNFO's v1/v2 element layouts."""
    sensor_size, reading_size = ((264, 316) if version == 1 else (392, 460))
    sensor_offset = 48
    reading_offset = sensor_offset + sensor_size * len(groups)
    reading_count = len(readings)
    total = reading_offset + reading_size * reading_count
    data = bytearray(total)

    data[:4] = b"HWiS"
    struct.pack_into("<IIqIIIIII", data, 4,
                     version, 1, int(time.time() if poll_time is None else poll_time),
                     sensor_offset, sensor_size, len(groups),
                     reading_offset, reading_size, reading_count)
    struct.pack_into("<I", data, 44, 2000)  # dwPollingPeriod, revision 1

    for index, name in enumerate(groups):
        base = sensor_offset + index * sensor_size
        encoded = name.encode("utf-8")
        if version >= 2:
            data[base + 0x108:base + 0x108 + len(encoded)] = encoded
        else:
            encoded = name.encode("cp1252")
            data[base + 0x88:base + 0x88 + len(encoded)] = encoded

    for index, (sensor_index, label, value, reading_type) in enumerate(readings):
        base = reading_offset + index * reading_size
        struct.pack_into("<III", data, base, reading_type, sensor_index, index)
        encoded = label.encode("utf-8" if version >= 2 else "cp1252")
        label_offset = 0x13C if version >= 2 else 0x8C
        data[base + label_offset:base + label_offset + len(encoded)] = encoded
        struct.pack_into("<d", data, base + 0x11C, value)

    return bytes(data)


def test_v2_prefers_cpu_package_and_ignores_gpu_core():
    data = _snapshot(
        ["CPU [#0]: Intel Core Ultra 9 285K: DTS", "GPU [#0]: NVIDIA GeForce RTX 5070"],
        [(0, "CPU Package", 34.0, 1), (1, "GPU Core", 89.0, 1),
         (0, "Core Max", 33.0, 1)],
    )
    header = _parse_header(data[:48])
    assert header is not None
    assert _select_cpu_temperature(data, header) == (34.0, "CPU Package")


def test_core_max_is_fallback_when_package_is_missing():
    data = _snapshot(["CPU [#0]: Intel Core Ultra 9 285K: DTS"],
                     [(0, "Core Max", 47.0, 1)])
    header = _parse_header(data[:48])
    assert _select_cpu_temperature(data, header) == (47.0, "Core Max")


def test_gpu_group_is_never_selected_even_if_label_says_core_max():
    data = _snapshot(["GPU [#0]: NVIDIA GeForce RTX 5070"],
                     [(0, "Core Max", 91.0, 1)])
    header = _parse_header(data[:48])
    assert _select_cpu_temperature(data, header) is None


@pytest.mark.parametrize("value", [0.0, -1.0, 150.0, float("nan"), float("inf")])
def test_invalid_temperature_values_are_ignored(value):
    data = _snapshot(["CPU [#0]: Intel Core Ultra 9 285K: DTS"],
                     [(0, "CPU Package", value, 1)])
    header = _parse_header(data[:48])
    assert _select_cpu_temperature(data, header) is None


def test_non_temperature_reading_is_ignored():
    data = _snapshot(["CPU [#0]: Intel Core Ultra 9 285K: DTS"],
                     [(0, "CPU Package", 55.0, 2)])
    header = _parse_header(data[:48])
    assert _select_cpu_temperature(data, header) is None


def test_v1_layout_is_supported():
    data = _snapshot(["CPU [#0]: Intel CPU"], [(0, "CPU Package", 42.0, 1)], version=1)
    header = _parse_header(data[:48])
    assert header is not None
    assert _select_cpu_temperature(data, header) == (42.0, "CPU Package")


def test_bad_signature_and_bad_element_sizes_are_rejected():
    data = bytearray(_snapshot(["CPU"], [(0, "CPU Package", 42.0, 1)]))
    data[0:4] = b"NOPE"
    assert _parse_header(bytes(data[:48])) is None

    data = bytearray(_snapshot(["CPU"], [(0, "CPU Package", 42.0, 1)]))
    struct.pack_into("<I", data, 24, 1)  # sensor element size
    assert _parse_header(bytes(data[:48])) is None


def test_reader_is_noop_off_windows(monkeypatch):
    monkeypatch.setattr("netspeedtray.core.hwinfo_shared_memory.sys.platform", "linux")
    assert HWiNFOSharedMemoryReader().read_cpu_temperature() is None
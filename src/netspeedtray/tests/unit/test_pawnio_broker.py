"""Tests for the PawnIO broker protocol parser and CPU-temperature source priority."""
import json
from unittest.mock import MagicMock

import pytest

from netspeedtray.core.pawnio_broker import PawnIOBrokerClient, _parse_response
from netspeedtray.core.monitor_thread import StatsMonitorThread


def _payload(**overrides):
    response = {
        "ok": True,
        "package_c": 42.0,
        "core_max_c": 45.0,
        "age_ms": 700.0,
        "sampled_at_utc": "2026-12-11T12:00:00Z",
        "error": None,
    }
    response.update(overrides)
    return json.dumps(response).encode("utf-8")


def test_prefers_cpu_package_over_core_max():
    assert _parse_response(_payload()) == (42.0, "CPU Package")


def test_uses_core_max_when_package_is_unavailable():
    assert _parse_response(_payload(package_c=None)) == (45.0, "Core Max")


@pytest.mark.parametrize("payload", [
    b"",
    b"not-json",
    _payload(ok=False, error="No fresh sample"),
    _payload(age_ms=None),
    _payload(age_ms=3500.1),
    _payload(age_ms=-1),
    _payload(package_c=None, core_max_c=None),
])
def test_rejects_unavailable_stale_or_invalid_responses(payload):
    assert _parse_response(payload) is None


@pytest.mark.parametrize("invalid_package", [0, 150, "42", float("nan")])
def test_falls_back_to_core_max_when_package_value_is_invalid(invalid_package):
    assert _parse_response(_payload(package_c=invalid_package)) == (45.0, "Core Max")


def test_client_is_inert_off_windows(monkeypatch):
    monkeypatch.setattr("netspeedtray.core.pawnio_broker.sys.platform", "linux")
    assert PawnIOBrokerClient().read_cpu_temperature() is None


@pytest.fixture
def monitor_thread(q_app):
    thread = StatsMonitorThread(interval=0.1)
    thread.logger = MagicMock()
    thread._pawnio_broker = MagicMock()
    thread._lhm_http = MagicMock()
    thread._hwinfo = MagicMock()
    return thread


def test_broker_is_preferred_when_available(monitor_thread):
    monitor_thread._pawnio_broker.read_cpu_temperature.return_value = (33.0, "CPU Package")
    monitor_thread._lhm_http.get_snapshot.return_value = MagicMock(cpu_temp=61.0,
                                                                    cpu_temp_sensor="CPU Package")
    monitor_thread._hwinfo.read_cpu_temperature.return_value = (34.0, "CPU Package")

    assert monitor_thread._poll_cpu_temperature() == 33.0
    monitor_thread._lhm_http.get_snapshot.assert_not_called()
    monitor_thread._hwinfo.read_cpu_temperature.assert_not_called()


def test_existing_sources_remain_fallbacks_when_broker_is_unavailable(monitor_thread):
    monitor_thread._pawnio_broker.read_cpu_temperature.return_value = None
    monitor_thread._lhm_http.get_snapshot.return_value = MagicMock(cpu_temp=61.0,
                                                                    cpu_temp_sensor="CPU Package")

    assert monitor_thread._poll_cpu_temperature() == 61.0
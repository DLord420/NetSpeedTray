# HWiNFO CPU temperature source (prototype)

This source tree adds an optional HWiNFO64 shared-memory reader for CPU temperature.
It does not bundle or install a hardware-monitoring driver. HWiNFO64 must be running
with **Settings -> Shared Memory Support** enabled.

## CPU temperature source order

1. LibreHardwareMonitor HTTP (existing behavior)
2. HWiNFO64 shared memory (`CPU Package`, then `Core Max` fallback)
3. LibreHardwareMonitor / OpenHardwareMonitor WMI (existing behavior)
4. Windows PDH ACPI thermal zones (existing behavior)
5. Windows ACPI WMI thermal zones (existing behavior)

Only temperature readings belonging to a sensor group identified as a CPU are accepted.
This deliberately prevents a GPU reading labelled `Core` from being reported as CPU
(the original NetSpeedTray issue #237). The reader validates the shared-memory header,
uses the element strides reported by HWiNFO, checks the sensor-poll timestamp, and opens
and closes the mapping on each poll so a dead HWiNFO mapping is not held across restarts.

HWiNFO Free stops publishing shared memory after approximately 12 hours. When its data
becomes stale or unavailable, NetSpeedTray falls through to its existing sensor sources.

## Build a separate test executable on Windows

Use the repository's existing Windows virtual environment and dependencies:

```powershell
cd .\build
.\build-exe-only.bat
```

The output is `build\exe\NetSpeedTray-v2.2.2.exe`. Keep the existing NetSpeedTray
installation untouched and run this executable separately for testing. The EXE-only
script requires the repository-root `.venv` (or the `NST_VENV` environment override)
and PyInstaller already installed in that environment.

## Tests

The new parser tests are in `src/netspeedtray/tests/unit/test_hwinfo_shared_memory.py`.
Run the full unit suite from the repository root with the project's development
environment:

```powershell
.\.venv\Scripts\python.exe -m pytest src\netspeedtray\tests\unit\test_hwinfo_shared_memory.py src\netspeedtray\tests\unit\test_cpu_temp_source_order.py src\netspeedtray\tests\unit\test_cpu_temp_sensor_selection.py
```
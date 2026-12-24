# NetSpeedTray CPU broker integration (prototype)

This patch adds an optional CPU-temperature source for the local `NetSpeedTrayCpuBroker`
Windows service. The service must already be installed and running. The service should be configured for Automatic startup so it is available after sign-in and restart:

NetSpeedTray itself runs unelevated. It does **not** open the PawnIO device, load `IntelMSR.bin`,
or read MSRs. It sends the fixed `GET` request to the local named pipe
`\\.\pipe\NetSpeedTrayCpuTemp-v1` and validates the returned JSON and sample age. The broker
returns only CPU Package and Core Max temperatures.

## CPU temperature source order

1. NetSpeedTray CPU broker (local PawnIO service)
2. LibreHardwareMonitor HTTP
3. HWiNFO64 shared memory
4. LibreHardwareMonitor / OpenHardwareMonitor WMI
5. Windows PDH ACPI thermal zones
6. Windows ACPI WMI thermal zones

If the broker is stopped or unavailable, NetSpeedTray backs off and continues to the existing
sensor sources. It does not repeatedly wait on a missing pipe every monitor cycle. The broker
client has bounded connection and response waits and never changes the service or PawnIO
configuration.

## Build and test

Use the existing **Build NetSpeedTray with HWiNFO** GitHub Actions workflow. It applies the
HWiNFO patch and then the PawnIO integration patch, runs the targeted CPU-temperature tests, and
produces the normal portable ZIP artifact. Keep the existing installed NetSpeedTray files
untouched during the first test; run the extracted portable build separately.
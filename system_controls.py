"""System-level controls for Mio (Windows).

Exposes volume, brightness, lock/shutdown/restart, Wi-Fi, and Bluetooth
controls.  Each network-toggle function validates actual execution results
and returns explicit error strings on failure (no silent successes).

TOOL_SCHEMAS is exported at module level so that tool_registry (or any
loader) can register each control as a distinct LLM-callable tool.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
from typing import Any, Final

log = logging.getLogger("mio")

DEFAULT_STEP: Final[int] = 10


# ---------------------------------------------------------------------------
# Volume (pycaw)
# ---------------------------------------------------------------------------

def _get_volume_interface():
    """Get the Windows audio endpoint volume interface via pycaw."""
    from comtypes import CLSCTX_ALL, cast, POINTER
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    devices = AudioUtilities.GetSpeakers()
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def volume_up(step: int = DEFAULT_STEP) -> str:
    """Increase system volume."""
    try:
        vol = _get_volume_interface()
        current = vol.GetMasterVolumeLevelScalar()
        new_level = min(1.0, current + step / 100)
        vol.SetMasterVolumeLevelScalar(new_level, None)
        return f"Volume up to {int(new_level * 100)}%!"
    except Exception as e:
        log.error("Volume up error: %s", e)
        return "I couldn't change the volume."


def volume_down(step: int = DEFAULT_STEP) -> str:
    """Decrease system volume."""
    try:
        vol = _get_volume_interface()
        current = vol.GetMasterVolumeLevelScalar()
        new_level = max(0.0, current - step / 100)
        vol.SetMasterVolumeLevelScalar(new_level, None)
        return f"Volume down to {int(new_level * 100)}%!"
    except Exception as e:
        log.error("Volume down error: %s", e)
        return "I couldn't change the volume."


def mute_toggle() -> str:
    """Toggle system mute."""
    try:
        vol = _get_volume_interface()
        is_muted = vol.GetMute()
        vol.SetMute(not is_muted, None)
        return "Unmuted!" if is_muted else "Muted!"
    except Exception as e:
        log.error("Mute toggle error: %s", e)
        return "I couldn't toggle mute."


# ---------------------------------------------------------------------------
# Brightness (WMI via PowerShell)
# ---------------------------------------------------------------------------

def _get_brightness() -> int:
    """Get current screen brightness (0-100)."""
    result = subprocess.run(
        [
            "powershell", "-Command",
            "(Get-WmiObject -Namespace root/WMI "
            "-Class WmiMonitorBrightness).CurrentBrightness",
        ],
        capture_output=True, text=True, timeout=5,
    )
    return int(result.stdout.strip())


def set_brightness(level: int) -> str:
    """Set screen brightness to a specific level (0-100)."""
    level = max(0, min(100, level))
    try:
        subprocess.run(
            [
                "powershell", "-Command",
                "(Get-WmiObject -Namespace root/WMI "
                f"-Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {level})",
            ],
            capture_output=True, timeout=5,
        )
        return f"Brightness set to {level}%!"
    except Exception as e:
        log.error("Set brightness error: %s", e)
        return "I couldn't set the brightness. This might not work on desktops."


def brightness_up(step: int = DEFAULT_STEP) -> str:
    """Increase screen brightness."""
    try:
        current = _get_brightness()
        return set_brightness(min(100, current + step))
    except Exception as e:
        log.error("Brightness up error: %s", e)
        return "I couldn't change the brightness. This might not work on desktops."


def brightness_down(step: int = DEFAULT_STEP) -> str:
    """Decrease screen brightness."""
    try:
        current = _get_brightness()
        return set_brightness(max(0, current - step))
    except Exception as e:
        log.error("Brightness down error: %s", e)
        return "I couldn't change the brightness. This might not work on desktops."


# ---------------------------------------------------------------------------
# Lock / Shutdown / Restart
# ---------------------------------------------------------------------------

def lock_screen() -> str:
    """Lock the Windows screen."""
    try:
        ctypes.windll.user32.LockWorkStation()
        return "Locking your screen!"
    except Exception as e:
        log.error("Lock screen error: %s", e)
        return "I couldn't lock the screen."


def shutdown() -> str:
    """Shut down the computer (5-second delay for safety)."""
    try:
        subprocess.run(["shutdown", "/s", "/t", "5"], capture_output=True)
        return "Shutting down in 5 seconds! See you later!"
    except Exception as e:
        log.error("Shutdown error: %s", e)
        return "I couldn't initiate shutdown."


def restart() -> str:
    """Restart the computer (5-second delay for safety)."""
    try:
        subprocess.run(["shutdown", "/r", "/t", "5"], capture_output=True)
        return "Restarting in 5 seconds!"
    except Exception as e:
        log.error("Restart error: %s", e)
        return "I couldn't initiate restart."


# ---------------------------------------------------------------------------
# Wi-Fi  (netsh — requires Administrator)
# ---------------------------------------------------------------------------

def toggle_wifi(state: str = "toggle") -> str:
    """Toggle Wi-Fi on, off, or auto-detect current state and flip it.

    Parameters
    ----------
    state:
        ``"on"`` to enable, ``"off"`` to disable, ``"toggle"`` (default)
        to detect the current state and flip it.

    Returns an explicit success or error string.  Never returns a false
    success when the underlying command actually failed.
    """
    try:
        # Detect current state so we know the adapter name and status.
        probe = subprocess.run(
            ["netsh", "interface", "show", "interface"],
            capture_output=True, text=True, timeout=5,
        )
        if probe.returncode != 0:
            log.error("netsh probe failed (rc=%d): %s", probe.returncode, probe.stderr)
            return "Error: Could not query network interfaces."

        # Find the Wi-Fi adapter line.
        adapter_name: str | None = None
        is_enabled = False
        for line in probe.stdout.splitlines():
            if "wi-fi" in line.lower() or "wireless" in line.lower():
                # Columns: Admin State / State / Type / Interface Name
                parts = line.split()
                if len(parts) >= 4:
                    adapter_name = " ".join(parts[3:])
                    is_enabled = parts[0].lower() == "enabled"
                break

        if adapter_name is None:
            return "Error: No Wi-Fi adapter found on this machine."

        # Decide desired action.
        if state == "on":
            target_admin = "enabled"
        elif state == "off":
            target_admin = "disabled"
        else:
            target_admin = "disabled" if is_enabled else "enabled"

        result = subprocess.run(
            [
                "netsh", "interface", "set", "interface",
                adapter_name, f"admin={target_admin}",
            ],
            capture_output=True, text=True, timeout=10,
        )

        if result.returncode != 0:
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            detail = stderr or stdout or "unknown error"
            # netsh returns exit-code 1 and a stderr message when non-elevated.
            if "requires elevation" in detail.lower() or "access is denied" in detail.lower():
                log.error("Wi-Fi toggle denied — needs Administrator: %s", detail)
                return (
                    "Error: Cannot toggle Wi-Fi. "
                    "Please run the assistant as Administrator."
                )
            log.error("netsh set interface failed (rc=%d): %s", result.returncode, detail)
            return f"Error: Wi-Fi command failed — {detail}"

        friendly = "on" if target_admin == "enabled" else "off"
        return f"Wi-Fi turned {friendly}!"

    except subprocess.TimeoutExpired:
        return "Error: The Wi-Fi command timed out."
    except FileNotFoundError:
        return "Error: netsh not found. Is this a Windows machine?"
    except Exception as e:
        log.error("Wi-Fi toggle error: %s", e)
        return f"Error: Could not toggle Wi-Fi — {e}"


# ---------------------------------------------------------------------------
# Bluetooth  (PowerShell + Windows.Devices.Radios — requires Administrator)
# ---------------------------------------------------------------------------

# PowerShell script that enumerates Bluetooth radios via WinRT and sets
# the state.  Works on Windows 10 1803+ and Windows 11.
_BT_PS_SCRIPT = r"""
[CmdletBinding()]
param([string]$DesiredState)

Add-Type -AssemblyName System.Runtime.WindowsRuntime

# Helper to await WinRT IAsyncOperation
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object {
        $_.Name -eq 'AsTask' -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

# Request access to radios
[Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime] | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])

if ($radios -ne 'Allowed') {
    Write-Error "RadioAccessDenied: access=$radios"
    exit 1
}

$allRadios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$btRadios = $allRadios | Where-Object { $_.Kind -eq 'Bluetooth' }

if (-not $btRadios) {
    Write-Error "NoBluetoothRadio"
    exit 2
}

foreach ($radio in $btRadios) {
    $target = if ($DesiredState -eq 'on') { 'On' }
              elseif ($DesiredState -eq 'off') { 'Off' }
              else {
                  if ($radio.State -eq 'On') { 'Off' } else { 'On' }
              }
    $setResult = Await ($radio.SetStateAsync($target)) ([Windows.Devices.Radios.RadioAccessStatus])
    if ($setResult -ne 'Allowed') {
        Write-Error "SetStateFailed: $setResult"
        exit 3
    }
    Write-Output $target
}
"""


def toggle_bluetooth(state: str = "toggle") -> str:
    """Toggle Bluetooth on, off, or auto-flip.

    Parameters
    ----------
    state:
        ``"on"`` to enable, ``"off"`` to disable, ``"toggle"`` (default)
        to detect current state and flip.

    Returns an explicit success or error string.
    """
    try:
        result = subprocess.run(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-Command", _BT_PS_SCRIPT,
            ],
            input=f'-DesiredState "{state}"',
            capture_output=True, text=True, timeout=15,
        )

        stdout = result.stdout.strip()
        stderr = result.stderr.strip()

        if result.returncode == 1 and "RadioAccessDenied" in stderr:
            log.error("Bluetooth toggle denied: %s", stderr)
            return (
                "Error: Cannot toggle Bluetooth. "
                "Please run the assistant as Administrator."
            )
        if result.returncode == 2 and "NoBluetoothRadio" in stderr:
            log.error("No Bluetooth radio found: %s", stderr)
            return "Error: No Bluetooth adapter found on this machine."
        if result.returncode == 3 and "SetStateFailed" in stderr:
            log.error("Bluetooth SetState failed: %s", stderr)
            return "Error: Failed to change Bluetooth state. Try running as Administrator."
        if result.returncode != 0:
            detail = stderr or stdout or "unknown error"
            log.error("Bluetooth toggle failed (rc=%d): %s", result.returncode, detail)
            return f"Error: Bluetooth command failed — {detail}"

        final_state = stdout.strip().lower()
        friendly = "on" if final_state == "on" else "off"
        return f"Bluetooth turned {friendly}!"

    except subprocess.TimeoutExpired:
        return "Error: The Bluetooth command timed out."
    except FileNotFoundError:
        return "Error: PowerShell not found. Is this a Windows machine?"
    except Exception as e:
        log.error("Bluetooth toggle error: %s", e)
        return f"Error: Could not toggle Bluetooth — {e}"


# ---------------------------------------------------------------------------
# Tool Schemas — exported for tool_registry
# ---------------------------------------------------------------------------

TOGGLE_WIFI_SCHEMA: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "toggle_wifi",
        "description": (
            "Turn Wi-Fi on, off, or toggle its current state on this Windows PC. "
            "Requires Administrator privileges."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "enum": ["on", "off", "toggle"],
                    "description": (
                        "Desired Wi-Fi state: 'on' to enable, 'off' to disable, "
                        "'toggle' to flip the current state."
                    ),
                },
            },
            "required": [],
        },
    },
}

TOGGLE_BLUETOOTH_SCHEMA: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "toggle_bluetooth",
        "description": (
            "Turn Bluetooth on, off, or toggle its current state on this Windows PC. "
            "Requires Administrator privileges."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "enum": ["on", "off", "toggle"],
                    "description": (
                        "Desired Bluetooth state: 'on' to enable, 'off' to disable, "
                        "'toggle' to flip the current state."
                    ),
                },
            },
            "required": [],
        },
    },
}

TOOL_SCHEMAS: Final[list[dict[str, Any]]] = [
    TOGGLE_WIFI_SCHEMA,
    TOGGLE_BLUETOOTH_SCHEMA,
]
"""All tool schemas exported by this module.

Usage in tool_registry registration::

    from system_controls import TOOL_SCHEMAS, toggle_wifi, toggle_bluetooth

    HANDLER_MAP = {
        "toggle_wifi": toggle_wifi,
        "toggle_bluetooth": toggle_bluetooth,
    }
    for schema in TOOL_SCHEMAS:
        name = schema["function"]["name"]
        registry.register_tool(schema=schema, handler=HANDLER_MAP[name])
"""

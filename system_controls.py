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
import os
import subprocess
from contextlib import contextmanager
from typing import Any, Final

log = logging.getLogger("mio")

DEFAULT_STEP: Final[int] = 10


# ---------------------------------------------------------------------------
# Volume (pycaw)
# ---------------------------------------------------------------------------

@contextmanager
def _get_volume_interface():
    """Get the Windows audio endpoint volume interface via pycaw."""
    from comtypes import CLSCTX_ALL, CoInitialize, CoUninitialize, cast, POINTER
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    CoInitialize()
    try:
        speakers = AudioUtilities.GetSpeakers()
        if hasattr(speakers, "EndpointVolume"):
            yield speakers.EndpointVolume
        else:
            interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            yield cast(interface, POINTER(IAudioEndpointVolume))
    finally:
        CoUninitialize()


def volume_up(step: int = DEFAULT_STEP) -> str:
    """Increase system volume."""
    try:
        with _get_volume_interface() as vol:
            current = vol.GetMasterVolumeLevelScalar()
            new_level = min(1.0, current + step / 100)
            vol.SetMasterVolumeLevelScalar(new_level, None)
            return f"Volume up to {round(vol.GetMasterVolumeLevelScalar() * 100)}%!"
    except Exception as e:
        log.error("Volume up error: %s", e)
        return "I couldn't change the volume."


def volume_down(step: int = DEFAULT_STEP) -> str:
    """Decrease system volume."""
    try:
        with _get_volume_interface() as vol:
            current = vol.GetMasterVolumeLevelScalar()
            new_level = max(0.0, current - step / 100)
            vol.SetMasterVolumeLevelScalar(new_level, None)
            return f"Volume down to {round(vol.GetMasterVolumeLevelScalar() * 100)}%!"
    except Exception as e:
        log.error("Volume down error: %s", e)
        return "I couldn't change the volume."


def mute_toggle(muted: bool | None = None) -> str:
    """Toggle system mute."""
    try:
        with _get_volume_interface() as vol:
            vol.SetMute(not vol.GetMute() if muted is None else muted, None)
            return "Muted!" if vol.GetMute() else "Unmuted!"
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
        subprocess.run(["shutdown", "/s", "/t", "5"], capture_output=True, check=True, timeout=5)
        return "Shutting down in 5 seconds! See you later!"
    except Exception as e:
        log.error("Shutdown error: %s", e)
        return "I couldn't initiate shutdown."


def restart() -> str:
    """Restart the computer (5-second delay for safety)."""
    try:
        subprocess.run(["shutdown", "/r", "/t", "5"], capture_output=True, check=True, timeout=5)
        return "Restarting in 5 seconds!"
    except Exception as e:
        log.error("Restart error: %s", e)
        return "I couldn't initiate restart."


# ---------------------------------------------------------------------------
# Wi-Fi  (netsh — requires Administrator)
# ---------------------------------------------------------------------------

def _wifi_adapter(name: str | None = None) -> tuple[str, bool] | None:
    probe = subprocess.run(
        ["netsh", "interface", "show", "interface"], capture_output=True, text=True, timeout=5, check=True,
    )
    for line in probe.stdout.splitlines():
        parts = line.split(maxsplit=3)
        if len(parts) != 4 or parts[0].casefold() not in {"enabled", "disabled"}:
            continue
        adapter = parts[3].strip()
        if adapter == name or (name is None and any(word in adapter.casefold() for word in ("wi-fi", "wifi", "wireless"))):
            return adapter, parts[0].casefold() == "enabled"
    return None


def _set_wifi_elevated(adapter: str, target: str) -> bool:
    # Only this fixed network operation may run elevated. Pass adapter data as
    # an argument, never as PowerShell code.
    if any(char in adapter for char in ('"', "\r", "\n", "\0")):
        return False
    arguments = subprocess.list2cmdline(["interface", "set", "interface", f"name={adapter}", f"admin={target}"])
    script = (
        "$ErrorActionPreference='Stop'; "
        "$p=Start-Process -FilePath (Join-Path ([Environment]::SystemDirectory) 'netsh.exe') "
        "-ArgumentList $env:MIO_WIFI_ARGUMENTS -Verb RunAs -WindowStyle Hidden -Wait -PassThru; "
        "exit $p.ExitCode"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "MIO_WIFI_ARGUMENTS": arguments},
        capture_output=True, text=True, timeout=45,
    )
    return result.returncode == 0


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
        if state not in {"on", "off", "toggle"}:
            return "Specify Wi-Fi on or off."
        current = _wifi_adapter()
        if current is None:
            return "Error: No Wi-Fi adapter found on this machine."
        adapter_name, is_enabled = current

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
                f"name={adapter_name}", f"admin={target_admin}",
            ],
            capture_output=True, text=True, timeout=10,
        )

        if result.returncode != 0:
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            detail = stderr or stdout or "unknown error"
            # netsh returns exit-code 1 and a stderr message when non-elevated.
            if "requires elevation" in detail.lower() or "access is denied" in detail.lower():
                if not _set_wifi_elevated(adapter_name, target_admin):
                    return "Windows did not approve the Wi-Fi change. You can try again or use Network settings."
            else:
                log.error("netsh set interface failed (rc=%d): %s", result.returncode, detail)
                return f"Error: Wi-Fi command failed — {detail}"

        if _wifi_adapter(adapter_name) != (adapter_name, target_admin == "enabled"):
            return "I couldn't verify the Wi-Fi state. Check Windows Network settings."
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
$ErrorActionPreference = 'Stop'
$DesiredState = $env:MIO_BLUETOOTH_STATE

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
    for ($attempt = 0; $attempt -lt 15 -and $radio.State -ne $target; $attempt++) {
        Start-Sleep -Milliseconds 150
    }
    if ($radio.State -ne $target) {
        Write-Error "SetStateFailed: state=$($radio.State)"
        exit 3
    }
    Write-Output $radio.State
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
        if state not in {"on", "off", "toggle"}:
            return "Specify Bluetooth on or off."
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _BT_PS_SCRIPT],
            env={**os.environ, "MIO_BLUETOOTH_STATE": state},
            capture_output=True, text=True, timeout=15,
        )

        stdout = result.stdout.strip()
        stderr = result.stderr.strip()

        if result.returncode and "RadioAccessDenied" in stderr:
            log.error("Bluetooth toggle denied: %s", stderr)
            return (
                "Error: Cannot toggle Bluetooth. "
                "Windows denied radio access. Check Bluetooth settings."
            )
        if result.returncode and "NoBluetoothRadio" in stderr:
            log.error("No Bluetooth radio found: %s", stderr)
            return "Error: No Bluetooth adapter found on this machine."
        if result.returncode and "SetStateFailed" in stderr:
            log.error("Bluetooth SetState failed: %s", stderr)
            return "I couldn't verify the Bluetooth state. Check Windows Bluetooth settings."
        if result.returncode != 0:
            detail = stderr or stdout or "unknown error"
            log.error("Bluetooth toggle failed (rc=%d): %s", result.returncode, detail)
            return f"Error: Bluetooth command failed — {detail}"

        states = {line.strip().casefold() for line in stdout.splitlines() if line.strip()}
        if state != "toggle" and states != {state}:
            return "I couldn't verify the requested Bluetooth state. Check Windows Bluetooth settings."
        if states == {"on"} or states == {"off"}:
            return f"Bluetooth turned {states.pop()}!"
        return "Bluetooth radios report different states. Check Windows Bluetooth settings."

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

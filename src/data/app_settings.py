"""Lightweight persistent application settings (sequencer feature — Phase 1).

Remembers cross-launch pointers — currently the last-used preset file —
so the GUI can auto-load it on startup.

**Choice of backend:** a tiny JSON file in the per-user data directory
(``~/.emstat_pico_mux16/app_settings.json``) rather than ``QSettings``.
The JSON store imports and round-trips with NO running ``QApplication``,
so the get/set helpers and their tests are fully headless; it also lives
beside the externalized preset store, keeping all user data in one place.
The store path is overridable (``path=``) so tests can point at a temp
file and never touch the real user store.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
from typing import Optional

from src.data.paths import USER_DATA_DIR, default_export_dir

__all__ = [
    "DEFAULT_MCP_PORT",
    "default_export_dir",
    "get_agent_api_key",
    "get_agent_max_abs_potential_v",
    "get_agent_max_duration_s",
    "get_agent_model",
    "get_agent_memory_dir",
    "get_electrode_presets_path",
    "get_export_dir",
    "get_last_preset_file",
    "get_mains_cancelling_hz",
    "get_mcp_server_enabled",
    "get_mcp_server_port",
    "get_mcp_server_token",
    "new_mcp_server_token",
    "set_agent_api_key",
    "set_agent_max_abs_potential_v",
    "set_agent_max_duration_s",
    "set_agent_model",
    "set_agent_memory_dir",
    "set_electrode_presets_path",
    "set_export_dir",
    "set_last_preset_file",
    "set_mains_cancelling_hz",
    "set_mcp_server_enabled",
]

logger = logging.getLogger(__name__)

# Per-user data directory (shared with the preset store via
# src/data/paths.py — single source of truth).
_USER_DATA_DIR = USER_DATA_DIR
_DEFAULT_SETTINGS_FILE = os.path.join(
    _USER_DATA_DIR, "app_settings.json"
)

_LAST_PRESET_FILE_KEY = "last_preset_file"
_EXPORT_DIR_KEY = "export_dir"
_MAINS_CANCELLING_KEY = "mains_cancelling_hz"
#: What the switch cancels until the person picks something else.
_DEFAULT_MAINS_HZ = 60
_AGENT_API_KEY_KEY = "agent_api_key"
_AGENT_MODEL_KEY = "agent_model"
_AGENT_MAX_POTENTIAL_KEY = "agent_max_abs_potential_v"
_AGENT_MAX_DURATION_KEY = "agent_max_duration_s"
_ELECTRODE_PRESETS_PATH_KEY = "electrode_presets_path"
_AGENT_MEMORY_DIR_KEY = "agent_memory_dir"
#: Folder name of the default memory folder, beside the settings file.
_DEFAULT_MEMORY_DIR_NAME = "memories"


def _resolve_path(path: Optional[str]) -> str:
    """Return the settings-file path, defaulting to the user store.

    Args:
        path: Explicit path override, or ``None`` for the default.

    Returns:
        The resolved settings file path.
    """
    return path if path is not None else _DEFAULT_SETTINGS_FILE


def _read(path: Optional[str] = None) -> dict[str, object]:
    """Read the settings dict, tolerating a missing/corrupt file.

    Args:
        path: Optional settings-file path override.

    Returns:
        The parsed settings mapping, or an empty dict on any failure.
    """
    resolved = _resolve_path(path)
    if not os.path.isfile(resolved):
        return {}
    try:
        with open(resolved, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        logger.warning(
            "Settings file %s is not an object; ignoring", resolved
        )
        return {}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(
            "Failed to read settings from %s: %s", resolved, e
        )
        return {}


def _write(data: dict[str, object], path: Optional[str] = None) -> None:
    """Persist the settings dict, creating the directory as needed.

    Args:
        data: Settings mapping to write.
        path: Optional settings-file path override.
    """
    resolved = _resolve_path(path)
    directory = os.path.dirname(resolved)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(resolved, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def get_last_preset_file(
    path: Optional[str] = None,
) -> Optional[str]:
    """Return the remembered last-used preset file path.

    Args:
        path: Optional settings-file path override (for tests).

    Returns:
        The stored preset-file path, or ``None`` if unset.
    """
    value = _read(path).get(_LAST_PRESET_FILE_KEY)
    return value if isinstance(value, str) and value else None


def set_last_preset_file(
    preset_file: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear) the last-used preset file path.

    Args:
        preset_file: Preset-file path to remember, or ``None`` to clear.
        path: Optional settings-file path override (for tests).
    """
    data = _read(path)
    if preset_file:
        data[_LAST_PRESET_FILE_KEY] = preset_file
    else:
        data.pop(_LAST_PRESET_FILE_KEY, None)
    _write(data, path)


def get_mains_cancelling_hz(path: Optional[str] = None) -> Optional[int]:
    """Return the mains frequency the window's switch cancels.

    ``None`` is off, which the person must have picked (it is stored as 0).
    A missing or unusable value means the default, 60 Hz.
    """
    value = _read(path).get(_MAINS_CANCELLING_KEY)
    if isinstance(value, bool) or value not in (0, 50, 60):
        return _DEFAULT_MAINS_HZ
    return int(value) or None


def set_mains_cancelling_hz(
    mains_hz: Optional[int], path: Optional[str] = None
) -> None:
    """Remember the mains frequency of the switch (``None`` for off)."""
    data = _read(path)
    data[_MAINS_CANCELLING_KEY] = int(mains_hz or 0)
    _write(data, path)


def get_agent_api_key(path: Optional[str] = None) -> Optional[str]:
    """Return the stored Anthropic API key, or ``None`` if unset.

    ``None`` means "fall back to the ``ANTHROPIC_API_KEY`` environment
    variable" (the Anthropic SDK reads it automatically when no key is
    passed).

    Args:
        path: Optional settings-file path override (for tests).
    """
    value = _read(path).get(_AGENT_API_KEY_KEY)
    return value if isinstance(value, str) and value else None


def set_agent_api_key(
    key: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear) the agent's Anthropic API key.

    The key is persisted in the per-user settings file (plain JSON in
    the user's home directory, same trust level as a ``.env`` file).
    Passing ``None``/"" clears it so the environment variable is used.

    Args:
        key: API key to remember, or ``None``/"" to clear.
        path: Optional settings-file path override (for tests).
    """
    data = _read(path)
    if key:
        data[_AGENT_API_KEY_KEY] = key
    else:
        data.pop(_AGENT_API_KEY_KEY, None)
    _write(data, path)


def get_agent_model(path: Optional[str] = None) -> Optional[str]:
    """Return the stored agent model id, or ``None`` if unset.

    Args:
        path: Optional settings-file path override (for tests).
    """
    value = _read(path).get(_AGENT_MODEL_KEY)
    return value if isinstance(value, str) and value else None


def set_agent_model(
    model: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear) the agent model id.

    Args:
        model: Model id to remember, or ``None``/"" to clear.
        path: Optional settings-file path override (for tests).
    """
    data = _read(path)
    if model:
        data[_AGENT_MODEL_KEY] = model
    else:
        data.pop(_AGENT_MODEL_KEY, None)
    _write(data, path)


def _positive_setting(key: str, path: Optional[str]) -> Optional[float]:
    """Return a stored limit, or ``None`` when unset or unusable.

    A value that is not a positive, finite number is ignored with a
    warning, so a typo can never switch a limit off.
    """
    value = _read(path).get(key)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        logger.warning(
            "Setting %s = %r must be a positive number; using the default.",
            key,
            value,
        )
        return None
    return float(value)


def _store_setting(
    key: str, value: Optional[float], path: Optional[str]
) -> None:
    data = _read(path)
    if value is None:
        data.pop(key, None)
    else:
        data[key] = float(value)
    _write(data, path)


def get_agent_max_abs_potential_v(
    path: Optional[str] = None,
) -> Optional[float]:
    """Return the largest |potential| in volts an agent request may use.

    ``None`` means "use the built-in default" (see
    ``src.agent.request_limits``).

    Args:
        path: Optional settings-file path override (for tests).
    """
    return _positive_setting(_AGENT_MAX_POTENTIAL_KEY, path)


def set_agent_max_abs_potential_v(
    volts: Optional[float], path: Optional[str] = None
) -> None:
    """Store (or clear with ``None``) the agent potential limit in volts.

    Args:
        volts: A positive, finite number, or ``None`` to clear.
        path: Optional settings-file path override (for tests).

    Raises:
        ValueError: If *volts* is not a positive, finite number.
    """
    if volts is not None and not (math.isfinite(volts) and volts > 0):
        raise ValueError(f"potential limit must be above zero, got {volts!r}")
    _store_setting(_AGENT_MAX_POTENTIAL_KEY, volts, path)


def get_agent_max_duration_s(path: Optional[str] = None) -> Optional[float]:
    """Return the longest run time in seconds an agent request may take.

    ``None`` means "use the built-in default".

    Args:
        path: Optional settings-file path override (for tests).
    """
    return _positive_setting(_AGENT_MAX_DURATION_KEY, path)


def set_agent_max_duration_s(
    seconds: Optional[float], path: Optional[str] = None
) -> None:
    """Store (or clear with ``None``) the agent duration limit in seconds.

    Args:
        seconds: A positive, finite number, or ``None`` to clear.
        path: Optional settings-file path override (for tests).

    Raises:
        ValueError: If *seconds* is not a positive, finite number.
    """
    if seconds is not None and not (math.isfinite(seconds) and seconds > 0):
        raise ValueError(f"duration limit must be above zero, got {seconds!r}")
    _store_setting(_AGENT_MAX_DURATION_KEY, seconds, path)


def get_electrode_presets_path(path: Optional[str] = None) -> Optional[str]:
    """Return where the electrode setups file lives, as stored.

    ``None`` means "use the default file" (see
    ``src.data.electrode_presets``). A value that is not a non-empty text,
    or that names an existing folder, is ignored with a warning, so a typo
    falls back to the default instead of breaking the setups.

    Args:
        path: Optional settings-file path override (for tests).
    """
    value = _read(path).get(_ELECTRODE_PRESETS_PATH_KEY)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        logger.warning(
            "Setting %s = %r must be a file path; using the default.",
            _ELECTRODE_PRESETS_PATH_KEY,
            value,
        )
        return None
    if os.path.isdir(os.path.expanduser(value.strip())):
        logger.warning(
            "Setting %s = %r is a folder, not a file; using the default.",
            _ELECTRODE_PRESETS_PATH_KEY,
            value,
        )
        return None
    return value.strip()


def set_electrode_presets_path(
    value: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear with ``None`` or ``""``) the electrode setups file path.

    A relative path is read relative to the settings folder; ``~`` is the
    home folder. The file need not exist yet.

    Args:
        value: A file path, or ``None``/"" to go back to the default file.
        path: Optional settings-file path override (for tests).

    Raises:
        ValueError: If *value* is not text, or names an existing folder.
    """
    data = _read(path)
    if value is None or (isinstance(value, str) and not value.strip()):
        data.pop(_ELECTRODE_PRESETS_PATH_KEY, None)
    else:
        if not isinstance(value, str):
            raise ValueError(f"electrode presets path must be text, got {value!r}")
        if os.path.isdir(os.path.expanduser(value.strip())):
            raise ValueError(f"{value!r} is a folder; choose a file.")
        data[_ELECTRODE_PRESETS_PATH_KEY] = value.strip()
    _write(data, path)


def get_agent_memory_dir(path: Optional[str] = None) -> str:
    """Return the folder that holds the agent's memory notes.

    With nothing stored it is ``memories`` beside the settings file
    (``~/.emstat_pico_mux16/memories``). ``~`` is the home folder, and a
    relative path is read from the settings folder, not the working folder.
    A value that is not a non-empty text, or that names an existing file,
    is ignored with a warning, so a typo falls back to the default. The
    folder need not exist: the first saved note creates it.

    Args:
        path: Optional settings-file path override (for tests).
    """
    settings_dir = os.path.dirname(os.path.abspath(_resolve_path(path)))
    default = os.path.join(settings_dir, _DEFAULT_MEMORY_DIR_NAME)
    value = _read(path).get(_AGENT_MEMORY_DIR_KEY)
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        logger.warning(
            "Setting %s = %r must be a folder path; using the default.",
            _AGENT_MEMORY_DIR_KEY,
            value,
        )
        return default
    folder = _memory_dir_from(value, settings_dir)
    if os.path.isfile(folder):
        logger.warning(
            "Setting %s = %r is a file, not a folder; using the default.",
            _AGENT_MEMORY_DIR_KEY,
            value,
        )
        return default
    return folder


def _memory_dir_from(value: str, settings_dir: str) -> str:
    """Resolve a stored memory folder: ``~`` first, then the settings folder."""
    folder = os.path.expanduser(value.strip())
    if not os.path.isabs(folder):
        folder = os.path.join(settings_dir, folder)
    return os.path.normpath(folder)


def set_agent_memory_dir(
    value: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear with ``None`` or ``""``) the memory notes folder.

    Args:
        value: A folder path, or ``None``/"" to go back to the default.
        path: Optional settings-file path override (for tests).

    Raises:
        ValueError: If *value* is not text, or names an existing file.
    """
    data = _read(path)
    if value is None or (isinstance(value, str) and not value.strip()):
        data.pop(_AGENT_MEMORY_DIR_KEY, None)
    else:
        if not isinstance(value, str):
            raise ValueError(f"memory folder must be text, got {value!r}")
        # Checked where get_agent_memory_dir will look, so a relative path
        # is judged against the settings folder, not the working folder.
        settings_dir = os.path.dirname(os.path.abspath(_resolve_path(path)))
        if os.path.isfile(_memory_dir_from(value, settings_dir)):
            raise ValueError(f"{value!r} is a file; choose a folder.")
        data[_AGENT_MEMORY_DIR_KEY] = value.strip()
    _write(data, path)


def get_export_dir(path: Optional[str] = None) -> str:
    """Return the configured export directory, or the build default.

    Falls back to :func:`default_export_dir` when the user has not set
    an override, so callers always receive a usable path.

    Args:
        path: Optional settings-file path override (for tests).

    Returns:
        The export directory to write results into.
    """
    value = _read(path).get(_EXPORT_DIR_KEY)
    if isinstance(value, str) and value:
        return value
    return default_export_dir()


def set_export_dir(
    export_dir: Optional[str], path: Optional[str] = None
) -> None:
    """Store (or clear) the export directory override.

    Passing ``None`` or an empty string clears the override so
    :func:`get_export_dir` reverts to :func:`default_export_dir`.

    Args:
        export_dir: Directory to remember, or ``None``/"" to clear.
        path: Optional settings-file path override (for tests).
    """
    data = _read(path)
    if export_dir:
        data[_EXPORT_DIR_KEY] = export_dir
    else:
        data.pop(_EXPORT_DIR_KEY, None)
    _write(data, path)


# ---- MCP server (outside clients drive the agent tools) --------------------

_MCP_ENABLED_KEY = "mcp_server_enabled"
_MCP_PORT_KEY = "mcp_server_port"
_MCP_TOKEN_KEY = "mcp_server_token"
#: Port the MCP server listens on (127.0.0.1 only) unless one is set.
DEFAULT_MCP_PORT = 47615
#: A stored token shorter than this is replaced (too easy to guess).
_MIN_MCP_TOKEN_CHARS = 32


def get_mcp_server_enabled(path: Optional[str] = None) -> bool:
    """Return True only when the person turned the MCP server on.

    Off by default: a missing, false or non-boolean value is off.
    """
    return _read(path).get(_MCP_ENABLED_KEY) is True


def set_mcp_server_enabled(enabled: bool, path: Optional[str] = None) -> None:
    """Store whether the MCP server starts with the window."""
    data = _read(path)
    data[_MCP_ENABLED_KEY] = bool(enabled)
    _write(data, path)


def get_mcp_server_port(path: Optional[str] = None) -> int:
    """Return the MCP server port (``mcp_server_port``, 1024-65535).

    Any other value is ignored with a warning and the default is used.
    """
    value = _read(path).get(_MCP_PORT_KEY)
    if value is None:
        return DEFAULT_MCP_PORT
    if isinstance(value, bool) or not isinstance(value, int) or not (
        1024 <= value <= 65535
    ):
        logger.warning(
            "Setting %s = %r must be a port number 1024-65535; using %d.",
            _MCP_PORT_KEY,
            value,
            DEFAULT_MCP_PORT,
        )
        return DEFAULT_MCP_PORT
    return value


def get_mcp_server_token(path: Optional[str] = None) -> str:
    """Return the MCP access token, creating and storing one if needed.

    The token is made once per install (``secrets.token_urlsafe``) and kept
    in the settings file beside the API key, so a client's configuration
    keeps working after a restart. :func:`new_mcp_server_token` replaces it.
    """
    value = _read(path).get(_MCP_TOKEN_KEY)
    if isinstance(value, str) and len(value) >= _MIN_MCP_TOKEN_CHARS:
        return value
    return new_mcp_server_token(path)


def new_mcp_server_token(path: Optional[str] = None) -> str:
    """Make, store and return a new MCP access token (the old one stops working)."""
    token = secrets.token_urlsafe(32)
    data = _read(path)
    data[_MCP_TOKEN_KEY] = token
    _write(data, path)
    return token

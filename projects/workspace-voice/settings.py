"""Local Workspace Voice settings, protected by Windows DPAPI."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from uuid import uuid4


LAB = bool(os.environ.get("WORKSPACE_VOICE_LAB"))  # A separate copy for experiments, with its own data
NAME = "Workspace Voice Lab" if LAB else "Workspace Voice"  # The window's title
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home()))
APP_DATA = LOCAL / ("WorkspaceVoice-Lab" if LAB else "WorkspaceVoice")
VENV = LOCAL / "WorkspaceVoice" / "venv"  # Both copies run on the same installed Python
SETTINGS = APP_DATA / "settings.dat"


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect(data, *, decrypt=False):
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    blob = ctypes.POINTER(DataBlob)
    operation.argtypes = [blob, ctypes.c_void_p, blob, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, blob]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.addressof(buffer))
    result = DataBlob()
    no_ui = 0x1
    if not operation(ctypes.byref(source), None, None, None, None, no_ui, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def load_settings(path=SETTINGS):
    try:
        encrypted = path.read_bytes()
    except FileNotFoundError:
        return {}
    settings = json.loads(protect(encrypted, decrypt=True))
    if not isinstance(settings, dict):
        raise ValueError("Invalid workspace voice settings.")
    for name in ("openai_key", "eleven_key", "voice"):
        if name in settings and not isinstance(settings[name], str):
            raise ValueError("Invalid workspace voice settings.")
    if "keys_confirmed" in settings and not isinstance(settings["keys_confirmed"], bool):
        raise ValueError("Invalid workspace voice settings.")
    for name in ("input", "output"):
        value = settings.get(name)
        if value is not None and (
            not isinstance(value, list) or len(value) != 2
            or not all(isinstance(part, str) for part in value)
        ):
            raise ValueError("Invalid workspace voice device.")
    return settings


def save_settings(settings, path=SETTINGS):
    encrypted = protect(json.dumps(settings).encode("utf-8"))
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f"{uuid4().hex}.tmp")
    try:
        pending.write_bytes(encrypted)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)

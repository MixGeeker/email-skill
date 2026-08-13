#!/usr/bin/env python3
"""Small, dependency-free wrapper around native OS credential stores."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
from pathlib import Path
from ctypes import wintypes


SERVICE = "codex.smtp-mailer"


class CredentialStoreError(RuntimeError):
    pass


def _target(profile: str) -> str:
    return f"{SERVICE}/{profile}"


def _state_root() -> Path:
    override = os.environ.get("SMTP_MAILER_HOME")
    return Path(override).expanduser() if override else Path.home() / ".codex" / "state" / "smtp-mailer"


def _dpapi_path(profile: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-." else "_" for ch in profile)
    return _state_root() / "credentials" / f"{safe}.dpapi"


def _env_name(profile: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in profile).upper()
    return f"SMTP_MAILER_PASSWORD_{safe}"


def environment_password(profile: str) -> str | None:
    return os.environ.get(_env_name(profile)) or os.environ.get("SMTP_MAILER_PASSWORD")


def set_password(profile: str, username: str, password: str) -> None:
    if not password:
        raise CredentialStoreError("Refusing to store an empty password")
    system = platform.system()
    if system == "Windows":
        try:
            _windows_set(profile, username, password)
        except CredentialStoreError:
            # Sandboxed Windows tokens can lack a persistent logon session
            # (ERROR_NO_SUCH_LOGON_SESSION). DPAPI still binds the encrypted
            # blob to the current Windows user without storing plaintext.
            _windows_dpapi_set(profile, password)
    elif system == "Darwin":
        _run(
            ["security", "add-generic-password", "-U", "-s", SERVICE, "-a", profile, "-w", password],
            secret_input=False,
        )
    elif shutil.which("secret-tool"):
        _run(
            ["secret-tool", "store", "--label", f"Codex SMTP profile {profile}", "service", SERVICE, "profile", profile],
            input_text=password,
        )
    else:
        raise CredentialStoreError(
            "No supported credential store found. Install secret-tool or use "
            f"{_env_name(profile)} for this process."
        )


def get_password(profile: str) -> str:
    env_value = environment_password(profile)
    if env_value:
        return env_value
    system = platform.system()
    if system == "Windows":
        try:
            value = _windows_get(profile)
        except CredentialStoreError:
            value = _windows_dpapi_get(profile)
    elif system == "Darwin":
        value = _run(["security", "find-generic-password", "-s", SERVICE, "-a", profile, "-w"])
    elif shutil.which("secret-tool"):
        value = _run(["secret-tool", "lookup", "service", SERVICE, "profile", profile])
    else:
        raise CredentialStoreError(
            "No supported credential store found. Set " + _env_name(profile) + " for this process."
        )
    if not value:
        raise CredentialStoreError(f"No password is stored for profile '{profile}'")
    return value.rstrip("\r\n")


def has_password(profile: str) -> bool:
    try:
        return bool(get_password(profile))
    except CredentialStoreError:
        return False


def delete_password(profile: str) -> bool:
    system = platform.system()
    if system == "Windows":
        try:
            deleted = _windows_delete(profile)
        except CredentialStoreError:
            deleted = False
        path = _dpapi_path(profile)
        if path.exists():
            path.unlink()
            deleted = True
        return deleted
    if system == "Darwin":
        result = subprocess.run(
            ["security", "delete-generic-password", "-s", SERVICE, "-a", profile],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0
    if shutil.which("secret-tool"):
        result = subprocess.run(
            ["secret-tool", "clear", "service", SERVICE, "profile", profile],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0
    raise CredentialStoreError("No supported credential store found")


def _run(args: list[str], input_text: str | None = None, secret_input: bool = True) -> str:
    try:
        result = subprocess.run(
            args,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CredentialStoreError(f"Credential helper not found: {args[0]}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        if secret_input and input_text:
            detail = detail.replace(input_text, "[REDACTED]")
        raise CredentialStoreError(f"Credential helper failed: {detail}")
    return result.stdout


if platform.system() == "Windows":
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
        _fields_ = [
            ("Keyword", wintypes.LPWSTR),
            ("Flags", wintypes.DWORD),
            ("ValueSize", wintypes.DWORD),
            ("Value", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    PCREDENTIAL_ATTRIBUTEW = ctypes.POINTER(CREDENTIAL_ATTRIBUTEW)

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", PCREDENTIAL_ATTRIBUTEW),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    PCREDENTIALW = ctypes.POINTER(CREDENTIALW)
    advapi32 = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(PCREDENTIALW)]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p


def _windows_set(profile: str, username: str, password: str) -> None:
    blob = password.encode("utf-16-le")
    blob_array = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    credential = CREDENTIALW()
    credential.Type = CRED_TYPE_GENERIC
    credential.TargetName = _target(profile)
    credential.CredentialBlobSize = len(blob)
    credential.CredentialBlob = ctypes.cast(blob_array, ctypes.POINTER(ctypes.c_ubyte))
    credential.Persist = CRED_PERSIST_LOCAL_MACHINE
    credential.UserName = username
    if not advapi32.CredWriteW(ctypes.byref(credential), 0):
        raise CredentialStoreError(f"CredWriteW failed with Windows error {ctypes.get_last_error()}")


def _windows_get(profile: str) -> str:
    pointer = PCREDENTIALW()
    if not advapi32.CredReadW(_target(profile), CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == ERROR_NOT_FOUND:
            raise CredentialStoreError(f"No password is stored for profile '{profile}'")
        raise CredentialStoreError(f"CredReadW failed with Windows error {error}")
    try:
        credential = pointer.contents
        raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        return raw.decode("utf-16-le")
    finally:
        advapi32.CredFree(pointer)


def _windows_delete(profile: str) -> bool:
    if advapi32.CredDeleteW(_target(profile), CRED_TYPE_GENERIC, 0):
        return True
    error = ctypes.get_last_error()
    if error == ERROR_NOT_FOUND:
        return False
    raise CredentialStoreError(f"CredDeleteW failed with Windows error {error}")


def _blob(data: bytes) -> tuple[DATA_BLOB, object]:
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _windows_dpapi_set(profile: str, password: str) -> None:
    source, keepalive = _blob(password.encode("utf-8"))
    protected = DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(source), SERVICE, None, None, None, 0, ctypes.byref(protected)
    ):
        raise CredentialStoreError(f"CryptProtectData failed with Windows error {ctypes.get_last_error()}")
    try:
        encrypted = ctypes.string_at(protected.pbData, protected.cbData)
    finally:
        kernel32.LocalFree(protected.pbData)
    path = _dpapi_path(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(b"SMTPMAILER-DPAPI\0" + encrypted)
    temp.replace(path)


def _windows_dpapi_get(profile: str) -> str:
    path = _dpapi_path(profile)
    if not path.exists():
        raise CredentialStoreError(f"No password is stored for profile '{profile}'")
    raw = path.read_bytes()
    magic = b"SMTPMAILER-DPAPI\0"
    if not raw.startswith(magic):
        raise CredentialStoreError(f"Invalid encrypted credential file for profile '{profile}'")
    source, keepalive = _blob(raw[len(magic):])
    clear = DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(clear)
    ):
        raise CredentialStoreError(f"CryptUnprotectData failed with Windows error {ctypes.get_last_error()}")
    try:
        value = ctypes.string_at(clear.pbData, clear.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(clear.pbData)
    return value

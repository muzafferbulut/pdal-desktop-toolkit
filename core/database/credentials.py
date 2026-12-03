"""OS-backed credential storage and safe PostgreSQL connection string builders."""

from __future__ import annotations

import ctypes
import sys
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from sqlalchemy.engine import URL

SERVICE_NAME = "PDALDesktopToolkit"


class ICredentialStore(ABC):
    """Abstraction for storing and retrieving database secrets securely."""

    @abstractmethod
    def set_password(self, account: str, password: str) -> None:
        pass

    @abstractmethod
    def get_password(self, account: str) -> Optional[str]:
        pass

    @abstractmethod
    def delete_password(self, account: str) -> None:
        pass


class InMemoryCredentialStore(ICredentialStore):
    """In-memory credential store for deterministic unit/integration tests."""

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}

    def set_password(self, account: str, password: str) -> None:
        self._store[account] = password

    def get_password(self, account: str) -> Optional[str]:
        return self._store.get(account)

    def delete_password(self, account: str) -> None:
        self._store.pop(account, None)


class _WindowsCredentialManager:
    """Direct ctypes binding to Windows Credential Manager (advapi32.dll)."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", ctypes.c_uint32),
            ("Type", ctypes.c_uint32),
            ("TargetName", ctypes.c_wchar_p),
            ("Comment", ctypes.c_wchar_p),
            ("LastWritten", ctypes.c_uint64),
            ("CredentialBlobSize", ctypes.c_uint32),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", ctypes.c_uint32),
            ("AttributeCount", ctypes.c_uint32),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", ctypes.c_wchar_p),
            ("UserName", ctypes.c_wchar_p),
        ]

    def __init__(self) -> None:
        self._advapi32 = ctypes.WinDLL("advapi32.dll", use_last_error=True)

        self._advapi32.CredWriteW.argtypes = [
            ctypes.POINTER(self._CREDENTIALW),
            ctypes.c_uint32,
        ]
        self._advapi32.CredWriteW.restype = ctypes.c_int

        self._advapi32.CredReadW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.POINTER(self._CREDENTIALW)),
        ]
        self._advapi32.CredReadW.restype = ctypes.c_int

        self._advapi32.CredDeleteW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        self._advapi32.CredDeleteW.restype = ctypes.c_int

        self._advapi32.CredFree.argtypes = [ctypes.c_void_p]
        self._advapi32.CredFree.restype = None

    @staticmethod
    def _target(service: str, account: str) -> str:
        return f"{service}:{account}"

    def set_password(self, service: str, account: str, password: str) -> None:
        blob_bytes = password.encode("utf-16-le")
        blob_buf = (ctypes.c_ubyte * len(blob_bytes))(*blob_bytes)
        cred = self._CREDENTIALW()
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = self._target(service, account)
        cred.UserName = account
        cred.CredentialBlobSize = len(blob_bytes)
        cred.CredentialBlob = blob_buf
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE

        if not self._advapi32.CredWriteW(ctypes.byref(cred), 0):
            err = ctypes.get_last_error()
            raise OSError(err, f"Windows Credential Manager write failed (error {err}).")

    def get_password(self, service: str, account: str) -> Optional[str]:
        pcred = ctypes.POINTER(self._CREDENTIALW)()
        ok = self._advapi32.CredReadW(
            self._target(service, account),
            self.CRED_TYPE_GENERIC,
            0,
            ctypes.byref(pcred),
        )
        if not ok:
            err = ctypes.get_last_error()
            if err == self.ERROR_NOT_FOUND:
                return None
            raise OSError(err, f"Windows Credential Manager read failed (error {err}).")
        try:
            cred = pcred.contents
            if cred.CredentialBlobSize == 0 or not cred.CredentialBlob:
                return ""
            raw = bytes(cred.CredentialBlob[: cred.CredentialBlobSize])
            return raw.decode("utf-16-le")
        finally:
            self._advapi32.CredFree(pcred)

    def delete_password(self, service: str, account: str) -> None:
        ok = self._advapi32.CredDeleteW(
            self._target(service, account),
            self.CRED_TYPE_GENERIC,
            0,
        )
        if not ok:
            err = ctypes.get_last_error()
            if err != self.ERROR_NOT_FOUND:
                raise OSError(err, f"Windows Credential Manager delete failed (error {err}).")


class OSCredentialStore(ICredentialStore):
    """Cross-platform OS credential store using `keyring` or native Windows Credential Manager."""

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self.service_name = service_name
        self._keyring = None
        self._win_cred: Optional[_WindowsCredentialManager] = None

        try:
            import keyring  # type: ignore

            self._keyring = keyring
        except ImportError:
            if sys.platform == "win32":
                self._win_cred = _WindowsCredentialManager()
            else:
                raise RuntimeError(
                    "Secure credential storage requires the 'keyring' package on this platform."
                ) from None

    def set_password(self, account: str, password: str) -> None:
        if self._keyring is not None:
            self._keyring.set_password(self.service_name, account, password)
            return
        assert self._win_cred is not None
        self._win_cred.set_password(self.service_name, account, password)

    def get_password(self, account: str) -> Optional[str]:
        if self._keyring is not None:
            return self._keyring.get_password(self.service_name, account)
        assert self._win_cred is not None
        return self._win_cred.get_password(self.service_name, account)

    def delete_password(self, account: str) -> None:
        if self._keyring is not None:
            try:
                self._keyring.delete_password(self.service_name, account)
            except Exception:
                return
            return
        assert self._win_cred is not None
        self._win_cred.delete_password(self.service_name, account)


def make_credential_account(conn_name: str) -> str:
    return f"db_connection:{conn_name.strip()}"


def build_sqlalchemy_pg_url(conn_info: Dict[str, Any]) -> URL:
    """Build a properly escaped SQLAlchemy PostgreSQL URL."""
    host = str(conn_info.get("host", "localhost")).strip()
    dbname = str(conn_info.get("dbname") or conn_info.get("database_name") or "").strip()
    if not host or not dbname:
        raise ValueError("Database host and database name are required.")

    port = int(conn_info.get("port", 5432))
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid database port: {port}")

    user = conn_info.get("user") or conn_info.get("username") or None
    password = conn_info.get("password")
    if password == "":
        password = None

    return URL.create(
        drivername="postgresql+psycopg2",
        username=str(user) if user is not None else None,
        password=str(password) if password is not None else None,
        host=host,
        port=port,
        database=dbname,
    )


def _escape_libpq_value(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def build_libpq_conninfo(conn_info: Dict[str, Any]) -> str:
    """Build a properly escaped libpq keyword-value connection string for PDAL pgpointcloud."""
    host = str(conn_info.get("host", "localhost")).strip()
    dbname = str(conn_info.get("dbname") or conn_info.get("database_name") or "").strip()
    if not host or not dbname:
        raise ValueError("Database host and database name are required.")

    port = int(conn_info.get("port", 5432))
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid database port: {port}")

    parts = [
        f"host={_escape_libpq_value(host)}",
        f"port={port}",
        f"dbname={_escape_libpq_value(dbname)}",
    ]
    user = conn_info.get("user") or conn_info.get("username")
    if user:
        parts.append(f"user={_escape_libpq_value(str(user))}")
    password = conn_info.get("password")
    if password:
        parts.append(f"password={_escape_libpq_value(str(password))}")
    return " ".join(parts)


def strip_secrets_from_pipeline(stages: Any) -> Any:
    """Return a deep copy of PDAL pipeline stages with embedded connection credentials redacted."""
    import copy

    cleaned = copy.deepcopy(stages)
    if isinstance(cleaned, list):
        for stage in cleaned:
            if isinstance(stage, dict) and "connection" in stage:
                conn_val = str(stage["connection"])
                # Remove password=... key/value pairs from exported pipeline JSON.
                import re

                conn_val = re.sub(
                    r"(?i)\bpassword\s*=\s*('([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\"|\S+)",
                    "password='***'",
                    conn_val,
                )
                stage["connection"] = conn_val
    return cleaned

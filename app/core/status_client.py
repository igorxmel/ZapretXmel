"""Читает статус ядра через локальную фоновую службу, если она доступна."""

from __future__ import annotations

import _winapi
import ctypes
import tempfile
from contextlib import suppress
from ctypes import wintypes
from functools import cache

from app.core import paths, service

_SERVICE_NAME = "ZapretXmelStatusPrototype"
_PIPE = r"\\.\pipe\ZapretXmel.Status.v1"
_QUERY = b"\x01"
_START = b"\x02"
_STOP = b"\x03"
_QUERY_CONTROL = b"\x04"
_ACCEPTED = b"\x06"
_REPLIES: dict[bytes, service.State] = {
    b"\x01": "not_installed",
    b"\x02": "running",
    b"\x03": "stopped",
}
# FILE_READ_DATA | FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE.
_PIPE_ACCESS = 0x0001 | 0x0002 | 0x0080 | _winapi.SYNCHRONIZE
# SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: сервер может лишь узнать клиента.
_IDENTIFICATION = 0x00110000
_IO_TIMEOUT_MS = 500


@cache
def _get_server_pid():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetNamedPipeServerProcessId
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    query.restype = wintypes.BOOL
    return query


def _transferred(operation: _winapi.Overlapped, error: int) -> bool:
    if error == _winapi.ERROR_IO_PENDING:
        try:
            result = _winapi.WaitForSingleObject(operation.event, _IO_TIMEOUT_MS)
            if result != _winapi.WAIT_OBJECT_0:
                raise TimeoutError("Истекло время ожидания фоновой службы")
        except BaseException:
            with suppress(OSError):
                operation.cancel()
            with suppress(OSError):
                operation.GetOverlappedResult(True)
            raise
    count, error = operation.GetOverlappedResult(True)
    return error == 0 and count == 1


def _exchange(expected_pid: int, request: bytes = _QUERY) -> bytes | None:
    handle = _winapi.CreateFile(
        _PIPE, _PIPE_ACCESS, 0, 0, _winapi.OPEN_EXISTING,
        _winapi.FILE_FLAG_OVERLAPPED | _IDENTIFICATION, 0,
    )
    try:
        pid = wintypes.ULONG()
        if not _get_server_pid()(handle, ctypes.byref(pid)) or pid.value != expected_pid:
            return None
        if not _transferred(*_winapi.WriteFile(handle, request, overlapped=True)):
            return None
        operation, error = _winapi.ReadFile(handle, 1, overlapped=True)
        return operation.getbuffer() if _transferred(operation, error) else None
    finally:
        _winapi.CloseHandle(handle)


def _request(command: bytes) -> bytes | None:
    try:
        if (pid := service.running_pid(_SERVICE_NAME)) is not None:
            return _exchange(pid, command)
    except OSError:
        # Потеря службы, отказ в доступе и тайм-аут не мешают обычному опросу.
        pass
    return None


def can_control_core() -> bool:
    return _request(_QUERY_CONTROL) == _ACCEPTED


def ready_for_user_interface() -> bool:
    if not paths.is_installed():
        return False
    if paths.uses_protected_core():
        return _request(_QUERY) is not None
    if not can_control_core():
        return False
    try:
        # Не просим GUI менять ACL системных каталогов и не переносим данные при запуске.
        with tempfile.TemporaryFile(dir=paths.data_dir()):
            pass
        if paths.config_file().is_file():
            with paths.config_file().open("r+b"):
                pass
    except OSError:
        return False
    return True


def control_core(*, enable: bool) -> None:
    if _request(_START if enable else _STOP) != _ACCEPTED:
        raise service.ServiceError("Помощнику не удалось переключить установленную службу ядра.")


def core_status() -> tuple[service.State, bool]:
    """Статус ядра и признак, что ответила фоновая служба."""
    reply = _request(_QUERY)
    # У v1 нет отдельных ответов «запускается» и «останавливается».
    return (_REPLIES[reply], True) if reply in _REPLIES else (service.query_state(), False)

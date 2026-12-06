"""Управление службой Windows «zapret».

Повторяет то, что делает `service.bat`: создаёт службу с разобранной командной
строкой winws и запоминает имя стратегии в реестре. Эта запись в реестре —
единственный способ узнать, какая именно стратегия сейчас установлена, им же
пользуется и консольное меню апстрима.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import winreg
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.core import lists, paths
from app.core.batfile import StrategySpec, to_service_binpath

log = logging.getLogger(__name__)

SERVICE_NAME = "zapret"
WINDIVERT_SERVICE = "WinDivert"
DISPLAY_NAME = "zapret"
DESCRIPTION = "Zapret DPI bypass software"

# Имя значения в реестре, куда service.bat пишет имя выбранной стратегии.
STRATEGY_VALUE = "zapret-discord-youtube"
SERVICE_KEY = rf"System\CurrentControlSet\Services\{SERVICE_NAME}"

State = Literal["running", "stopped", "start_pending", "stop_pending", "not_installed", "unknown"]

LABELS: dict[State, str] = {
    "running": "работает",
    "stopped": "остановлена",
    "start_pending": "запускается",
    "stop_pending": "останавливается",
    "not_installed": "не установлена",
    "unknown": "состояние неизвестно",
}

_STATE_KEYWORDS: dict[str, State] = {
    "RUNNING": "running",
    "STOPPED": "stopped",
    "START_PENDING": "start_pending",
    "STOP_PENDING": "stop_pending",
}

_ENCODINGS = ("utf-8", "cp866", "cp1251")
CREATE_NO_WINDOW = 0x08000000

# Командная строка Windows ограничена 8191 символом, а стратегии разворачиваются
# в полсотни абсолютных путей и легко занимают пять тысяч. Если приложение лежит
# глубоко, запас кончится — лучше сказать об этом прямо, чем ловить обрезанную
# команду и необъяснимо неработающий обход.
MAX_COMMAND_LINE = 8000


class ServiceError(Exception):
    """Команда управления службой завершилась ошибкой."""


@dataclass(frozen=True)
class CommandResult:
    code: int
    output: str

    @property
    def ok(self) -> bool:
        return self.code == 0


def _decode(raw: bytes) -> str:
    for encoding in _ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _run(args: list[str], timeout: int = 30) -> CommandResult:
    """Выполняет системную утилиту без всплывающего консольного окна."""
    try:
        completed = subprocess.run(  # noqa: S603 — фиксированный набор системных утилит
            args,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(f"не удалось выполнить {args[0]}: {error}") from error

    return CommandResult(completed.returncode, _decode(completed.stdout + completed.stderr))


class _ServiceStatus(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (  # noqa: RUF012
        "service_type", "state", "controls", "win32_exit", "service_exit",
        "checkpoint", "wait_hint",
    )]


class _ServiceStatusProcess(_ServiceStatus):
    _fields_ = [("pid", wintypes.DWORD), ("flags", wintypes.DWORD)]  # noqa: RUF012


_NATIVE_STATES: dict[int, State] = {
    1: "stopped",
    2: "start_pending",
    3: "stop_pending",
    4: "running",
}
_SC_MANAGER_CONNECT = 0x0001
_SERVICE_QUERY_STATUS = 0x0004
_ERROR_SERVICE_DOES_NOT_EXIST = 1060


@lru_cache(maxsize=1)
def _scm_api():
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenSCManagerW.restype = wintypes.HANDLE
    api.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenServiceW.restype = wintypes.HANDLE
    api.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ServiceStatus)]
    api.QueryServiceStatus.restype = wintypes.BOOL
    api.QueryServiceStatusEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_ServiceStatusProcess),
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    api.QueryServiceStatusEx.restype = wintypes.BOOL
    api.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    api.CloseServiceHandle.restype = wintypes.BOOL
    return api


@contextmanager
def _status_handle(name: str):
    try:
        api = _scm_api()
    except (OSError, AttributeError):
        yield None, None, None
        return
    manager = api.OpenSCManagerW(None, None, _SC_MANAGER_CONNECT)
    if not manager:
        yield None, None, None
        return
    try:
        handle = api.OpenServiceW(manager, name, _SERVICE_QUERY_STATUS)
        error = None if handle else ctypes.get_last_error()
        try:
            yield api, handle, error
        finally:
            if handle:
                api.CloseServiceHandle(handle)
    finally:
        api.CloseServiceHandle(manager)


def _query_native(name: str) -> State | None:
    with _status_handle(name) as (api, handle, error):
        if not handle:
            return "not_installed" if error == _ERROR_SERVICE_DOES_NOT_EXIST else None
        status = _ServiceStatus()
        if api.QueryServiceStatus(handle, ctypes.byref(status)):
            return _NATIVE_STATES.get(status.state, "unknown")
    return None


def running_pid(name: str) -> int | None:
    """PID службы, которую SCM сейчас считает работающей."""
    with _status_handle(name) as (api, handle, _):
        if not handle:
            return None
        status = _ServiceStatusProcess()
        needed = wintypes.DWORD()
        if api.QueryServiceStatusEx(
            handle, 0, ctypes.byref(status), ctypes.sizeof(status), ctypes.byref(needed)
        ) and _NATIVE_STATES.get(status.state) == "running":
            return status.pid or None
    return None


def query_state(name: str = SERVICE_NAME) -> State:
    """Читает состояние службы без запуска sc.exe на каждом опросе."""
    state = _query_native(name)
    if state is not None:
        return state
    result = _run(["sc", "query", name])
    if not result.ok:
        return "not_installed"

    text = result.output.upper()
    for keyword, state in _STATE_KEYWORDS.items():
        if keyword in text:
            return state
    return "unknown"


def is_installed(name: str = SERVICE_NAME) -> bool:
    return query_state(name) != "not_installed"


def installed_strategy() -> str:
    """Имя стратегии, записанное в реестре при установке службы."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERVICE_KEY) as key:
            value, _ = winreg.QueryValueEx(key, STRATEGY_VALUE)
            return str(value)
    except (FileNotFoundError, OSError):
        return ""


def _write_strategy_marker(name: str) -> None:
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE, SERVICE_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, STRATEGY_VALUE, 0, winreg.REG_SZ, name)
    except OSError:
        log.warning("Не удалось записать имя стратегии в реестр")


def installed_binpath() -> str:
    """Командная строка зарегистрированной службы."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERVICE_KEY) as key:
            value, kind = winreg.QueryValueEx(key, "ImagePath")
        if isinstance(value, str) and value.strip():
            if kind == winreg.REG_EXPAND_SZ:
                value = winreg.ExpandEnvironmentStrings(value)
            return value.strip()
    except OSError:
        pass
    result = _run(["sc", "qc", SERVICE_NAME, "8192"])
    if not result.ok:
        return ""
    for line in result.output.splitlines():
        if "BINARY_PATH_NAME" in line.upper():
            return line.split(":", 1)[1].strip() if ":" in line else ""
    return ""


def enable_tcp_timestamps() -> bool:
    """Включает TCP timestamps — без них не работает обход с `--dpi-desync-fooling=ts`."""
    result = _run(["netsh", "interface", "tcp", "set", "global", "timestamps=enabled"])
    return result.ok


def tcp_timestamps_enabled() -> bool:
    """Проверяет TCP timestamps, не завися от языка системы.

    Искать слово «timestamps» в выводе netsh нельзя: на русской Windows строка
    называется «Отметки времени RFC 1323», и поиск промахивается — параметр
    всегда выглядит выключенным, а кнопка починки кажется сломанной. Зато
    обозначение «RFC 1323» не переводится нигде, по нему и опознаём строку.
    """
    result = _run(["netsh", "interface", "tcp", "show", "global"])
    for line in result.output.splitlines():
        if "1323" not in line and "timestamp" not in line.lower():
            continue
        value = line.rpartition(":")[2].strip().lower()
        return value.startswith(("enabled", "включ"))

    # Запасной путь: имена свойств PowerShell не локализуются.
    fallback = _run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "(Get-NetTCPSetting -SettingName Internet).Timestamps",
        ]
    )
    return fallback.output.strip().lower().startswith("enabled")


def stop(name: str = SERVICE_NAME) -> None:
    state = query_state(name)
    if state in ("not_installed", "stopped"):
        return
    result = _run(["sc", "stop", name])
    if not result.ok and "1062" not in result.output:
        raise ServiceError(f"не удалось остановить службу: {result.output.strip()}")


def start(name: str = SERVICE_NAME) -> None:
    result = _run(["sc", "start", name])
    if result.ok:
        return

    # 1053 звучит как «служба не ответила своевременно», и человек ищет
    # причину в медленном компьютере. На деле winws запустился и тут же
    # умер: не хватает файла в core/bin или драйвер WinDivert занят чужим
    # процессом. Говорим это прямо, иначе совет искать нечего.
    if "1053" in result.output:
        raise ServiceError(
            "winws запустился и сразу завершился. Чаще всего в папке ядра "
            "не хватает файлов — переустановите ядро в разделе «Обновления». "
            "Подробности в разделе «Логи»."
        )

    raise ServiceError(f"не удалось запустить службу: {result.output.strip()}")


def remove(name: str = SERVICE_NAME) -> None:
    """Останавливает и удаляет службу. Отсутствие службы ошибкой не считается."""
    if query_state(name) == "not_installed":
        return
    stop(name)
    result = _run(["sc", "delete", name])
    if not result.ok and "1060" not in result.output:
        raise ServiceError(f"не удалось удалить службу: {result.output.strip()}")


def _status_helper() -> Path | None:
    try:
        system = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW
        system.argtypes = [wintypes.LPWSTR, wintypes.UINT]
        system.restype = wintypes.UINT
        folder = ctypes.create_unicode_buffer(32768)
        size = system(folder, len(folder))
    except (OSError, AttributeError):
        return None
    if 0 < size < len(folder):
        return Path(folder.value) / "ZapretXmelStatusService.exe"
    return None


def install(spec: StrategySpec, exe: Path | None = None, autostart: bool = True) -> None:
    """Пересоздаёт службу с командной строкой выбранной стратегии.

    Старая служба снимается: `sc create` не умеет менять уже существующую.
    """
    exe = exe or paths.winws_exe()
    if not exe.exists():
        raise ServiceError(f"не найден {exe}")
    if spec.is_empty:
        raise ServiceError(f"стратегия {spec.name} не содержит аргументов")

    # Та же причина, что и у обычного запуска: без пользовательских списков
    # winws не стартует, а служба падает молча — в окне видно только, что
    # она «запускается» и тут же останавливается.
    lists.ensure_user_lists()

    binpath = to_service_binpath(exe, spec.argv)
    if len(binpath) > MAX_COMMAND_LINE:
        raise ServiceError(
            f"командная строка стратегии «{spec.name}» заняла {len(binpath)} символов "
            f"при пределе {MAX_COMMAND_LINE}. Перенесите приложение в папку с более "
            "коротким путём, например в C:\\ZapretXmel."
        )

    remove()
    enable_tcp_timestamps()
    # sc.exe ждёт имя параметра и значение отдельными аргументами: "binPath=" "<...>".
    result = _run(
        [
            "sc",
            "create",
            SERVICE_NAME,
            "binPath=",
            binpath,
            "DisplayName=",
            DISPLAY_NAME,
            "start=",
            "auto" if autostart else "demand",
        ]
    )
    if not result.ok:
        raise ServiceError(f"не удалось создать службу: {result.output.strip()}")

    _run(["sc", "description", SERVICE_NAME, DESCRIPTION])
    _write_strategy_marker(spec.name)
    if paths.uses_protected_core():
        helper = _status_helper()
        if helper is not None and helper.is_file():
            try:
                approval = _run([str(helper), "--approve-core"], timeout=10)
                if not approval.ok:
                    log.info("Стратегия обслуживается из административного режима: %s",
                             approval.output.strip())
            except ServiceError:
                log.warning("Не удалось проверить защищённую конфигурацию ядра", exc_info=True)
    start()
    log.info("Служба установлена со стратегией %s", spec.name)


def windivert_state() -> State:
    """Состояние драйвера WinDivert — он поднимается вместе с winws."""
    return query_state(WINDIVERT_SERVICE)


def unload_windivert() -> bool:
    """Выгружает драйвер WinDivert из ядра Windows.

    Пока драйвер загружен, система держит открытым сам файл
    `core/bin/WinDivert64.sys`, и папка ядра не удаляется: `WinError 5`,
    отказано в доступе. Снятия winws для этого мало — службу драйвера он
    за собой не убирает, и после `kill_all` она остаётся загруженной.

    Ошибки проглатываются: драйвер мог быть загружен не нами (чужая
    установка zapret, другая программа на WinDivert), и тогда выгружать
    его нам нечем — об этом скажет возвращённое `False`.
    """
    if query_state(WINDIVERT_SERVICE) == "not_installed":
        return True

    _run(["sc", "stop", WINDIVERT_SERVICE])
    _run(["sc", "delete", WINDIVERT_SERVICE])

    gone = query_state(WINDIVERT_SERVICE) == "not_installed"
    if not gone:
        log.warning("Драйвер WinDivert остался загруженным")
    return gone

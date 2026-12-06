"""Управляемая секция системного файла hosts.

Апстрим скачивает свой hosts и просит перенести содержимое руками. Здесь это
делается за пользователя, но аккуратно: наши строки живут между маркерами,
всё остальное содержимое файла не трогается, а перед каждой записью
сохраняется резервная копия.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import RLock

import requests

from app.core import paths

log = logging.getLogger(__name__)

BEGIN_MARKER = "# >>> ZapretXmel: начало управляемой секции"
END_MARKER = "# <<< ZapretXmel: конец управляемой секции"
AI_MARKERS = ("# >>> ZapretXmel: AI DNS", "# <<< ZapretXmel: AI DNS")
_FLOWSEAL_MARKERS = (BEGIN_MARKER, END_MARKER)
_EDIT_LOCK = RLock()

HOSTS_URL = (
    "https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube"
    "/refs/heads/main/.service/hosts"
)

CREATE_NO_WINDOW = 0x08000000

# Права администратора есть, а файл всё равно не открывается: его закрывает
# антивирус (у Касперского и Dr.Web это защита hosts по умолчанию) или с файла
# сняты права. Раньше раздел «Обновления» от этого падал при каждом открытии.
LOCKED = (
    "Windows не даёт открыть файл hosts. Обычно его защищает антивирус: "
    "разрешите ZapretXmel менять hosts в его настройках или поправьте файл вручную"
)


class HostsLocked(RuntimeError):
    """Файл hosts закрыт для программы — текст ошибки можно показывать человеку."""

    def __init__(self) -> None:
        super().__init__(LOCKED)


def hosts_path() -> Path:
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return Path(root) / "System32" / "drivers" / "etc" / "hosts"


@dataclass(frozen=True)
class HostsStatus:
    exists: bool
    managed: bool
    managed_lines: int
    total_lines: int
    readable: bool = True


def _read() -> str:
    path = hosts_path()
    try:
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        log.warning("Файл hosts не читается: %s", error)
        raise HostsLocked() from error


def _write(content: str) -> None:
    try:
        path = hosts_path()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            pending = Path(handle.name)
        try:
            pending.write_text(content, encoding="utf-8")
            if path.exists():
                replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
                replace.argtypes = [ctypes.c_wchar_p] * 3 + [
                    ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
                ]
                replace.restype = ctypes.c_int
                if not replace(str(path), str(pending), None, 0, None, None):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                pending.rename(path)
        finally:
            pending.unlink(missing_ok=True)
    except OSError as error:
        log.warning("Файл hosts не записывается: %s", error)
        raise HostsLocked() from error


def status() -> HostsStatus:
    try:
        content = _read()
    except HostsLocked:
        return HostsStatus(
            exists=True, managed=False, managed_lines=0, total_lines=0, readable=False
        )
    if not content:
        return HostsStatus(exists=False, managed=False, managed_lines=0, total_lines=0)

    managed = _extract_section(content)
    return HostsStatus(
        exists=True,
        managed=managed is not None,
        managed_lines=len([line for line in (managed or "").splitlines() if line.strip()]),
        total_lines=len(content.splitlines()),
    )


def _extract_section(content: str, markers: tuple[str, str] = _FLOWSEAL_MARKERS) -> str | None:
    begin, end = markers
    _, found, rest = content.partition(begin)
    section, closed, _ = rest.partition(end)
    return section.strip("\n") if found and closed else None


def _strip_section(content: str, markers: tuple[str, str] = _FLOWSEAL_MARKERS) -> str:
    begin, end = markers
    head, found, rest = content.partition(begin)
    if not found and end not in content:
        return content
    _, closed, tail = rest.partition(end)
    if not found or not closed or head.count(end) or rest.count(begin) or end in tail:
        raise ValueError("Повреждены маркеры секции ZapretXmel в hosts.")
    return head.rstrip("\n") + "\n" + tail.lstrip("\n")


def _mapped_hosts(content: str) -> set[str]:
    return {
        alias.lower().rstrip(".") for line in content.splitlines()
        for alias in line.partition("#")[0].split()[1:]
    }


def ai_unmanaged_hosts() -> set[str]:
    return _mapped_hosts(_strip_section(_read(), AI_MARKERS))


def ai_enabled() -> bool:
    try:
        return _extract_section(_read(), AI_MARKERS) is not None
    except HostsLocked:
        return False


def fetch_upstream(timeout: int = 20) -> str:
    """Скачивает hosts из репозитория Flowseal."""
    response = requests.get(
        HOSTS_URL, timeout=timeout, headers={"Cache-Control": "no-cache"}
    )
    response.raise_for_status()
    return response.text


def backup() -> Path:
    """Сохраняет текущий hosts перед изменением."""
    paths.backups_dir().mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = paths.backups_dir() / f"hosts-{stamp}.txt"
    target.write_text(_read(), encoding="utf-8")
    return target


def apply(
    section: str, markers: tuple[str, str] = _FLOWSEAL_MARKERS, *, skip_existing: bool = False,
) -> int:
    """Записывает управляемую секцию, оставляя остальной файл нетронутым.

    Возвращает число добавленных строк.
    """
    with _EDIT_LOCK:
        current = _strip_section(_read(), markers).rstrip("\n")
        lines = [line for line in section.splitlines() if line.strip()]
        if skip_existing:
            existing = _mapped_hosts(current)
            lines = [line for line in lines if line.split()[1] not in existing]
            if not lines:
                raise ValueError("Проверенные домены уже записаны в hosts в других секциях.")
        block = "\n".join([markers[0], *lines, markers[1]])
        updated = f"{current}\n\n{block}\n" if current else f"{block}\n"
        backup()
        _write(updated)
        flush_dns()
    log.info("В hosts записано строк: %d", len(lines))
    return len(lines)


def remove(markers: tuple[str, str] = _FLOWSEAL_MARKERS) -> bool:
    """Убирает управляемую секцию, не трогая чужие записи."""
    with _EDIT_LOCK:
        content = _read()
        updated = _strip_section(content, markers)
        if updated == content:
            return False
        backup()
        _write(updated)
        flush_dns()
    return True


def flush_dns() -> None:
    """Сбрасывает кэш DNS — без этого правки в hosts применятся не сразу."""
    try:
        subprocess.run(  # noqa: S603 — системная утилита с фиксированными аргументами
            ["ipconfig", "/flushdns"],
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        log.warning("Не удалось сбросить кэш DNS")

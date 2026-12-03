"""Чужая установка zapret на той же машине.

Имя службы у сборки Flowseal и у нас одно и то же — `zapret`, потому что это
её служба и есть. Поэтому у человека, который уже пользовался zapret вручную,
интерфейс при первом запуске показывает чужую установку как свою: «обход
работает, стратегия general (ALT)», хотя наша папка пуста, а стратегию с таким
именем негде взять.

Молча исправить это нельзя. Включение обхода пересоздаёт службу на наш путь, а
запуск в режиме процесса снимает все winws, включая чужие, — и прежняя
установка перестаёт работать, не спросив. Поэтому находим её и говорим прямо, а
решение оставляем человеку.

Опознаём по двум следам: путь к winws.exe в описании службы и пути запущенных
процессов. Всё, что лежит не в нашей папке ядра, принадлежит кому-то другому.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from app.core import paths, processes, service

log = logging.getLogger(__name__)

# Путь к исполняемому файлу в описании службы: он может быть в кавычках, а
# дальше идут аргументы, среди которых встречаются и свои пробелы.
_EXE_RE = re.compile(r'^"?(.+?\.exe)"?(?:\s|$)', re.IGNORECASE)

# Какую установку уже написали в журнал. Опрос состояния идёт каждые несколько
# секунд, и без этой отметки одна и та же строка повторялась тысячами: журнал
# рос на сотни килобайт, а найти в нём что-то другое становилось нельзя.
_reported: tuple[str, bool, bool] | None = None


def _report(found: ForeignInstall) -> None:
    """Пишет о чужой установке один раз, а не на каждом опросе."""
    global _reported

    signature = (str(found.root), found.by_service, found.by_process)
    if signature == _reported:
        return

    _reported = signature
    log.info("Найдена чужая установка zapret: %s (%s)", found.root, found.source)


def _forget_report() -> None:
    """Забывает прошлую запись: установка пропала и может вернуться."""
    global _reported

    _reported = None


@dataclass(frozen=True)
class ForeignInstall:
    """Найденная чужая сборка zapret."""

    root: Path
    winws: Path
    by_service: bool = False
    by_process: bool = False

    @property
    def label(self) -> str:
        return str(self.root)

    @property
    def source(self) -> str:
        if self.by_service and self.by_process:
            return "её служба управляет обходом, процесс запущен"
        if self.by_service:
            return "на неё настроена служба zapret"
        return "её winws сейчас запущен"


def executable_from_binpath(binpath: str) -> Path | None:
    """Выделяет путь к winws.exe из командной строки службы."""
    match = _EXE_RE.match(binpath.strip())
    if not match:
        return None
    try:
        return Path(match.group(1))
    except (OSError, ValueError):
        return None


def bundle_root(executable: Path) -> Path:
    """Корень сборки по пути к winws.exe.

    В сборке Flowseal файл лежит в `bin/`, поэтому корень — на уровень выше.
    Если раскладка другая, возвращаем папку самого файла: пусть путь будет
    приблизительным, но показать его человеку всё равно полезнее, чем ничего.
    """
    if executable.parent.name.lower() == "bin":
        return executable.parent.parent
    return executable.parent


def _is_ours(executable: Path) -> bool:
    if executable.name.lower() not in paths.WINWS_NAMES:
        return False
    try:
        return executable.parent.resolve() == paths.core_bin().resolve()
    except OSError:
        return str(executable.parent).lower() == str(paths.core_bin()).lower()


def detect(
    *, service_present: bool | None = None, winws_pids: list[int] | None = None,
) -> ForeignInstall | None:
    """Ищет чужую установку, переиспользуя результаты текущего опроса."""
    foreign: dict[Path, dict[str, bool]] = {}

    if service_present is None:
        service_present = service.is_installed()
    if service_present:
        executable = executable_from_binpath(service.installed_binpath())
        if executable is not None and not _is_ours(executable):
            foreign.setdefault(executable, {})["by_service"] = True

    # Не через `winws.find_instances`: там запрашиваются ещё и командные
    # строки, а их psutil добывает чтением чужой памяти. Для опроса раз в
    # несколько секунд это дорого, и нам здесь достаточно пути к файлу —
    # причём только у процессов с нужным именем.
    if winws_pids is None:
        winws_pids = processes.pids_named(*paths.WINWS_NAMES)
    for pid in winws_pids:
        path = processes.executable(pid)
        if not path:
            continue
        executable = Path(path)
        if _is_ours(executable):
            continue
        foreign.setdefault(executable, {})["by_process"] = True

    if not foreign:
        _forget_report()
        return None

    # Если следов несколько, служба важнее: именно она переживает перезагрузку
    # и именно её перезапишет включение обхода.
    executable, marks = next(
        iter(sorted(foreign.items(), key=lambda item: not item[1].get("by_service", False)))
    )
    found = ForeignInstall(
        root=bundle_root(executable),
        winws=executable,
        by_service=marks.get("by_service", False),
        by_process=marks.get("by_process", False),
    )
    _report(found)
    return found

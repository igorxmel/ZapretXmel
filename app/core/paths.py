"""Пути приложения.

По умолчанию всё хранится рядом с исполняемым файлом (портативный режим):
управляемая копия ядра zapret, настройки, логи, бэкапы и история прогонов.
Так папку можно перенести на другую машину целиком.

Место установки разрешено сменить — ядро весит под сотню мегабайт, и держать
его на системном диске или в «Загрузках» хочется далеко не всем. Выбранный
путь лежит в `location.txt` рядом с исполняемым файлом, а не в настройках:
сами настройки живут внутри выбранной папки, и указатель на неё не может
храниться там же. Нет файла — портативный режим, как и раньше.
"""

from __future__ import annotations

import filecmp
import logging
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from functools import cache
from pathlib import Path


@cache
def app_root() -> Path:
    """Корень приложения.

    В сборке PyInstaller это папка с .exe, в исходниках — корень репозитория.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def executable() -> Path:
    """Файл, которым запущена программа.

    В сборке это сам ZapretXmel.exe, в исходниках — интерпретатор. На него
    ссылается ярлык и его же переносит смена папки.
    """
    return Path(sys.executable).resolve()


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_installed() -> bool:
    """Поставлена ли программа установщиком, а не лежит одним файлом.

    Установщик ставит сборку папкой: библиотеки лежат рядом с exe, в `_internal`.
    Переносная версия — один exe, который при каждом запуске распаковывает их во
    временную папку. От этого зависит, как программа обновляется и удаляется.
    """
    if not is_frozen():
        return False
    bundle = getattr(sys, "_MEIPASS", "")
    return bool(bundle) and Path(bundle).resolve().parent == app_root()


@cache
def assets_dir() -> Path:
    """Картинки приложения.

    В сборке PyInstaller ресурсы распаковываются во временную папку `_MEIPASS`. Брать их оттуда
    нельзя: программа работает сутками, а чистильщики временных файлов стирают всё, что не
    занято. Библиотеки заняты и уцелели, а значки пропали, и окно падало на первой же отрисовке
    кнопки заголовка. Поэтому картинки копируются к данным программы и берутся оттуда.
    """
    if getattr(sys, "frozen", False):
        bundled = Path(getattr(sys, "_MEIPASS", "")) / "assets"
        if bundled.is_dir():
            return _stable_copy(bundled, data_dir() / "assets")
    return app_root() / "assets"


def _stable_copy(source: Path, target: Path) -> Path:
    """Дописывает в `target` недостающее и изменившееся. Не вышло — остаёмся на `source`.

    Сверяем содержимое, а не дату: распакованные файлы каждый раз новее, а значок мог
    поменяться с версией при том же размере.
    """
    try:
        for file in source.rglob("*"):
            if not file.is_file():
                continue
            copy = target / file.relative_to(source)
            if copy.is_file() and filecmp.cmp(file, copy, shallow=False):
                continue
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, copy)
    except OSError:
        return source
    return target


def logo_file() -> Path:
    return assets_dir() / "logo.png"


def banner_file() -> Path:
    """Логотип с надписью — для шапки и приветствия."""
    return assets_dir() / "banner.png"


def icon_file() -> Path:
    return assets_dir() / "logo.ico"


def tray_logo_file() -> Path:
    """Упрощённый логотип для значка в трее («современное» оформление).

    Готовится `tools/make_tray_icons.py` из исходника в `tools/`.
    """
    return assets_dir() / "tray-logo.png"


def location_file() -> Path:
    """Указатель на место установки. Лежит рядом с программой."""
    return app_root() / "location.txt"


@cache
def install_root() -> Path:
    """Папка, в которую ставится ядро и всё изменяемое состояние.

    Если указатель испорчен или ведёт на исчезнувший диск (путь был на
    флешке), возвращаемся к портативному режиму: лучше поставить ядро заново
    рядом с программой, чем падать при каждом обращении к файлам.
    """
    try:
        raw = location_file().read_text(encoding="utf-8").strip()
    except OSError:
        return app_root()

    if not raw:
        return app_root()

    try:
        chosen = Path(raw).expanduser()
        if not chosen.is_absolute() or not Path(chosen.anchor).exists():
            return app_root()
    except (OSError, ValueError):
        return app_root()

    return chosen


SCOOP_UPDATE = "scoop update zapretxmel"


def is_scoop() -> bool:
    """Программа поставлена через Scoop (бакет igorxmel/scoop-xmel).

    Тогда обновляет её Scoop: подмени она сама свой exe, Scoop продолжал бы считать,
    что стоит старая версия, и при следующем `scoop update` скачал бы ту же новую.
    Scoop кладёт программы в `<папка scoop>\\apps\\<имя>\\<версия или current>\\`.
    """
    parts = [part.lower() for part in executable().parts]
    return len(parts) >= 4 and parts[-4] == "apps" and parts[-3] == "zapretxmel"


def is_portable() -> bool:
    """Правда, если место установки не выбирали и всё лежит рядом с программой."""
    return install_root() == app_root()


def set_install_root(path: Path | None) -> None:
    """Запоминает место установки. `None` возвращает портативный режим.

    Файлы не переносит — этим занимается `app.core.install`.
    """
    pointer = location_file()
    if path is None:
        pointer.unlink(missing_ok=True)
    else:
        target = Path(path).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        pointer.write_text(str(target), encoding="utf-8")

    reset_cache()


def reset_cache() -> None:
    """Сбрасывает кэш путей после смены места установки."""
    install_root.cache_clear()
    core_dir.cache_clear()
    data_dir.cache_clear()
    assets_dir.cache_clear()


@cache
def core_dir() -> Path:
    """Управляемая копия сборки zapret (bin/, lists/, general*.bat, service.bat)."""
    return install_root() / "core"


def uses_protected_core() -> bool:
    return (
        is_installed()
        and (app_root() / "protected-core.ini").is_file()
        and not location_file().exists()
    )


_user_data: Path | None = None

log = logging.getLogger(__name__)
_LEGACY_USER_FILES = (
    "config.json",
    "ai-history.json",
    "secrets.json",
    "strategy-check.json",
    "stability.json",
    "stability-winws2.json",
    "autopick-unfinished.json",
    "autopick-progress-winws2.json",
)
_LEGACY_USER_FOLDERS = {
    "profiles": "*.json",
    "history": "*.json",
    "logs": "app.log*",
    "bundles": "*.zip",
}
_USER_DATA_MIGRATED = ".legacy-user-data-v1"


def _legacy_entry(path: Path, check: Callable[[int], bool]) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return check(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _copy_legacy_file(source: Path, target: Path) -> None:
    if target.exists() or not _legacy_entry(source, stat.S_ISREG):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as pending:
        temporary = Path(pending.name)
    try:
        shutil.copyfile(source, temporary)
        # На Windows rename публикует целый файл и не заменяет существующий.
        temporary.rename(target)
    except FileExistsError:
        pass
    finally:
        temporary.unlink(missing_ok=True)


def _migrate_user_data(old: Path, local: Path) -> None:
    marker = local / _USER_DATA_MIGRATED
    if marker.is_file():
        return
    copied = True

    def copy(relative: Path) -> None:
        nonlocal copied
        try:
            _copy_legacy_file(old / relative, local / relative)
        except OSError:
            copied = False
            log.warning("Не удалось скопировать пользовательский файл: %s", relative)

    try:
        if _legacy_entry(old, stat.S_ISDIR):
            for name in _LEGACY_USER_FILES:
                copy(Path(name))
            for folder, pattern in _LEGACY_USER_FOLDERS.items():
                directory = old / folder
                if _legacy_entry(directory, stat.S_ISDIR):
                    for entry in directory.iterdir():
                        if entry.match(pattern):
                            copy(Path(folder) / entry.name)
        if copied:
            marker.touch()
    except OSError:
        log.warning("Перенос пользовательских данных продолжится при следующем запуске")


def use_user_data() -> None:
    """Вызывается только при старте обычного GUI, после проверки доступности службы."""
    global _user_data
    root = os.environ.get("LOCALAPPDATA")
    if not root or not Path(root).is_absolute():
        raise OSError("Не найден локальный каталог данных Windows.")
    local = Path(root) / "ZapretXmel" / "data"
    local.mkdir(parents=True, exist_ok=True)
    _migrate_user_data(install_root() / "data", local)
    _user_data = local
    data_dir.cache_clear()
    assets_dir.cache_clear()

@cache
def data_dir() -> Path:
    return _user_data if _user_data is not None else install_root() / "data"


def config_file() -> Path:
    return data_dir() / "config.json"


def logs_dir() -> Path:
    return data_dir() / "logs"


def backups_dir() -> Path:
    """Бэкапы ядра для отката обновления."""
    if uses_protected_core():
        return app_root() / "data" / "backups"
    return data_dir() / "backups"


def history_dir() -> Path:
    """История прогонов авто-подбора стратегий."""
    return data_dir() / "history"


def downloads_dir() -> Path:
    """Временные загрузки апдейтера."""
    return data_dir() / "downloads"


def core_downloads_dir() -> Path:
    if uses_protected_core():
        return app_root() / "data" / "downloads"
    return downloads_dir()


def upstream_dir() -> Path:
    """Отпечатки апстрима и отчёты о расхождениях."""
    return app_root() / "upstream"


# --- производные пути внутри ядра ---------------------------------------


def core_bin() -> Path:
    return core_dir() / "bin"


def core_lists() -> Path:
    return core_dir() / "lists"


def core_utils() -> Path:
    return core_dir() / "utils"


WINWS_NAMES = ("winws.exe", "winws2.exe")


def winws_exe(root: Path | None = None) -> Path:
    directory = core_bin() if root is None else root / "bin"
    for name in reversed(WINWS_NAMES):
        executable = directory / name
        if executable.is_file():
            return executable
    return directory / WINWS_NAMES[0]


def ensure_dirs() -> None:
    """Создаёт каталоги приложения. Ядро не трогаем — им занимается апдейтер."""
    for path in (data_dir(), logs_dir(), history_dir(), downloads_dir()):
        path.mkdir(parents=True, exist_ok=True)
    if _user_data is None:
        backups_dir().mkdir(parents=True, exist_ok=True)

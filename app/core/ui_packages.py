"""Проверка локального каталога оболочек и целостности пакетов."""

from __future__ import annotations

import hashlib
import json
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app import __version__ as APP_VERSION
from app.core.updater.github import parse_version

API_VERSION = 1
DIALOG_STYLE_VERSION = 1
_RELEASE_NUMBER = r"(?:0|[1-9][0-9]*)"
_APP_VERSION_RE = re.compile(rf"{_RELEASE_NUMBER}(?:\.{_RELEASE_NUMBER}){{2}}(?:-rc\.[1-9][0-9]*)?")
MIME = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".png": "image/png",
    ".webp": "image/webp",
}
FEATURE_LABELS = {
    "state": "Обзор состояния",
    "strategies": "Список и выбор стратегии",
    "preferences": "Чтение настроек",
    "bypass": "Управление обходом",
    "proxy": "Управление Telegram-прокси",
}
MAX_BYTES = 2 * 1024 * 1024
DEMO_PACKAGE_ID = "console"
PACKAGE_ID = re.compile(r"[a-z][a-z0-9-]{0,47}")
FILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.[a-z]{2,5}")
SHA256 = re.compile(r"[0-9a-f]{64}")
_TITLEBAR_ICON_KEYS = frozenset({"minimize", "maximize", "restore", "close"})
_TITLEBAR_ICON_BYTES = 32 * 1024
_TITLEBAR_ICON_SIDE = 96
TitlebarStyle = dict[str, str | int | dict[str, str]]


class PackageError(ValueError):
    """Каталог или пакет не прошёл проверку."""


@dataclass(frozen=True)
class AppCompatibility:
    minimum: str
    tested_with: str


@dataclass(frozen=True)
class UiPackage:
    routes: dict[str, tuple[str, bytes]]
    missing: tuple[str, ...]
    titlebar: TitlebarStyle = field(default_factory=dict)
    compatibility: AppCompatibility | None = None
    dialogs: dict[str, str | int] = field(default_factory=dict)


def _app_compatibility(manifest: dict) -> AppCompatibility | None:
    if "appCompatibility" not in manifest:
        return None
    data = manifest["appCompatibility"]
    if not isinstance(data, dict) or data.keys() != {"minimum", "testedWith"}:
        raise PackageError("В appCompatibility укажите minimum и testedWith.")

    for key, value in data.items():
        if not isinstance(value, str) or len(value) > 40 or not _APP_VERSION_RE.fullmatch(value):
            raise PackageError(f"В appCompatibility.{key} укажите версию ZapretXmel.")

    minimum = parse_version(data["minimum"])
    if parse_version(data["testedWith"]) < minimum:
        raise PackageError("Проверенная версия ZapretXmel не может быть ниже минимальной.")
    if parse_version(APP_VERSION) < minimum:
        raise PackageError(
            f"Для этой оболочки нужен ZapretXmel {data['minimum']} или новее. "
            f"Установлена версия {APP_VERSION}."
        )
    return AppCompatibility(data["minimum"], data["testedWith"])


def _titlebar(manifest: dict, routes: dict[str, tuple[str, bytes]]) -> TitlebarStyle:
    style = manifest.get("titlebar", {})
    colors = {"background", "foreground", "button", "accent"}
    if not isinstance(style, dict) or style.keys() - (colors | {"radius", "icons"}):
        raise PackageError("Неизвестный параметр оформления верхней панели.")
    for key, value in style.items():
        if key == "icons":
            _validate_titlebar_icons(value, routes)
            continue
        valid = (
            type(value) is int and 0 <= value <= 12 if key == "radius"
            else isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
        )
        if not valid:
            raise PackageError(f"Недопустимое значение titlebar.{key}.")
    return style


def _validate_titlebar_icons(icons: object, routes: dict[str, tuple[str, bytes]]) -> None:
    if not isinstance(icons, dict) or icons.keys() - _TITLEBAR_ICON_KEYS:
        raise PackageError("Допустимые ключи titlebar.icons: minimize, maximize, restore, close.")
    for key, filename in icons.items():
        if not isinstance(filename, str) or not FILE_NAME.fullmatch(filename):
            raise PackageError(f"Недопустимое имя файла в titlebar.icons.{key}.")
        mime, data = routes.get("/" + filename, ("", b""))
        if mime != "image/png" or not _is_titlebar_png(data):
            raise PackageError(
                f"titlebar.icons.{key} требует PNG до 32 КиБ и 96 × 96 из списка files."
            )


def _is_titlebar_png(data: bytes) -> bool:
    if not 33 <= len(data) <= _TITLEBAR_ICON_BYTES or not data.startswith(
        bytes.fromhex("89504e470d0a1a0a0000000d49484452")
    ):
        return False
    return all(1 <= side <= _TITLEBAR_ICON_SIDE for side in struct.unpack_from(">II", data, 16))


def _dialog_style(manifest: dict) -> dict[str, str | int]:
    style = manifest.get("dialogs", {})
    colors = {"background", "foreground", "muted", "header", "border", "surface", "accent"}
    ranges = {"width": (360, 720), "padding": (12, 32), "buttonRadius": (0, 20)}
    if not isinstance(style, dict) or style.keys() - (colors | ranges.keys() | {"actionAlignment"}):
        raise PackageError("Неизвестный параметр в dialogs.")
    for key, value in style.items():
        if key in ranges:
            low, high = ranges[key]
            valid = type(value) is int and low <= value <= high
        elif key == "actionAlignment":
            valid = value in ("left", "right", "stretch")
        else:
            valid = isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
        if not valid:
            raise PackageError(f"Недопустимое значение dialogs.{key}.")
    return style


def _missing_features(manifest: dict) -> tuple[str, ...]:
    features = manifest.get("features")
    if (
        not isinstance(features, dict) or features.keys() != FEATURE_LABELS.keys()
        or any(type(value) is not bool for value in features.values())
        or features["state"] is not True
    ):
        raise PackageError("Укажите поддержку всех возможностей API. Обзор состояния обязателен.")
    checks = manifest.get("checks")
    supported = {name for name, enabled in features.items() if enabled}
    if not isinstance(checks, dict) or checks.keys() != supported:
        raise PackageError("Для каждой поддерживаемой возможности нужен сценарий проверки.")
    for name, check in checks.items():
        if (
            not isinstance(check, dict)
            or set(check) != {"steps", "expected"}
            or not isinstance(check["steps"], list)
            or not 1 <= len(check["steps"]) <= 12
            or any(
                not isinstance(step, str) or not 0 < len(step.strip()) <= 500
                for step in check["steps"]
            )
            or not isinstance(check["expected"], str)
            or not 0 < len(check["expected"].strip()) <= 500
        ):
            raise PackageError(f"Для «{FEATURE_LABELS[name]}» укажите шаги и ожидаемый результат.")
    return tuple(label for name, label in FEATURE_LABELS.items() if not features[name])


def read_file(directory: Path, name: str, limit: int = MAX_BYTES) -> bytes:
    path = directory / name
    try:
        if path.resolve().parent != directory.resolve():
            raise PackageError(f"Файл выходит за пределы пакета: {name}.")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError as error:
        raise PackageError(f"Не удалось прочитать {name}.") from error
    if len(data) > limit:
        raise PackageError(f"Файл слишком большой: {name}.")
    return data


def parse_json(data: bytes) -> dict:
    try:
        value = json.loads(data)
    except ValueError as error:
        raise PackageError("Некорректный JSON.") from error
    if not isinstance(value, dict):
        raise PackageError("Ожидался JSON-объект.")
    return value


def verify(data: bytes, expected: object, name: str) -> None:
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise PackageError(f"Некорректная контрольная сумма: {name}.")
    if hashlib.sha256(data).hexdigest() != expected:
        raise PackageError(f"Контрольная сумма не совпала: {name}.")


def load_catalog(root: Path) -> dict[str, str]:
    return parse_catalog(read_file(root, "catalog.json", 64 * 1024))


def parse_catalog(raw: bytes) -> dict[str, str]:
    index = parse_json(raw)
    entries = index.get("packages")
    if type(index.get("schema")) is not int or index["schema"] != 1:
        raise PackageError("Версия каталога не поддерживается.")
    if not isinstance(entries, dict):
        raise PackageError("Ожидался список пакетов в поле packages.")
    for name, checksum in entries.items():
        if not PACKAGE_ID.fullmatch(name):
            raise PackageError("Недопустимый идентификатор оболочки.")
        if not isinstance(checksum, str) or not SHA256.fullmatch(checksum):
            raise PackageError(f"Некорректная контрольная сумма манифеста: {name}.")
    return entries


def load_package(root: Path, name: str) -> dict[str, tuple[str, bytes]]:
    return load_desktop_package(root, name).routes


def load_desktop_package(root: Path, name: str) -> UiPackage:
    entries = load_catalog(root)
    if name not in entries:
        raise PackageError(f"Оболочка «{name}» отсутствует в каталоге.")
    directory = root / name
    if directory.resolve().parent != root.resolve():
        raise PackageError("Папка оболочки выходит за пределы каталога.")
    return read_package(entries, name, lambda file, limit: read_file(directory, file, limit))


def read_package(
    entries: dict[str, str], name: str, read: Callable[[str, int], bytes],
) -> UiPackage:
    if name not in entries:
        raise PackageError(f"Оболочка «{name}» отсутствует в каталоге.")
    raw = read("manifest.json", 64 * 1024)
    verify(raw, entries[name], "manifest.json")
    return _assemble_package(name, parse_json(raw), read)


def load_preview_package(directory: Path) -> UiPackage:
    """Читает локальный черновик. Проверки формата такие же, как у каталога."""
    name = directory.name
    if not PACKAGE_ID.fullmatch(name):
        raise PackageError("Назовите папку оболочки так же, как её ID в манифесте.")
    manifest = parse_json(read_file(directory, "manifest.json", 64 * 1024))
    return _assemble_package(
        name, manifest, lambda file, limit: read_file(directory, file, limit), draft=True,
    )


def _assemble_package(
    name: str, manifest: dict, read: Callable[[str, int], bytes], *, draft: bool = False,
) -> UiPackage:
    if manifest.get("id") != name:
        raise PackageError("Идентификатор оболочки не совпадает с каталогом.")
    if type(manifest.get("api")) is not int or manifest["api"] != API_VERSION:
        raise PackageError("Версия API оболочки не поддерживается.")
    for key in ("title", "version"):
        value = manifest.get(key)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 80:
            raise PackageError(f"Укажите поле {key} в манифесте.")
    compatibility = _app_compatibility(manifest)
    if draft and compatibility is None:
        raise PackageError("Добавьте appCompatibility.minimum и testedWith в манифест оболочки.")
    missing = _missing_features(manifest)
    files = manifest.get("files")
    if not isinstance(files, dict) or "index.html" not in files or len(files) > 40:
        raise PackageError("Пакет должен содержать index.html и не более 40 файлов.")
    routes = {}
    remaining = MAX_BYTES
    for file, checksum in files.items():
        mime = MIME.get(Path(file).suffix)
        if not FILE_NAME.fullmatch(file) or mime is None:
            raise PackageError("Имя или тип файла пакета не поддерживается.")
        data = read(file, remaining)
        if not draft:
            verify(data, checksum, file)
        remaining -= len(data)
        routes["/" + file] = (mime, data)
    routes["/"] = routes["/index.html"]
    return UiPackage(
        routes, missing, _titlebar(manifest, routes), compatibility, _dialog_style(manifest)
    )

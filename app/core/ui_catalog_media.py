"""Проверка метаданных предпросмотра оболочек."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

PACKAGE_LIMIT = 2 * 1024 * 1024 + 64 * 1024
IMAGE_LIMIT = 2 * 1024 * 1024
ICON_LIMIT = 128 * 1024
GIF_LIMIT = 6 * 1024 * 1024
VIDEO_LIMIT = 24 * 1024 * 1024
FILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.[a-z]{3,4}")
SHA256 = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class Media:
    file: str
    sha256: str | None
    limit: int

    def verify(self, data: bytes) -> None:
        if not data or len(data) > self.limit or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError(f"Файл предпросмотра не прошёл проверку: {self.file}.")


@dataclass(frozen=True)
class Preview:
    title: str
    author: str
    description: str
    minimum: str
    accent: str
    screenshots: tuple[Media, ...]
    icon: Media | None = None
    video: Media | None = None
    poster: Media | None = None
    gif: Media | None = None
    package_bytes: int | None = None


def _text(data: dict, key: str, limit: int, *, required: bool = True) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"Проверьте поле предпросмотра {key}.")
    if any(ord(char) < 32 and char != "\n" for char in value):
        raise ValueError(f"Недопустимый символ в поле {key}.")
    return value.strip()


def _media(data: object, formats: tuple[str, ...], limit: int) -> Media:
    if not isinstance(data, dict):
        raise ValueError("Укажите файл предпросмотра и его SHA-256.")
    name, checksum = data.get("file"), data.get("sha256")
    if (not isinstance(name, str) or not FILE.fullmatch(name)
            or not name.endswith(formats) or not isinstance(checksum, str)
            or not SHA256.fullmatch(checksum)):
        raise ValueError("Некорректное имя, формат или SHA-256 файла предпросмотра.")
    return Media(name, checksum, limit)


def parse_preview(data: object) -> Preview:
    if not isinstance(data, dict):
        raise ValueError("Укажите метаданные предпросмотра.")
    title = _text(data, "title", 80)
    author = _text(data, "author", 80)
    description = _text(data, "description", 1200)
    if len(re.findall(r"[А-Яа-яЁё]", description)) < 12:
        raise ValueError("Добавьте описание оболочки на русском.")
    minimum = _text(data, "minimum", 24)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:-rc\.[1-9][0-9]*)?", minimum):
        raise ValueError("Укажите минимальную версию ZapretXmel для оболочки.")
    accent = _text(data, "accent", 7, required=False)
    if accent and not re.fullmatch(r"#[a-fA-F0-9]{6}", accent):
        raise ValueError("Цвет выделения задаётся в формате #RRGGBB.")
    images = (".png", ".webp", ".jpg", ".jpeg")
    screenshots = data.get("screenshots")
    if not isinstance(screenshots, list) or not 4 <= len(screenshots) <= 8:
        raise ValueError("Добавьте от четырёх до восьми скриншотов.")
    shots = tuple(_media(shot, images, IMAGE_LIMIT) for shot in screenshots)
    if len({shot.file for shot in shots}) != len(shots) or len({
        shot.sha256 for shot in shots
    }) != len(shots):
        raise ValueError("Скриншоты предпросмотра должны различаться.")
    icon = _media(data["icon"], (".png", ".webp"), ICON_LIMIT) if "icon" in data else None
    video = _media(data["video"], (".mp4", ".webm"), VIDEO_LIMIT) if "video" in data else None
    if ("poster" in data) != (video is not None):
        raise ValueError("Для видео нужна отдельная обложка.")
    poster = _media(data["poster"], images, IMAGE_LIMIT) if video else None
    gif = _media(data["gif"], (".gif",), GIF_LIMIT) if "gif" in data else None
    package_bytes = data.get("packageBytes")
    if "packageBytes" in data and (
        type(package_bytes) is not int or not 1 <= package_bytes <= PACKAGE_LIMIT
    ):
        raise ValueError("Размер пакета указывается в байтах в поле packageBytes.")
    return Preview(
        title, author, description, minimum, accent, shots, icon, video, poster, gif, package_bytes,
    )


def parse_previews(index: dict, packages: dict) -> dict[str, Preview]:
    values = index.get("previews", {})
    if not isinstance(values, dict) or values.keys() - packages.keys():
        raise ValueError("Предпросмотр должен относиться к оболочке из каталога.")
    return {name: parse_preview(value) for name, value in values.items()}

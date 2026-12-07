"""Читает одобренный снимок каталога оболочек из GitHub."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass

import requests

from app.core import ui_catalog_media, ui_packages

# Меняется при ревью каталога. Ветка сообщества может двигаться независимо.
REVISION = "8415ec9b1a173b35def7074c2cf00e9faff84b71"
CATALOG_SHA256 = "a727e948ca4e96561378622e142ee3dfabadebd4ea7ccb16d82cdf5ff654dcf3"
ROOT = f"https://raw.githubusercontent.com/igorxmel/ZapretXmel/{REVISION}"


def _download(path: str, limit: int) -> bytes:
    try:
        with requests.get(
            f"{ROOT}/{path}", timeout=(4, 8), stream=True, allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ui_packages.PackageError("Каталог GitHub недоступен.")
            data = bytearray()
            for chunk in response.iter_content(16 * 1024):
                data.extend(chunk)
                if len(data) > limit:
                    raise ui_packages.PackageError("Файл превышает лимит размера.")
    except requests.RequestException as error:
        raise ui_packages.PackageError("Не удалось получить данные каталога GitHub.") from error
    return bytes(data)


def _catalog_data() -> bytes:
    data = _download("catalog.json", 64 * 1024)
    ui_packages.verify(data, CATALOG_SHA256, "catalog.json")
    return data


def catalog() -> dict[str, str]:
    entries = ui_packages.parse_catalog(_catalog_data())
    entries.pop(ui_packages.DEMO_PACKAGE_ID, None)
    return entries


@dataclass(frozen=True)
class Entry:
    name: str
    preview: ui_catalog_media.Preview | None = None
    icon: bytes | None = None

    @property
    def title(self) -> str:
        return self.preview.title if self.preview else self.name.replace("-", " ").title()


def catalog_entries() -> list[Entry]:
    data = _catalog_data()
    packages = ui_packages.parse_catalog(data)
    try:
        previews = ui_catalog_media.parse_previews(ui_packages.parse_json(data), packages)
    except ValueError as error:
        raise ui_packages.PackageError(str(error)) from error

    def make_entry(name: str) -> Entry:
        preview = previews.get(name)
        icon = None
        if preview is not None and preview.icon is not None:
            with suppress(ui_packages.PackageError):
                icon = media(name, preview.icon)
        return Entry(name, preview, icon)

    names = [name for name in packages if name != ui_packages.DEMO_PACKAGE_ID]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(make_entry, names))


def media(name: str, asset: ui_catalog_media.Media) -> bytes:
    if (
        not ui_packages.PACKAGE_ID.fullmatch(name)
        or not ui_catalog_media.FILE.fullmatch(asset.file)
    ):
        raise ui_packages.PackageError("Недопустимый путь к файлу предпросмотра.")
    data = _download(f"{name}/preview/{asset.file}", asset.limit)
    try:
        asset.verify(data)
    except ValueError as error:
        raise ui_packages.PackageError(str(error)) from error
    return data


def load(name: str) -> ui_packages.UiPackage:
    return ui_packages.read_package(
        catalog(), name, lambda file, limit: _download(f"{name}/{file}", limit),
    )

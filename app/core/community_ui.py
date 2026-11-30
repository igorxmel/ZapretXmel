"""Читает одобренный снимок каталога оболочек из GitHub."""

from __future__ import annotations

import requests

from app.core import ui_packages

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


def catalog() -> dict[str, str]:
    data = _download("catalog.json", 64 * 1024)
    ui_packages.verify(data, CATALOG_SHA256, "catalog.json")
    return ui_packages.parse_catalog(data)


def load(name: str) -> ui_packages.UiPackage:
    # У первого официального «Пульта» манифест выпущен до деклараций.
    existing_missing = None
    if REVISION == "8415ec9b1a173b35def7074c2cf00e9faff84b71" and name == "console":
        existing_missing = (ui_packages.FEATURE_LABELS["preferences"],)
    return ui_packages.read_package(
        catalog(), name, lambda file, limit: _download(f"{name}/{file}", limit),
        existing_missing=existing_missing,
    )

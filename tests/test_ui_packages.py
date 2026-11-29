"""Пакет разрешён локальным каталогом и хранится как проверенный снимок."""

from pathlib import Path
from shutil import copytree

import pytest

from app.core.ui_packages import PackageError, load_catalog, load_package

CATALOG = Path(__file__).resolve().parents[1] / "assets/web-ui-demo"


def test_demo_is_registered_and_can_be_served():
    assert "console" in load_catalog(CATALOG)
    routes = load_package(CATALOG, "console")
    assert routes["/"] == routes["/index.html"]
    assert routes["/app.js"][0] == "text/javascript"


def test_unlisted_package_is_rejected():
    with pytest.raises(PackageError, match="отсутствует в каталоге"):
        load_package(CATALOG, "../console")


@pytest.mark.parametrize("file", ["manifest.json", "app.js"])
def test_changed_package_is_rejected(tmp_path, file):
    catalog = tmp_path / "catalog"
    copytree(CATALOG, catalog)
    target = catalog / "console" / file
    target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(PackageError, match="Контрольная сумма не совпала"):
        load_package(catalog, "console")

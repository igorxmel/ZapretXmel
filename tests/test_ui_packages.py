"""Пакет разрешён локальным каталогом и хранится как проверенный снимок."""

import hashlib
import json
from pathlib import Path
from shutil import copytree

import pytest

from app.core import community_ui
from app.core.config import Settings
from app.core.ui_packages import (
    PackageError,
    load_catalog,
    load_desktop_package,
    load_package,
    load_preview_package,
)

CATALOG = Path(__file__).resolve().parents[1] / "assets/web-ui-demo"


def test_demo_is_registered_and_can_be_served():
    assert "console" in load_catalog(CATALOG)
    routes = load_package(CATALOG, "console")
    assert routes["/"] == routes["/index.html"]
    assert routes["/app.js"][0] == "text/javascript"
    assert load_desktop_package(CATALOG, "console").missing == ()


def test_saved_shell_is_kept_when_migrating_to_the_library():
    settings = Settings.from_dict({"desktop_shell": "github:paper"})
    assert settings.community_shells == ["paper"]


def test_shell_library_filters_bad_and_repeated_ids():
    settings = Settings.from_dict({
        "desktop_shell": "github:linen",
        "community_shells": ["paper", "../outside", "paper", None, "console"],
    })
    assert settings.community_shells == ["paper", "linen"]


@pytest.mark.parametrize("choice", ["builtin", "github:console"])
def test_saved_demo_falls_back_to_standard(choice):
    settings = Settings.from_dict({
        "desktop_shell": choice,
        "community_shells": ["console", "paper"],
    })
    assert settings.desktop_shell == ""
    assert settings.community_shells == ["paper"]


def test_community_catalog_filters_demo(monkeypatch):
    entries = {"console": "a" * 64, "paper": "b" * 64}
    raw = json.dumps({"schema": 1, "packages": entries}).encode()
    monkeypatch.setattr(community_ui, "_download", lambda path, limit: raw)
    assert community_ui.catalog() == {"paper": "b" * 64}
    with pytest.raises(PackageError, match="отсутствует в каталоге"):
        community_ui.load("console")

    entries["new-shell"] = "c" * 64
    raw = json.dumps({"schema": 1, "packages": entries}).encode()
    assert community_ui.catalog() == {"paper": "b" * 64, "new-shell": "c" * 64}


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



@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("missing-feature", "Укажите поддержку всех"),
        ("missing-check", "нужен сценарий"),
        ("empty-step", "укажите шаги"),
        ("declared-missing", ""),
    ],
)
def test_manifest_declares_features_and_covers_each_with_a_check(tmp_path, change, error):
    catalog = tmp_path / "catalog"
    copytree(CATALOG, catalog)
    path = catalog / "console" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    if change == "missing-feature":
        del manifest["features"]["proxy"]
    elif change == "missing-check":
        del manifest["checks"]["proxy"]
    elif change == "empty-step":
        manifest["checks"]["proxy"]["steps"] = ["  "]
    else:
        manifest["features"]["proxy"] = False
        del manifest["checks"]["proxy"]

    content = json.dumps(manifest, ensure_ascii=False).encode()
    path.write_bytes(content)
    index = catalog / "catalog.json"
    index.write_text(json.dumps(
        {"schema": 1, "packages": {"console": hashlib.sha256(content).hexdigest()}}
    ), encoding="utf-8")
    if error:
        with pytest.raises(PackageError, match=error):
            load_desktop_package(catalog, "console")
    else:
        package = load_desktop_package(catalog, "console")
        assert package.missing == ("Управление Telegram-прокси",)


def test_preview_loads_edited_files_without_a_catalog(tmp_path):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    source = package / "app.js"
    source.write_bytes(b"// locally edited")
    manifest = (package / "manifest.json").read_bytes()
    assert load_preview_package(package).routes["/app.js"][1] == b"// locally edited"
    assert (package / "manifest.json").read_bytes() == manifest


def test_preview_rejects_references_outside_the_package(tmp_path):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"]["../escape.js"] = ""
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PackageError, match="Имя или тип"):
        load_preview_package(package)


@pytest.mark.parametrize("style", [
    {"background": "transparent"}, {"radius": -1}, {"radius": True}, {"extra": "value"},
])
def test_preview_rejects_invalid_titlebar_styles(tmp_path, style):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["titlebar"] = style
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PackageError, match="верхней панели|titlebar"):
        load_preview_package(package)


def test_preview_keeps_custom_titlebar_settings(tmp_path):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    style = {"background": "#223044", "accent": "#87c9ff", "radius": 10}
    manifest["titlebar"] = style
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert load_preview_package(package).titlebar == style


_TITLEBAR_TEST_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489000000"
    "0a49444154789c636000020000050001e9fadcd80000000049454e44ae426082"
)

@pytest.mark.parametrize("role, filename, data, accepted", [
    ("close", "cat.png", _TITLEBAR_TEST_PNG, True),
    ("restore", "cat.png", _TITLEBAR_TEST_PNG, True),
    ("return", "cat.png", _TITLEBAR_TEST_PNG, False),
    ("close", "missing.png", _TITLEBAR_TEST_PNG, False),
    ("close", "cat.png", b"not a PNG", False),
    ("close", "cat.png",
     _TITLEBAR_TEST_PNG[:16] + bytes.fromhex("00000061") + _TITLEBAR_TEST_PNG[20:],
     False),
])
def test_titlebar_icons_are_small_png_files_in_package(tmp_path, role, filename, data, accepted):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    (package / "cat.png").write_bytes(data)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"]["cat.png"] = ""
    manifest["titlebar"] = {"icons": {role: filename}}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    if accepted:
        assert load_preview_package(package).titlebar == manifest["titlebar"]
    else:
        with pytest.raises(PackageError, match="titlebar"):
            load_preview_package(package)


@pytest.mark.parametrize(("current", "minimum", "tested_with", "accepted"), [
    ("0.6.3-rc.2", "0.6.3", "0.6.3", False),
    ("0.6.3", "0.6.3-rc.2", "0.6.3", True),
    ("0.7.0", "0.6.3", "0.6.3", True),
    ("0.6.3", "0.6.3", "0.7.0", True),
])
def test_app_compatibility_enforces_only_minimum(
    monkeypatch, current, minimum, tested_with, accepted,
):
    from app.core import ui_packages

    monkeypatch.setattr(ui_packages, "APP_VERSION", current)
    manifest = {"appCompatibility": {"minimum": minimum, "testedWith": tested_with}}
    if accepted:
        result = ui_packages._app_compatibility(manifest)
        assert result.minimum == minimum and result.tested_with == tested_with
    else:
        with pytest.raises(PackageError, match=r"0\.6\.3 или новее"):
            ui_packages._app_compatibility(manifest)


@pytest.mark.parametrize("data", [
    None,
    {"minimum": "0.6.3"},
    {"minimum": ">=0.6.3", "testedWith": "0.6.3"},
    {"minimum": "0.6.3", "testedWith": "0.6.3-rc.1"},
])
def test_app_compatibility_rejects_malformed_or_reversed_versions(data):
    from app.core import ui_packages

    with pytest.raises(PackageError):
        ui_packages._app_compatibility({"appCompatibility": data})


def test_legacy_catalog_package_loads_without_app_compatibility(tmp_path):
    catalog = tmp_path / "demo"
    copytree(CATALOG, catalog)
    path = catalog / "console" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    del manifest["appCompatibility"]
    data = json.dumps(manifest).encode()
    path.write_bytes(data)
    index = catalog / "catalog.json"
    index.write_text(json.dumps({"schema": 1, "packages": {
        "console": hashlib.sha256(data).hexdigest(),
    }}), encoding="utf-8")

    assert load_desktop_package(catalog, "console").compatibility is None
    with pytest.raises(PackageError, match="appCompatibility"):
        load_preview_package(catalog / "console")

@pytest.mark.parametrize("style", [
    {"background": "#121212; padding: 0"},
    {"width": 0},
    {"buttonRadius": True},
    {"actionAlignment": "hidden"},
    {"text": "Подменить текст подтверждения"},
])
def test_preview_rejects_unsupported_dialog_styles(tmp_path, style):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["dialogs"] = style
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PackageError, match="dialogs"):
        load_preview_package(package)


def test_preview_passes_dialog_style_to_the_package(tmp_path):
    package = tmp_path / "console"
    copytree(CATALOG / "console", package)
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    style = {"background": "#172238", "width": 520, "actionAlignment": "stretch"}
    manifest["dialogs"] = style
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert load_preview_package(package).dialogs == style

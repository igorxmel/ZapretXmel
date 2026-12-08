
import hashlib
import json

import pytest

from app.core import community_ui, ui_catalog_media, ui_packages


def _asset(name: str, data: bytes = b"example") -> dict:
    return {"file": name, "sha256": hashlib.sha256(data).hexdigest()}


def _preview() -> dict:
    return {
        "title": "Glass", "author": "Alice",
        "description": "Светлая оболочка с компактным списком стратегий.",
        "minimum": "1.1.1", "accent": "#aa7711", "packageBytes": 12345,
        "screenshots": [_asset(f"screen-{i}.png", bytes([i])) for i in range(4)],
    }


def test_catalog_media_is_separate_from_package(monkeypatch):
    entry = _preview()
    entry["icon"] = _asset("icon.png")
    raw = json.dumps({
        "schema": 1, "packages": {"glass": "a" * 64, "old-shell": "b" * 64},
        "previews": {"glass": entry},
    }).encode()
    calls = []

    def download(path, limit):
        calls.append((path, limit))
        return raw if path == "catalog.json" else b"example"

    monkeypatch.setattr(community_ui, "_download", download)
    monkeypatch.setattr(community_ui, "CATALOG_SHA256", hashlib.sha256(raw).hexdigest())
    glass, legacy = community_ui.catalog_entries()
    assert glass.title == "Glass" and glass.preview.author == "Alice"
    assert glass.preview.package_bytes == 12345
    assert glass.icon == b"example" and legacy.preview is None
    assert {path for path, _limit in calls} == {"catalog.json", "glass/preview/icon.png"}
    assert ui_packages.parse_catalog(raw)["glass"] == "a" * 64


@pytest.mark.parametrize(("key", "value"), [
    ("author", ""), ("description", "English only"), ("screenshots", []),
    ("icon", _asset("../icon.png")), ("accent", "red"),
    ("video", _asset("video.mp4")),
    ("packageBytes", True), ("packageBytes", 0), ("packageBytes", 3 * 1024 * 1024),
])
def test_bad_catalog_metadata_is_rejected(key, value):
    with pytest.raises(ValueError):
        ui_catalog_media.parse_preview({**_preview(), key: value})


def test_media_checksum_is_enforced(monkeypatch):
    monkeypatch.setattr(community_ui, "_download", lambda *_args: b"damaged")
    icon = ui_catalog_media.parse_preview({**_preview(), "icon": _asset("icon.png")}).icon
    with pytest.raises(ui_packages.PackageError):
        community_ui.media("glass", icon)


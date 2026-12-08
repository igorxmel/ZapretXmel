"""Встроенная карточка штатного интерфейса и материалы из README."""

from app import __version__
from app.core import paths, ui_catalog_media, ui_packages
from app.core.community_ui import Entry

SCREENSHOTS = ("dashboard.png", "strategies.png", "autopick.png", "diagnostics.png", "updates.png")
VIDEO = "standard-xmel.mp4"
FILES = (*SCREENSHOTS, VIDEO)


def entry(accent: str) -> Entry:
    screenshots = tuple(
        ui_catalog_media.Media(file, None, ui_catalog_media.IMAGE_LIMIT) for file in SCREENSHOTS
    )
    return Entry(
        "standard-xmel",
        ui_catalog_media.Preview(
            title="Standard Xmel",
            author="IgorXmel",
            description="Стандартная оболочка ZapretXmel, встроенная в программу.",
            minimum=__version__,
            accent=accent,
            screenshots=screenshots,
            video=ui_catalog_media.Media(VIDEO, None, ui_catalog_media.VIDEO_LIMIT),
            poster=screenshots[0],
        ),
    )


def read_asset(asset: ui_catalog_media.Media) -> bytes:
    if paths.is_frozen():
        root = paths.assets_dir() / "standard-shell"
    else:
        root = paths.app_root() / "media"
    return ui_packages.read_file(root, asset.file, asset.limit)

"""Проверяет данные ветки без запуска кода оболочки."""

import argparse
from pathlib import Path

from ui_catalog_media import parse_previews
from ui_packages import PackageError, load_catalog, load_package, parse_json, read_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        entries = load_catalog(args.root)
        index = parse_json(read_file(args.root, "catalog.json", 64 * 1024))
        previews = parse_previews(index, entries)
        missing = entries.keys() - previews.keys() - {"console"}
        if missing:
            raise PackageError("Добавьте предпросмотр: " + ", ".join(sorted(missing)))
        for name in sorted(entries):
            routes = load_package(args.root, name)
            directory = args.root / name
            expected = {url[1:] for url in routes if url != "/"} | {"manifest.json"}
            if (preview := previews.get(name)) is not None:
                expected.add("preview")
                manifest_data = read_file(directory, "manifest.json", 64 * 1024)
                manifest = parse_json(manifest_data)
                package_bytes = len(manifest_data) + sum(
                    len(data) for route, (_mime, data) in routes.items() if route != "/"
                )
                if preview.package_bytes not in (None, package_bytes):
                    raise PackageError(f"{name}: packageBytes должен быть равен {package_bytes}.")
                print(f"{name}: packageBytes = {package_bytes}")
                if preview.minimum != manifest.get("appCompatibility", {}).get("minimum"):
                    raise PackageError(f"{name}: minimum должен совпадать с манифестом.")
                media_dir = directory / "preview"
                if not media_dir.is_dir() or media_dir.resolve().parent != directory.resolve():
                    raise PackageError(f"{name}: неверная папка предпросмотра.")
                assets = [
                    *preview.screenshots, preview.icon, preview.gif, preview.video, preview.poster,
                ]
                referenced = {asset.file for asset in assets if asset}
                if {item.name for item in media_dir.iterdir()} != referenced:
                    raise PackageError(f"{name}: набор файлов preview не совпадает с каталогом.")
                for asset in assets:
                    if asset:
                        asset.verify(read_file(media_dir, asset.file, asset.limit))
            if {item.name for item in directory.iterdir()} != expected:
                raise PackageError(f"Содержимое {name} не совпадает с манифестом.")
            print(f"Проверен пакет {name}")
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Пакетов проверено: {len(entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

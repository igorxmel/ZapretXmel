"""Build a reviewer summary without running shell code."""

import argparse
import re
import subprocess
from pathlib import Path

API = re.compile(
    r"""/api/v1/([a-z][a-z0-9-]*)|"""
    r"""\b(?:api|request|call|command|get|post)\(\s*["']([a-z][a-z0-9-]*)["']"""
)
SOURCE = {".js", ".mjs", ".cjs", ".html", ".htm", ".ts"}


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=check,
    )


def calls(repo, revision, path):
    result = git(repo, "show", f"{revision}:{path}", check=False)
    if result.returncode:
        return set()
    source = result.stdout.decode("utf-8", errors="replace")
    return {direct or helper for direct, helper in API.findall(source)}


def report(repo, base, head):
    base, head = [
        git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        .stdout.decode().strip()
        for ref in (base, head)
    ]
    paths = git(repo, "diff", "--no-renames", "--name-only", "-z", base, head, "--")
    print("### Изменения в оболочках\n")
    packages = set()
    for revision in (base, head):
        listing = git(repo, "ls-tree", "-r", "--name-only", "-z", revision)
        packages.update(
            path.split("/", 1)[0]
            for path in listing.stdout.decode("utf-8", errors="replace").split("\0")
            if path.count("/") == 1 and path.endswith("/manifest.json")
        )
    for path in paths.stdout.decode("utf-8", errors="replace").split("\0"):
        if path != "catalog.json" and path.split("/", 1)[0] not in packages:
            continue
        label = path.replace("\r", " ").replace("\n", " ").replace(chr(96), "'")
        print(f"- \x60{label}\x60")
        if Path(path).suffix.lower() in SOURCE:
            added = sorted(calls(repo, head, path) - calls(repo, base, path))
            if added:
                print(f"  - Возможные новые вызовы API — {', '.join(added)}.")
    print("\nСводка ищет явные вызовы. Динамические имена проверяются при ревью.")


def main():
    parser = argparse.ArgumentParser(description="Сводка изменений оболочек для ревью.")
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    report(args.repo, args.base, args.head)


if __name__ == "__main__":
    main()

"""Проверяемый пресет hosts для нескольких сервисов ИИ."""

from __future__ import annotations

import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_address
from threading import Lock

import requests

from app.core import hosts
from app.core.probe.http import CURL

_CHANGE_LOCK = Lock()

SOURCE = "https://raw.githubusercontent.com/Internet-Helper/GeoHideDNS/main/hosts"
SOURCES = tuple(f"{SOURCE}/{area}hosts" for area in ("eu/", "us/", ""))
MAX_SOURCE_SIZE = 512 * 1024
PRIMARY_DOMAINS = frozenset({"chatgpt.com", "claude.ai", "gemini.google.com"})
DOMAINS = PRIMARY_DOMAINS | {
    "api.openai.com", "auth.openai.com", "cdn.oaistatic.com", "files.oaiusercontent.com",
    "api.anthropic.com", "geminiweb-pa.clients6.google.com",
}


def candidates(text: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for line in text.splitlines():
        address, *aliases = line.partition("#")[0].split() or ("",)
        try:
            ip = ip_address(address)
        except ValueError:
            continue
        if ip.version != 4 or not ip.is_global or ip.is_multicast:
            continue
        for alias in aliases:
            name = alias.lower().rstrip(".")
            if name in DOMAINS and address not in result[name] and len(result[name]) < 3:
                result[name].append(address)
    return dict(result)


def _reachable(domain: str, address: str) -> bool:
    try:
        result = subprocess.run(  # noqa: S603 — системный curl, проверенные домен и IPv4
            [str(CURL), "--disable", "--noproxy", "*", "--proto", "=https",
             "--resolve", f"{domain}:443:{address}", "--head", "--silent",
             "--output", "NUL", "--write-out", "%{http_code}", "--max-time", "4",
             f"https://{domain}/"],
            capture_output=True, text=True, timeout=5, creationflags=hosts.CREATE_NO_WINDOW,
            check=False,
        )
        code = int(result.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and (200 <= code < 400 or code == 401)


def _verify(item: tuple[str, list[str]]) -> tuple[str, str]:
    domain, addresses = item
    address = next((value for value in addresses if _reachable(domain, value)), "")
    return domain, address


def _fetch(source: str) -> dict[str, list[str]]:
    with requests.get(source, stream=True, timeout=(3, 5), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Источник AI DNS не вернул список адресов.")
        data = bytearray()
        for chunk in response.iter_content(chunk_size=16 * 1024):
            data.extend(chunk)
            if len(data) > MAX_SOURCE_SIZE:
                raise ValueError("Список AI DNS слишком большой.")
    return candidates(data.decode("utf-8-sig"))


def _source_options(source: str) -> dict[str, list[str]]:
    try:
        return _fetch(source)
    except (OSError, ValueError, requests.RequestException):
        return {}


def enable() -> tuple[int, tuple[str, ...]]:
    if not CURL.is_file():
        raise ValueError("Для проверки адресов AI DNS нужен системный curl.")
    existing = hosts.ai_unmanaged_hosts()
    options: dict[str, list[str]] = defaultdict(list)
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        for records in pool.map(_source_options, SOURCES):
            for name, addresses in records.items():
                if name not in existing:
                    options[name] = list(dict.fromkeys([*options[name], *addresses[:2]]))
    with ThreadPoolExecutor(max_workers=len(DOMAINS)) as pool:
        results = pool.map(_verify, options.items())
        verified = {domain: address for domain, address in results if address}
    reached = tuple(sorted(PRIMARY_DOMAINS.intersection(verified)))
    if not reached:
        raise ValueError("Ни один сервис AI DNS не прошёл проверку HTTPS. Файл hosts сохранён.")
    count = hosts.apply(
        "\n".join(f"{address} {domain}" for domain, address in sorted(verified.items())),
        hosts.AI_MARKERS, skip_existing=True,
    )
    return count, reached


def set_enabled(enabled: bool) -> tuple[int, tuple[str, ...]]:
    """Устанавливает состояние секции AI DNS из любого интерфейса."""
    with _CHANGE_LOCK:
        if not hosts.status().readable:
            raise hosts.HostsLocked()
        if not enabled:
            hosts.remove(hosts.AI_MARKERS)
        elif not hosts.ai_enabled():
            return enable()
        return 0, ()

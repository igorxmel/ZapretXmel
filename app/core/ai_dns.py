"""Проверяемый пресет hosts для нескольких сервисов ИИ."""

from __future__ import annotations

import logging
import subprocess
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from ipaddress import ip_address, ip_network
from itertools import zip_longest
from threading import Lock

import dns.exception
import dns.flags
import dns.message
import dns.rcode
import dns.rdatatype
import httpx
import requests

from app.core import hosts
from app.core.probe.http import CURL

_CHANGE_LOCK = Lock()

SOURCE = "https://raw.githubusercontent.com/Internet-Helper/GeoHideDNS/main/hosts"
SOURCES = (
    *(f"{SOURCE}/{area}hosts" for area in ("eu/", "us/", "")),
    "https://raw.githubusercontent.com/ImMALWARE/dns.malw.link/master/hosts",
)
DOH_SOURCES = (
    "https://dns.malw.link/dns-query",
    "https://dns.dns-ai.ru/dns-query",
    "https://dns.geodema.love/dns-query",
    "https://dns.comss.one/dns-query",
    "https://sync.bezmezhau.com/dns-query",
)
MAX_SOURCE_SIZE = 2 * 1024 * 1024
MAX_DNS_SIZE = 65535
PROBE_PARALLEL = 12
GROUPS = {
    "chatgpt.com": (
        "api.openai.com", "auth.openai.com", "cdn.oaistatic.com", "files.oaiusercontent.com",
    ),
    "claude.ai": ("api.anthropic.com",),
    "gemini.google.com": ("geminiweb-pa.clients6.google.com",),
}
PRIMARY_DOMAINS = frozenset(GROUPS)
DOMAINS = PRIMARY_DOMAINS.union(*GROUPS.values())
_GOOGLE_DOMAINS = frozenset(("gemini.google.com", *GROUPS["gemini.google.com"]))
# Прямой Google может ответить на HEAD даже при ограничении Gemini.
_GOOGLE_FRONTENDS = tuple(map(ip_network, (
    "64.233.160.0/19", "66.102.0.0/20", "66.249.64.0/19", "72.14.192.0/18",
    "74.125.0.0/16", "108.177.0.0/17", "142.250.0.0/15", "172.217.0.0/16",
    "172.253.0.0/16", "173.194.0.0/16", "209.85.128.0/17", "216.58.192.0/19",
    "216.239.32.0/19",
)))
log = logging.getLogger(__name__)


def _public_v4(value: str) -> str:
    try:
        ip = ip_address(value)
    except ValueError:
        return ""
    return str(ip) if ip.version == 4 and ip.is_global and not ip.is_multicast else ""



def candidates(text: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for line in text.splitlines():
        address, *aliases = line.partition("#")[0].split() or ("",)
        if not (address := _public_v4(address)):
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


def _query_doh(client: httpx.Client, source: str, domain: str) -> list[str]:
    query = dns.message.make_query(domain, dns.rdatatype.A)
    headers = {"Content-Type": "application/dns-message", "Accept": "application/dns-message"}
    try:
        with client.stream("POST", source, content=query.to_wire(), headers=headers) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=4096):
                body.extend(chunk)
                if len(body) > MAX_DNS_SIZE:
                    return []
        answer = dns.message.from_wire(bytes(body))
        if (not query.is_response(answer) or answer.rcode() != dns.rcode.NOERROR
                or answer.flags & dns.flags.TC):
            return []
        rrset = answer.resolve_chaining().answer
        if rrset is None:
            return []
        return list(dict.fromkeys(
            address for record in rrset if (address := _public_v4(record.address))
        ))[:2]
    except (OSError, dns.exception.DNSException, httpx.HTTPError, ValueError) as error:
        log.debug("AI DNS: DoH %s для %s недоступен (%s)", source, domain, type(error).__name__)
        return []


def _collect(domains: frozenset[str]) -> dict[str, list[str]]:
    """Чередует адреса из разных источников, чтобы сразу проверить разные сети."""
    options = defaultdict(list)
    with (
        httpx.Client(http2=True, trust_env=False, timeout=5) as client,
        ThreadPoolExecutor(max_workers=PROBE_PARALLEL) as pool,
    ):
        lists = [pool.submit(_source_options, source) for source in SOURCES]
        queries = [
            (domain, pool.submit(_query_doh, client, source, domain))
            for domain in sorted(domains) for source in DOH_SOURCES
        ]
        for job in lists:
            for domain, addresses in job.result().items():
                if domain in domains:
                    options[domain].append(addresses[:2])
        for domain, job in queries:
            if addresses := job.result():
                options[domain].append(addresses)
    return {
        domain: list(dict.fromkeys(
            ip for row in zip_longest(*rows) for ip in row
            if ip and (domain not in _GOOGLE_DOMAINS
                       or not any(ip_address(ip) in net for net in _GOOGLE_FRONTENDS))
        ))
        for domain, rows in options.items()
    }


def _verified(options: dict[str, list[str]]) -> dict[str, str]:
    """Держит до трёх проверок на домен и прекращает поиск после первого успеха."""
    remaining = {domain: iter(addresses) for domain, addresses in options.items()}
    verified = {}
    with ThreadPoolExecutor(max_workers=PROBE_PARALLEL) as pool:
        pending = {}

        def submit(domain):
            if address := next(remaining[domain], None):
                pending[pool.submit(_reachable, domain, address)] = domain, address

        for domain in remaining:
            for _ in range(3):
                submit(domain)
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                domain, address = pending.pop(future)
                if domain in verified or future.cancelled():
                    continue
                if future.result():
                    verified[domain] = address
                    for other, (other_domain, _) in pending.items():
                        if other_domain == domain:
                            other.cancel()
                else:
                    submit(domain)
    return verified


def enable() -> tuple[int, tuple[str, ...]]:
    if not CURL.is_file():
        raise ValueError("Для проверки адресов AI DNS нужен системный curl.")
    options = _collect(DOMAINS - hosts.ai_unmanaged_hosts())
    primary = {domain: addresses for domain, addresses in options.items() if domain in GROUPS}
    if not any(primary.values()):
        raise ValueError("Источники не дали подходящих адресов для AI DNS. Hosts сохранён.")
    verified = _verified(primary)
    reached = tuple(sorted(verified))
    if not reached:
        raise ValueError("Ни один адрес AI DNS не прошёл проверку HTTPS. Hosts сохранён.")
    verified.update(_verified({
        domain: options[domain] for service in reached for domain in GROUPS[service]
        if domain in options
    }))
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

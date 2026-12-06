"""HTTP- и TLS-пробы через системный curl.

Берём ту же методику, что и консольный тестер апстрима: каждая цель
проверяется тремя способами — обычный HTTP/1.1 и принудительные TLS 1.2 и
TLS 1.3. Разные версии TLS блокируются по-разному, поэтому стратегия, которая
чинит одну из них, но ломает другую, видна сразу.

Отдельно выделяется исход SSL: если вместо сайта приходит чужой сертификат или
имя не резолвится, виноват не обход, а подмена DNS — менять стратегию
бесполезно, и интерфейс говорит об этом прямо.
"""

from __future__ import annotations

import functools
import logging
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from app.core.probe.icmp import ping
from app.core.probe.targets import Target

log = logging.getLogger(__name__)

CURL = Path(r"C:\Windows\System32\curl.exe")
CREATE_NO_WINDOW = 0x08000000

# curl возвращает 35 при неподдерживаемой версии TLS в Schannel.
_EXIT_SSL_CONNECT_ERROR = 35

_SSL_PATTERNS = re.compile(
    r"could not resolve host|certificate|self[- ]?signed|verify failed|local issuer",
    re.IGNORECASE,
)
_UNSUPPORTED_PATTERNS = re.compile(
    r"does not support|not supported|unsupported protocol|unsupported option"
    r"|unrecognized option|unknown option|unsupported feature",
    re.IGNORECASE,
)


class Outcome(StrEnum):
    OK = "OK"
    ERROR = "ERROR"
    UNSUPPORTED = "UNSUP"
    SSL = "SSL"


LABELS: dict[Outcome, str] = {
    Outcome.OK: "работает",
    Outcome.ERROR: "не отвечает",
    Outcome.UNSUPPORTED: "протокол не поддержан",
    Outcome.SSL: "подмена сертификата или DNS",
}

# Протоколы в том же наборе, что и у апстримного тестера.
PROTOCOLS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("HTTP", ("--http1.1",)),
    ("TLS1.2", ("--tlsv1.2", "--tls-max", "1.2")),
    ("TLS1.3", ("--tlsv1.3", "--tls-max", "1.3")),
)

# Хост для разовой проверки возможностей curl. Нужен заведомо живой и не
# попадающий под блокировки, иначе проверка спутает «протокол не умеем»
# с «сайт недоступен».
_CAPABILITY_HOST = "https://www.gstatic.com"

# Schannel по умолчанию ходит проверять отзыв сертификата, и у него это жёсткая ошибка: нет ответа
# от сервера отзыва, значит, нет и соединения. Браузеры в таком случае просто идут дальше, поэтому
# сайт открывался, а проверка считала его сломанным. Цепочка сертификата проверяется как обычно,
# так что подмена по-прежнему видна.
NO_REVOKE = "--ssl-no-revoke"

_capability_lock = threading.Lock()


def supported_protocols() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Один замер на всех: `functools.cache` сам по себе не мешает потокам мерить одновременно.

    Быстрая проверка спрашивает из всех потоков сразу, и первая после запуска гоняла по три curl
    на каждый поток.
    """
    with _capability_lock:
        return _detect_protocols()


@functools.cache
def _detect_protocols() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Протоколы, которые системный curl действительно умеет.

    В Windows 10 curl собран со Schannel, и `--tls-max 1.3` там отвергается:
    «TLS 1.3 not supported on Windows prior to 11». Если не отсеять такой
    протокол заранее, каждая стратегия получит треть заведомо бесполезных
    проб — время прогона вырастет, а в результатах появятся числа, которые
    невозможно сойтись.
    """
    if not curl_available():
        return PROTOCOLS

    def supported(protocol: tuple[str, tuple[str, ...]]) -> bool:
        name, args = protocol
        command = [
            str(CURL), "-I", "-s", "--show-error", "-o", "NUL",
            "-m", "8", "--connect-timeout", "4", NO_REVOKE, *args, _CAPABILITY_HOST,
        ]
        try:
            completed = subprocess.run(  # noqa: S603 — фиксированный путь к системному curl
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return True  # сеть подвела — протокол не виноват

        if _UNSUPPORTED_PATTERNS.search(completed.stderr):
            log.info("curl не поддерживает %s — проба отключена", name)
            return False
        return True

    with ThreadPoolExecutor(max_workers=len(PROTOCOLS)) as pool:
        flags = list(pool.map(supported, PROTOCOLS))
    return tuple(protocol for protocol, ok in zip(PROTOCOLS, flags, strict=True) if ok) or PROTOCOLS


@dataclass(frozen=True)
class ProbeResult:
    """Исход одной пробы — одна цель, один протокол."""

    target: str
    protocol: str
    outcome: Outcome
    http_code: str = ""
    elapsed_ms: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class TargetResult:
    """Все пробы по одной цели плюс пинг."""

    target: Target
    probes: list[ProbeResult]
    ping_ms: float | None = None

    @property
    def ok_count(self) -> int:
        return sum(1 for probe in self.probes if probe.outcome is Outcome.OK)

    @property
    def has_ssl_problem(self) -> bool:
        return any(probe.outcome is Outcome.SSL for probe in self.probes)


class CurlMissingError(Exception):
    """В системе нет curl.exe — проверки выполнить нечем."""


def curl_available() -> bool:
    return CURL.exists()


def _classify(returncode: int, stderr: str) -> Outcome:
    if _SSL_PATTERNS.search(stderr):
        return Outcome.SSL
    if returncode == _EXIT_SSL_CONNECT_ERROR or _UNSUPPORTED_PATTERNS.search(stderr):
        return Outcome.UNSUPPORTED
    if returncode == 0:
        return Outcome.OK
    return Outcome.ERROR


@functools.cache
def http3_curl() -> Path | None:
    """Приоритет у бинарника из сборки. В исходниках годится системный curl с HTTP/3."""
    bundled = getattr(sys, "_MEIPASS", None)
    candidates = (Path(bundled) / "http3" / "curl.exe", CURL) if bundled else (CURL,)
    for exe in candidates:
        if not exe.is_file():
            continue
        try:
            version = subprocess.run(  # noqa: S603 — системный или проверенный встроенный curl
                [str(exe), "-q", "--version"], capture_output=True, timeout=5,
                creationflags=CREATE_NO_WINDOW, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if version.returncode == 0 and any(
            b"HTTP3" in line.split() for line in version.stdout.splitlines()
            if line.startswith(b"Features:")
        ):
            return exe
    return None


def probe_http3(target: Target, timeout: int) -> ProbeResult | None:
    if (exe := http3_curl()) is None:
        return None
    args = ("--http3-only",) if exe == CURL else ("--http3-only", "--ca-native")
    return probe(target, "HTTP/3", args, timeout, executable=exe)


def probe(
    target: Target, protocol: str, args: tuple[str, ...], timeout: int = 5,
    *, executable: Path | None = None,
) -> ProbeResult:
    """Выполняет одну пробу и классифицирует результат."""
    if executable is None and not curl_available():
        raise CurlMissingError(f"не найден {CURL}")
    executable = executable or CURL

    command = [
        str(executable),
        "-q",
        "-I",
        "-s",
        "--show-error",
        "-o",
        "NUL",
        "-w",
        # Время — по часам самого curl: без запуска процесса, который при параллельных
        # пробах занимал больше, чем само соединение.
        "%{http_code} %{time_total}",
        "-m",
        str(timeout),
        "--connect-timeout",
        str(min(2, timeout)),
        *((NO_REVOKE,) if executable == CURL else ()),
        *args,
        target.url,
    ]

    started = time.monotonic()
    try:
        completed = subprocess.run(  # noqa: S603 — фиксированный путь к системному curl
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 5,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        returncode, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired:
        returncode, stdout, stderr = 28, "", "timeout"
    except OSError as error:
        returncode, stdout, stderr = 1, "", str(error)

    elapsed = (time.monotonic() - started) * 1000
    code, measured = _parse_write_out(stdout)
    return ProbeResult(
        target=target.name,
        protocol=protocol,
        outcome=_classify(returncode, stderr),
        http_code=code,
        elapsed_ms=round(measured if measured is not None else elapsed, 1),
        detail=stderr.strip()[:200],
    )


def _parse_write_out(stdout: str) -> tuple[str, float | None]:
    """«200 0.123456» → код ответа и время в миллисекундах."""
    parts = stdout.split()
    code = parts[0] if parts else ""
    try:
        return code, float(parts[1]) * 1000 if len(parts) > 1 else None
    except ValueError:
        return code, None


def check_target(target: Target, timeout: int = 5, ping_timeout_ms: int = 1000) -> TargetResult:
    """Полная проверка одной цели: три протокола плюс пинг — одновременно.

    По очереди у закрытого адреса складывались таймаут HTTP, таймаут TLS и секунда
    пинга. Это разные соединения, друг другу они не мешают, и ждать имеет смысл
    только самое долгое из них.
    """
    protocols = supported_protocols() if target.url else []
    with ThreadPoolExecutor(max_workers=len(protocols) + 1) as pool:
        latency = pool.submit(ping, target.host, ping_timeout_ms) if target.host else None
        pending = [pool.submit(probe, target, name, args, timeout) for name, args in protocols]
        probes = [future.result() for future in pending]
        ping_ms = latency.result() if latency is not None else None
    return TargetResult(target=target, probes=probes, ping_ms=ping_ms)

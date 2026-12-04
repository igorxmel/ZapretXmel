"""Доступ к релизам на GitHub.

Версии сравниваются собственным разбором, потому что Flowseal использует
нестандартную схему вроде `1.9.9d` и `1.9.7b` — буквенный суффикс обозначает
правку поверх номерной версии.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import requests

log = logging.getLogger(__name__)


class DownloadError(Exception):
    """Скачанный файл не тот, которого мы ждали."""


class RateLimitError(requests.RequestException):
    """GitHub отказал по лимиту запросов.

    Лимит без входа — 60 запросов в час на адрес. У провайдера адрес часто один на
    многих абонентов, поэтому упереться в него можно, почти ничего не делая.
    """


CORE_REPO = "Flowseal/zapret-discord-youtube"
TG_PROXY_REPO = "Flowseal/tg-ws-proxy"

API_ROOT = "https://api.github.com"
SITE_ROOT = "https://github.com"
USER_AGENT = "ZapretXmel"
_VERSION_RE = re.compile(
    r"(\d+(?:\.\d+)*)([a-z]*)(?:-([0-9a-z.]+))?",
    re.IGNORECASE,
)

# Ранг обычного релиза и пре-релиза. Разделять их обязательно: по semver
# `1.1.0-rc.1` **младше** `1.1.0`, а буквенный суффикс апстрима (`1.9.9d`) —
# наоборот, правка поверх номерной версии и потому старше.
_RELEASE = 1
_PRERELEASE = 0


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    # SHA-256, посчитанный самим GitHub. Пусто, если он его не отдал.
    digest: str = ""

    @property
    def size_note(self) -> str:
        """Размер для сообщения. Страница релиза его не сообщает, и тогда молчим."""
        return f" ({self.size // 1048576} МБ)" if self.size else ""


@dataclass(frozen=True)
class Release:
    tag: str
    name: str
    body: str
    published_at: str
    # Тестовая сборка. GitHub помечает такие сам и не отдаёт их в
    # `/releases/latest` — поэтому обычный пользователь их не видит.
    prerelease: bool = False
    # Черновик: виден только владельцу репозитория и ставиться не должен.
    draft: bool = False
    assets: list[Asset] = field(default_factory=list)

    @property
    def version(self) -> str:
        return self.tag.lstrip("vV")

    @property
    def label(self) -> str:
        """Версия с датой, если дата известна: страница релиза её не сообщает."""
        date = self.published_date
        return f"{self.version} от {date}" if date else self.version

    @property
    def published_date(self) -> str:
        try:
            return datetime.fromisoformat(self.published_at.replace("Z", "+00:00")).strftime(
                "%d.%m.%Y"
            )
        except ValueError:
            return self.published_at

    def zip_asset(self) -> Asset | None:
        """Основной архив сборки — самый крупный .zip релиза."""
        zips = [asset for asset in self.assets if asset.name.lower().endswith(".zip")]
        return max(zips, key=lambda a: a.size) if zips else None


def parse_version(value: str) -> tuple:
    """Разбирает версию в вид, пригодный для сравнения.

    Суффиксов два вида, и означают они противоположное:

    - буквенный сразу после номера — правка апстрима поверх версии,
      `1.9.9d` **новее** `1.9.9`;
    - через дефис — пре-релиз по semver, `1.1.0-rc.1` **старее** `1.1.0`.

    Второе важно для тестовых сборок: без этого программа считала бы
    `1.1.0-rc.1` и `1.1.0` одной версией, и человек, поставивший тестовую,
    никогда не получил бы обычную.
    """
    match = _VERSION_RE.search(value or "")
    if not match:
        return (), _RELEASE, ""

    numbers = tuple(int(part) for part in match.group(1).split("."))
    letters = (match.group(2) or "").lower()
    pre = (match.group(3) or "").lower()

    if not pre:
        return numbers, _RELEASE, letters

    # `rc.1` -> ('rc', 1): сначала по названию, потом по номеру сборки.
    parts = tuple(int(part) if part.isdigit() else part for part in pre.split("."))
    return numbers, _PRERELEASE, parts


def is_newer(candidate: str, installed: str) -> bool:
    """True, если `candidate` новее установленной версии."""
    if not installed:
        return True
    left, right = parse_version(candidate), parse_version(installed)
    if not left[0]:
        return False
    return left > right


def _api_get(url: str, timeout: int, params: dict | None = None) -> requests.Response:
    response = requests.get(
        url,
        params=params,
        timeout=timeout,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    if _rate_limited(response):
        raise RateLimitError(_rate_limit_message(response))
    response.raise_for_status()
    return response


def _rate_limited(response: requests.Response) -> bool:
    if response.status_code not in (403, 429):
        return False
    return response.headers.get("X-RateLimit-Remaining") == "0" or (
        "rate limit" in response.text.lower()
    )


def _rate_limit_message(response: requests.Response) -> str:
    message = "GitHub временно ограничил запросы с вашего адреса"
    reset = response.headers.get("X-RateLimit-Reset", "")
    if reset.isdigit():
        message += f". Попробуйте после {datetime.fromtimestamp(int(reset)):%H:%M}"
    return (
        f"{message}. Обычно адрес делят несколько абонентов провайдера, "
        "и программа тут ни при чём."
    )


def _latest_from_site(repo: str, timeout: int) -> Release:
    """Последний релиз со страниц сайта: у них нет лимита на запросы к API.

    Описания, даты и хешей здесь нет. Файлы те же и по HTTPS, а программа дополнительно
    сверяет скачанную сборку с её файлом `.sha256`.
    """
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(
        f"{SITE_ROOT}/{repo}/releases/latest",
        timeout=timeout,
        headers=headers,
        allow_redirects=False,
    )
    found = re.search(r"/releases/tag/([^/?#]+)$", response.headers.get("Location", ""))
    if found is None:
        raise LookupError(f"у {repo} страница релиза не назвала версию")
    tag = found.group(1)

    page = requests.get(
        f"{SITE_ROOT}/{repo}/releases/expanded_assets/{tag}", timeout=timeout, headers=headers
    )
    page.raise_for_status()
    return Release(
        tag=unquote(tag),
        name=unquote(tag),
        body="",
        published_at="",
        assets=_assets_from_page(page.text, repo, tag),
    )


def _assets_from_page(html: str, repo: str, tag: str) -> list[Asset]:
    prefix = f"/{repo}/releases/download/{tag}/"
    links = re.findall(rf'href="({re.escape(prefix)}[^"]+)"', html)
    if not links:
        raise LookupError(f"у {repo} на странице релиза нет файлов")
    return [
        Asset(name=unquote(link.removeprefix(prefix)), url=f"{SITE_ROOT}{link}", size=0)
        for link in dict.fromkeys(links)
    ]


def latest_release(repo: str = CORE_REPO, timeout: int = 20, testing: bool = False) -> Release:
    """Последний релиз. `testing` — считать и тестовые сборки тоже.

    Упёрлись в лимит API — берём с сайта. Иначе человек не мог бы ни проверить, ни
    поставить обновление, пока лимит не сбросится. Тестовых сборок там нет, но это
    лучше, чем никакого ответа. Сайт тоже не ответил — честно сообщаем про лимит.
    """
    try:
        return _latest_from_api(repo, timeout, testing)
    except RateLimitError as limit:
        log.info("Лимит GitHub API, смотрю релиз %s на сайте", repo)
        try:
            return _latest_from_site(repo, timeout)
        except (requests.RequestException, LookupError):
            log.info("Сайт GitHub тоже не ответил", exc_info=True)
            raise limit from None


def _latest_from_api(repo: str, timeout: int, testing: bool) -> Release:
    """Обычный путь — `/releases/latest`, и это не просто «первый из списка»:
    GitHub отдаёт там последний **не**тестовый и неподготовительный релиз.
    Поэтому пометка pre-release сама по себе прячет сборку от всех, кто не
    просил тестовые.
    """
    if not testing:
        response = _api_get(f"{API_ROOT}/repos/{repo}/releases/latest", timeout)
        return _to_release(response.json())

    # В списке релизы идут от новых к старым, но «новее» здесь определяем
    # сами: даты публикации недостаточно — релиз могли выпустить задним
    # числом или поправить описание старого.
    releases = [item for item in list_releases(repo, timeout=timeout) if not item.draft]
    if not releases:
        raise LookupError(f"у {repo} нет ни одного релиза")

    return max(releases, key=lambda item: parse_version(item.version))


def list_releases(repo: str = CORE_REPO, limit: int = 10, timeout: int = 20) -> list[Release]:
    response = _api_get(f"{API_ROOT}/repos/{repo}/releases", timeout, {"per_page": limit})
    return [_to_release(item) for item in response.json()]


def repo_stars(repo: str, timeout: int = 10) -> int | None:
    """Число звёзд репозитория. None — узнать не удалось, и это не повод для ошибки."""
    try:
        return int(_api_get(f"{API_ROOT}/repos/{repo}", timeout).json()["stargazers_count"])
    except (requests.RequestException, KeyError, TypeError, ValueError):
        log.info("Не удалось узнать число звёзд %s", repo, exc_info=True)
        return None


def _to_release(data: dict) -> Release:
    return Release(
        tag=data.get("tag_name", ""),
        name=data.get("name", ""),
        body=data.get("body", ""),
        published_at=data.get("published_at", ""),
        prerelease=bool(data.get("prerelease", False)),
        draft=bool(data.get("draft", False)),
        assets=[
            Asset(
                name=item.get("name", ""),
                url=item.get("browser_download_url", ""),
                size=int(item.get("size", 0)),
                # Приходит в виде «sha256:abc…» — держим только само значение.
                digest=str(item.get("digest", "")).removeprefix("sha256:"),
            )
            for item in data.get("assets", [])
        ],
    )


def fetch_text(asset: Asset, timeout: int = 20) -> str:
    """Читает маленький файл релиза целиком — например, файл с хешем."""
    response = requests.get(asset.url, timeout=timeout, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    return response.text


# Сколько раз пробовать и сколько ждать перед повтором. GitHub отдаёт файлы релизов
# с отдельного хоста, и соединение с ним время от времени рвётся прямо на
# рукопожатии — со второй попытки обычно проходит.
ATTEMPTS = 4
RETRY_PAUSES = (2, 5, 10)

# Обрывы, после которых есть смысл повторить. Ответ сервера с ошибкой (404 и т. п.)
# сюда не входит: от повтора он не изменится.
_TRANSIENT = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


def describe(error: BaseException) -> str:
    """Причина сбоя сети словами, а не кортежем из urllib3."""
    if isinstance(error, requests.exceptions.Timeout):
        return "GitHub слишком долго не отвечал"
    if isinstance(error, requests.exceptions.ConnectionError | ConnectionError):
        return "соединение с GitHub оборвалось"
    if isinstance(error, requests.exceptions.ChunkedEncodingError):
        return "загрузка с GitHub оборвалась на середине"
    if isinstance(error, requests.exceptions.HTTPError) and error.response is not None:
        return f"GitHub ответил ошибкой {error.response.status_code}"
    return str(error)


def download(
    asset: Asset,
    destination: Path,
    progress: Callable[[int, int], None] | None = None,
    timeout: int = 60,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Скачивает файл и возвращает его SHA-256.

    Загрузка идёт во временный файл и переименовывается только после успеха,
    чтобы прерванная закачка не осталась под видом готового архива. Оборвалась —
    пробуем ещё раз и продолжаем с того места, где остановились.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    partial.unlink(missing_ok=True)

    for attempt in range(ATTEMPTS):
        try:
            _fetch(asset, partial, progress, timeout)
            break
        except _TRANSIENT as error:
            if attempt == ATTEMPTS - 1:
                partial.unlink(missing_ok=True)
                raise
            pause = RETRY_PAUSES[min(attempt, len(RETRY_PAUSES) - 1)]
            log.warning(
                "%s: %s, попытка %d из %d, повтор через %d с",
                asset.name, describe(error), attempt + 1, ATTEMPTS, pause,
            )
            sleep(pause)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    # Хеш считаем по готовому файлу: после докачки часть байтов пришла в прошлый раз.
    actual = file_sha256(partial)

    # Хеш считает сам GitHub, и сверить скачанное с ним дешевле всего здесь:
    # через эту функцию проходят и ядро, и прокси, и сама программа, а любой
    # из этих файлов мы потом запускаем с правами администратора.
    if asset.digest and actual.lower() != asset.digest.lower():
        partial.unlink(missing_ok=True)
        raise DownloadError(
            f"{asset.name}: скачанный файл не совпал с хешем из релиза — "
            "загрузка оборвалась или файл подменили по дороге"
        )

    size = partial.stat().st_size
    partial.replace(destination)
    log.info("Скачано %s (%d байт)", destination.name, size)
    return actual


def _fetch(
    asset: Asset,
    partial: Path,
    progress: Callable[[int, int], None] | None,
    timeout: int,
) -> None:
    """Одна попытка: качает в `partial`, продолжая уже скачанное, если сервер умеет."""
    have = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": USER_AGENT}
    if have:
        headers["Range"] = f"bytes={have}-"

    with requests.get(asset.url, stream=True, timeout=timeout, headers=headers) as response:
        response.raise_for_status()
        resumed = have and getattr(response, "status_code", 200) == 206
        if not resumed:
            have = 0
        length = int(response.headers.get("Content-Length", 0) or 0)
        total = have + length if length else asset.size or 0
        downloaded = have

        with partial.open("ab" if resumed else "wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                if progress:
                    progress(downloaded, total)

def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

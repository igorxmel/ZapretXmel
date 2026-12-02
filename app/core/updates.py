"""Что устарело: программа, ядро zapret, прокси для Telegram.

Три разных источника с тремя разными правилами сравнения версий собираются
здесь в один список — иначе человек узнаёт об обновлении, только если сам
догадается нажать кнопку в нужном разделе.

Ни одна неудача не считается ошибкой: GitHub может не ответить, а у части
провайдеров он и вовсе недоступен без обхода. Молчание в таком случае лучше
ругани — проверка не то, ради чего запускают программу.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from app.core import coreinfo, telegram
from app.core.updater import github, selfupdate

log = logging.getLogger(__name__)

# Куда вести человека, который захочет обновиться.
APP = "программа"
CORE = "ядро zapret"
PROXY = "прокси для Telegram"

# Что хранится в настройках. Подписи выше читает человек, и их можно менять;
# от этих значений зависит уже сохранённый выбор.
SOURCE_APP = "app"
SOURCE_CORE = "core"
SOURCE_PROXY = "proxy"
_SOURCES = {APP: SOURCE_APP, CORE: SOURCE_CORE, PROXY: SOURCE_PROXY}
ALL_SOURCES = (SOURCE_APP, SOURCE_CORE, SOURCE_PROXY)

# Порядок автообновления. Программа последней: после неё может понадобиться
# перезапуск, и всё остальное к этому времени должно уже стоять.
_AUTO_ORDER = (PROXY, CORE, APP)


@dataclass(frozen=True)
class Available:
    """Найденное обновление."""

    what: str
    current: str
    latest: str
    section: str
    # Тот самый релиз, который мы уже спросили у GitHub. Нужен экрану
    # обновлений: без него он ничего не знает о находке и заставляет нажать
    # «Проверить» второй раз, хотя ответ получен минуту назад.
    release: github.Release | None = None

    @property
    def source(self) -> str:
        return _SOURCES.get(self.what, "")

    @property
    def label(self) -> str:
        current = self.current or "не установлено"
        return f"{self.what}: {current} → {self.latest}"


def check_app(testing: bool = False) -> Available | None:
    if not selfupdate.is_frozen():
        return None

    release = selfupdate.check(testing=testing)
    if release is None:
        return None
    return Available(APP, selfupdate.current_version(), release.version, "updates", release)


def check_core() -> Available | None:
    info = coreinfo.describe()
    if not info.present:
        return None

    release = github.latest_release(github.CORE_REPO)
    if not github.is_newer(release.version, info.version):
        return None
    return Available(CORE, info.version, release.version, "updates", release)


def check_proxy() -> Available | None:
    if not telegram.is_installed():
        return None

    installed = telegram.installed_version()
    release = telegram.latest_release()

    # Прокси, поставленный до того, как мы стали запоминать версию, считаем
    # актуальным: предлагать обновление «с неизвестной на свежую» каждый раз
    # хуже, чем не предложить его один раз.
    if not installed or not github.is_newer(release.version, installed):
        return None
    return Available(PROXY, installed, release.version, "telegram", release)


def check_all(testing: bool = False) -> list[Available]:
    """Проверяет все три источника. Недоступный источник просто пропускается.

    Тестовые сборки есть только у самой программы: ядро и прокси — чужие
    релизы, и помечать их не нам.
    """
    found: list[Available] = []

    for probe in (lambda: check_app(testing), check_core, check_proxy):
        try:
            available = probe()
        except Exception:  # noqa: BLE001 — недоступный GitHub не повод шуметь
            log.info("Проверка обновлений не удалась", exc_info=True)
            continue

        if available is not None:
            found.append(available)

    if found:
        log.info("Доступны обновления: %s", ", ".join(item.label for item in found))
    return found


def news(found: list[Available], known: list[Available]) -> list[Available]:
    """Находки, о которых прошлая проверка не знала.

    Перепроверка после установки находит то же, что и раньше, минус
    поставленное. Сообщать об этом заново незачем: человек только что был в
    разделе обновлений и видел всё сам.
    """
    seen = {(item.what, item.latest) for item in known}
    return [item for item in found if (item.what, item.latest) not in seen]


def without_ignored(found: list[Available], ignored: Sequence[str]) -> list[Available]:
    """То, о чём человек не просил молчать.

    Отмеченное галочкой пропадает только из напоминаний. В разделе обновлений
    новая версия видна по-прежнему: человек отказался от напоминаний, а не от
    возможности обновиться, когда сам решит.
    """
    return [item for item in found if item.source not in ignored]


def everything_ignored(ignored: Sequence[str]) -> bool:
    """Правда, если напоминать не надо ни о чём: тогда и спрашивать GitHub незачем."""
    return all(source in ignored for source in ALL_SOURCES)


def auto_candidates(
    found: list[Available], ignored: Sequence[str], skip: set[tuple[str, str]]
) -> list[Available]:
    """Что поставить самим, по порядку.

    Отмеченное «Не напоминать» не ставится: так можно держать старое ядро и
    обновлять сами только прокси. Тестовые сборки не ставятся никогда — это то,
    на что соглашаются осознанно, по одной. Программа ставится, только если
    скачанное есть с чем сверить (`selfupdate.can_verify`): без этого
    недокачанный .exe встал бы на место рабочего без единого нажатия, и
    заметить это было бы некому.

    `skip` — пары «что, версия», уже поставленные или не вставшие за этот запуск:
    повторять неудачу каждые два часа незачем.
    """
    chosen = []
    for item in without_ignored(found, ignored):
        if item.release is None or (item.what, item.latest) in skip:
            continue
        if item.release.prerelease:
            continue
        if item.what == APP and not selfupdate.can_verify(item.release):
            continue
        chosen.append(item)
    return sorted(chosen, key=lambda item: _AUTO_ORDER.index(item.what))


def summary(found: list[Available]) -> str:
    """Короткая строка для уведомления."""
    if not found:
        return ""
    if len(found) == 1:
        item = found[0]
        return f"Доступна новая версия: {item.what} {item.latest}"
    return "Доступны обновления: " + ", ".join(f"{item.what} {item.latest}" for item in found)

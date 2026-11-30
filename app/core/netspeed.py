"""Есть ли у компьютера связь с сетью.

Нужно на главном экране по одной причине: когда интернет лежит, виноватой
назначают программу — она ведь «что-то делает с сетью». Строка рядом с
состоянием обхода снимает этот вопрос раньше, чем он возникнет.

Скорости здесь нет намеренно. Счётчики интерфейсов складываются по всем
адаптерам сразу, и с включённым VPN один и тот же трафик считался дважды:
на физическом адаптере и на туннеле. Цифра расходилась с диспетчером задач
и вводила в заблуждение, а точные значения всё равно смотрят там.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from typing import Literal

import psutil

from app.core.nettools import PING_TARGETS
from app.core.probe import icmp

log = logging.getLogger(__name__)

# Виртуальные адаптеры подняты всегда и о связи с внешним миром не говорят
# ничего: петлевой есть и без сети, а туннель VPN живёт, даже когда кабель
# выдернут. Опознаём по имени — других признаков Windows не даёт.
VIRTUAL_HINTS = ("loopback", "lo", "pseudo", "wan miniport", "teredo", "isatap")


def online() -> bool:
    """Поднят ли хоть один настоящий сетевой интерфейс.

    Это ответ на вопрос «подключён ли компьютер», а не «работает ли
    интернет»: второе проверяют пробы по сервисам, и гонять их каждые
    несколько секунд ради строки на экране незачем.
    """
    try:
        stats = psutil.net_if_stats()
    except Exception:  # noqa: BLE001 — счётчики не повод падать
        log.debug("Состояние адаптеров недоступно", exc_info=True)
        return True

    return any(
        state.isup and not _virtual(name) for name, state in stats.items()
    )


def _virtual(name: str) -> bool:
    low = name.lower()
    return any(hint in low for hint in VIRTUAL_HINTS)


Quality = Literal["unknown", "responding", "unstable", "no_reply"]


def assess(samples: list[list[float | None]]) -> Quality:
    """Оценивает повторные пробы. Один проблемный узел даёт мало сведений о сети."""
    responding = unstable = 0
    for series in samples:
        replies = [value for value in series if value is not None]
        if not replies:
            continue
        responding += 1
        if len(replies) != len(series) or (
            max(replies) - min(replies) >= 120 and max(replies) >= 3 * min(replies)
        ):
            unstable += 1
    if unstable >= 2:
        return "unstable"
    if responding > unstable:
        return "responding"
    return "unknown" if responding else "no_reply"


def probe_quality() -> Quality:
    """Три пробы на узел, узлы проверяются одновременно."""
    if not online():
        return "unknown"

    def sample(target: str) -> list[float | None]:
        values = [icmp.ping(target, timeout_ms=650)]
        for _ in range(2):
            sleep(0.18)
            values.append(icmp.ping(target, timeout_ms=650))
        return values

    with ThreadPoolExecutor(max_workers=len(PING_TARGETS)) as pool:
        return assess(list(pool.map(sample, PING_TARGETS)))


def label(quality: Quality = "unknown") -> str:
    if not online():
        return "сети нет"
    return {
        "unknown": "есть подключение",
        "responding": "узлы отвечают",
        "unstable": "связь нестабильна",
        "no_reply": "адаптер подключён, ответов нет",
    }[quality]

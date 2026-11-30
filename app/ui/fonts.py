"""Шрифт интерфейса: как в Windows, один из встроенных или любой установленный.

Встроенные лежат в `assets/fonts` (лицензия OFL — их можно класть в программу) и
подключаются только к ней самой, в систему ничего не ставится. Свой шрифт
задаётся названием: человек вписывает то, что у него уже установлено.

Шрифт меняется на лету: таблица стилей собирается из `FONTS["ui"]`, и после
подмены её достаточно пересобрать.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PyQt6.QtGui import QFont, QFontDatabase, QFontMetricsF

from app.core import paths
from app.ui.theme.tokens import FONTS

log = logging.getLogger(__name__)

SYSTEM = "Segoe UI"
# Запасные — на случай, если в выбранном нет какого-то знака: Qt берёт его отсюда.
_FALLBACK = "Segoe UI, Segoe UI Variable Text, sans-serif"
_DEFAULT_STACK = FONTS["ui"]

_bundled: list[str] = []


@dataclass(frozen=True)
class Support:
    """Что умеет шрифт: найден ли он и есть ли в нём русские и латинские буквы."""

    family: str
    found: bool
    cyrillic: bool = False
    latin: bool = False
    problem: str = ""

    def describe(self) -> str:
        if not self.found:
            return (
                f"Шрифт «{self.family}» не найден. Проверьте название — оно должно "
                "совпадать с тем, что видно в «Параметры → Шрифты»."
            )
        if self.problem:
            return self.problem
        if self.cyrillic and self.latin:
            return "Есть и русские, и латинские буквы."
        if self.latin:
            return "Только латиница: русский текст покажется запасным шрифтом."
        if self.cyrillic:
            return "Только кириллица: латинские буквы покажутся запасным шрифтом."
        return (
            "Это шрифт значков, а не букв: вместо латиницы в нём картинки, и интерфейс "
            "стал бы нечитаемым. Не применяю."
        )

    @property
    def usable(self) -> bool:
        """Можно ставить шрифтом интерфейса: есть хотя бы один из двух алфавитов."""
        return self.found and not self.problem and (self.cyrillic or self.latin)

    @property
    def complete(self) -> bool:
        return self.usable and self.cyrillic and self.latin


def load_bundled() -> list[str]:
    """Подключает встроенные шрифты. Возвращает их семейства — для списка выбора."""
    if _bundled:
        return list(_bundled)
    folder = paths.assets_dir() / "fonts"
    for path in sorted(folder.glob("*.ttf")) if folder.is_dir() else []:
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id < 0:
            log.warning("Шрифт %s не подключился", path.name)
            continue
        for family in QFontDatabase.applicationFontFamilies(font_id):
            if family not in _bundled:
                _bundled.append(family)
    return list(_bundled)


def bundled() -> list[str]:
    return list(_bundled)


def find(name: str) -> str:
    """Точное имя семейства по названию без учёта регистра. Пусто — нет такого."""
    wanted = name.strip().casefold()
    if not wanted:
        return ""
    return next((f for f in QFontDatabase.families() if f.casefold() == wanted), "")


def layout_problem(family: str, cyrillic: bool, latin: bool) -> str:
    """Проверяет обычное и полужирное начертания на типичных подписях."""
    if any(mark in family for mark in ('"', "\\", "\r", "\n")):
        return "Название этого шрифта нельзя применить к интерфейсу."
    samples = []
    if latin:
        samples.append("ZapretXmel 0123456789 Settings")
    if cyrillic:
        samples.append("Стратегии и состояние сети")
    if not samples:
        return ""
    for weight in (QFont.Weight.Normal, QFont.Weight.DemiBold):
        font = QFont(family)
        fallback = QFont(SYSTEM)
        for choice in (font, fallback):
            choice.setPixelSize(14)
            choice.setWeight(weight)
        measured, normal = QFontMetricsF(font), QFontMetricsF(fallback)
        if not 0.5 * normal.height() <= measured.height() <= 1.4 * normal.height():
            return "Высота строк этого шрифта может обрезать текст в кнопках и полях."
        for text in samples:
            width = measured.horizontalAdvance(text)
            reference = normal.horizontalAdvance(text)
            if not 0.4 * reference <= width <= 1.55 * reference:
                return "Ширина этого шрифта не подходит для подписей и полей интерфейса."
    return ""


def support(name: str) -> Support:
    family = find(name)
    if not family:
        return Support(name.strip(), False)
    systems = QFontDatabase.writingSystems(family)
    cyrillic = QFontDatabase.WritingSystem.Cyrillic in systems
    latin = QFontDatabase.WritingSystem.Latin in systems
    return Support(family, True, cyrillic, latin, layout_problem(family, cyrillic, latin))


def apply(name: str) -> str:
    """Делает шрифт шрифтом интерфейса. Пусто или не найден — как в Windows.

    Возвращает применённое семейство. Таблицу стилей пересобирает вызывающий.
    """
    found = support(name) if name else None
    family = found.family if found is not None and found.usable else ""
    if name and not family:
        # Настройки могли поправить руками, а шрифт — удалить из системы.
        log.warning("Шрифт «%s» не прошёл проверку, остаётся системный", name)
    FONTS["ui"] = f'"{family}", {_FALLBACK}' if family else _DEFAULT_STACK
    return family or SYSTEM

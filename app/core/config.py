"""Настройки приложения.

Храним только то, что принадлежит интерфейсу. Состояние, которое читает и
пишет сам апстрим (игровой фильтр, режим ipset, флаг автопроверки обновлений),
живёт в файлах сборки — иначе `service.bat` и наш GUI разошлись бы в показаниях.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

from app.core import paths, ui_packages

log = logging.getLogger(__name__)

RunMode = Literal["service", "process"]


@dataclass
class AiSettings:
    """Настройки слоя ИИ-диагностики. Ключи здесь не хранятся — только в DPAPI."""

    provider: str = "none"
    model: str = ""
    sanitize: bool = True


@dataclass
class Settings:
    first_run_done: bool = False
    # Версия, про которую уже показали «что нового».
    last_seen_version: str = ""
    run_mode: RunMode = "service"
    selected_strategy: str = ""
    # Стратегии, помеченные звёздочкой: они поднимаются в начало списка и
    # попадают в меню трея для быстрого переключения.
    favorites: list[str] = field(default_factory=list)
    # Включать обход сразу при запуске приложения. Нужно в режиме обычного
    # процесса: служба и так стартует вместе с Windows.
    start_bypass_on_launch: bool = False
    # То же для прокси Telegram: он живёт дочерним процессом и сам по
    # себе с Windows не стартует.
    start_proxy_on_launch: bool = False
    # Согласие на ручное включение AI DNS из «Обзора».
    ai_dns_confirmed: bool = False
    autostart_with_windows: bool = False
    start_minimized: bool = False
    # Пусто — стандартное окно, github:<id> — пользовательская оболочка.
    desktop_shell: str = ""
    community_shells: list[str] = field(default_factory=list)
    # Мини-окно: только главные кнопки, выбор стратегии и проверка.
    compact_mode: bool = False
    minimize_to_tray: bool = True
    # Ставить обход на паузу, пока трафик идёт через VPN (см. `vpnpause`).
    pause_for_vpn: bool = False
    # Какой VPN ждать: пусто — любой, «adapter:имя» или «app:путь к .exe».
    vpn_target: str = ""
    # Туннель, из-за которого обход сейчас на паузе. Хранится в настройках, а
    # не в памяти: в режиме службы пауза снимает службу, и после перезапуска
    # программы иначе некому было бы вернуть обход, когда VPN выключат.
    vpn_paused: str = ""
    # Источники, о которых напоминать не надо: «app», «core», «proxy». Когда
    # отмечены все три, фоновая проверка не ходит на GitHub вовсе.
    ignored_updates: list[str] = field(default_factory=list)
    # Ставить найденные обновления самим, без нажатия. Включается только с
    # отдельного согласия: человек больше не видит, что именно поставилось.
    auto_update: bool = False
    # Анимации в интерфейсе. Короткие и служебные, но на слабой машине или
    # через удалённый рабочий стол любое движение лишнее.
    animations: bool = True
    # Оформление по частям (app/ui/polish.py): вид карточек — flat, outline, raised
    # или gradient; плавная смена разделов и окон; уведомления поверх окна.
    card_style: str = "raised"
    # Шрифт интерфейса по названию семейства (app/ui/fonts.py). Пусто — как в Windows.
    ui_font: str = ""
    smooth_pages: bool = True
    floating_toasts: bool = True
    # Получать тестовые сборки. GitHub не отдаёт их в «последнем релизе»,
    # поэтому без этой галочки их никто не увидит.
    testing_builds: bool = False
    # Масштаб интерфейса поверх системного. 0 — не вмешиваться.
    # Нужен на ноутбуках: при системных 125% окно получалось больше
    # рабочего стола.
    ui_scale: float = 0.0
    # Оформление: «dark», «light» или «system». По умолчанию спрашиваем
    # Windows: человек уже выбрал там светлое или тёмное, и навязывать своё
    # вопреки этому выбору значит заставить его лезть в настройки сразу
    # после установки.
    theme: str = "system"
    # Оформление значка в трее: «classic» — полный логотип, «modern» — упрощённый
    # и крупнее; кружки состояния и отметки у обоих одни. По умолчанию классика: значок должен
    # совпадать с тем, что человек видит на панели задач, пока он сам не
    # решил иначе.
    tray_style: str = "classic"
    # Сторож: раз в несколько минут проверяет, работает ли обход, и говорит,
    # если что-то отвалилось. Переключать стратегию сам не станет, пока его
    # об этом не попросят.
    watch_enabled: bool = True
    watch_interval_minutes: int = 15
    watch_autoswitch: bool = False
    probe_timeout: int = 5
    # Подбор: остановиться на первой стратегии, где работает всё. По умолчанию — полный
    # прогон: только он показывает таблицу по всем стратегиям.
    autopick_stop_early: bool = False
    probe_parallel: int = 8
    ai: AiSettings = field(default_factory=AiSettings)

    @classmethod
    def load(cls) -> Settings:
        path = paths.config_file()
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning("Не удалось прочитать %s, беру настройки по умолчанию", path)
            return cls()
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Settings:
        """Собирает настройки, игнорируя незнакомые и отсутствующие ключи."""
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in known}
        # Прежняя галочка «Сообщать о новых версиях» выключала проверку целиком.
        # Её место заняли «Не напоминать» у каждого источника: выключенная
        # галочка становится всеми тремя отметками, и программа по-прежнему
        # не ходит на GitHub без спроса.
        if raw.get("notify_updates") is False:
            data["ignored_updates"] = sorted(
                {*data.get("ignored_updates", []), "app", "core", "proxy"}
            )
        # Прежняя общая галочка «Объёмное оформление» (0.4.11–0.5.0). Кто её снял,
        # хотел прежний вид целиком — снимаем все три части. Кто оставил, тот видел
        # градиент: пусть он и остаётся, пока сам не сменит.
        if "polish" in raw and "card_style" not in raw:
            if raw["polish"] is False:
                data.update(card_style="flat", smooth_pages=False, floating_toasts=False)
            else:
                data["card_style"] = "gradient"
        shell = data.get("desktop_shell", "")
        if not (
            isinstance(shell, str) and shell.startswith("github:")
            and shell[7:] != ui_packages.DEMO_PACKAGE_ID
            and ui_packages.PACKAGE_ID.fullmatch(shell[7:])
        ):
            data.pop("desktop_shell", None)
        raw_library = data.get("community_shells")
        library = [
            name for name in raw_library
            if isinstance(name, str) and name != ui_packages.DEMO_PACKAGE_ID
            and ui_packages.PACKAGE_ID.fullmatch(name)
        ] if isinstance(raw_library, list) else []
        saved = data.get("desktop_shell", "")
        if saved:
            library.append(saved[7:])
        data["community_shells"] = list(dict.fromkeys(library))
        ai_raw = data.pop("ai", {})
        settings = cls(**data)
        if isinstance(ai_raw, dict):
            ai_known = {f.name for f in fields(AiSettings)}
            settings.ai = AiSettings(**{k: v for k, v in ai_raw.items() if k in ai_known})
        return settings

    def save(self) -> None:
        paths.ensure_dirs()
        path = paths.config_file()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

"""Связующее звено между интерфейсом и логикой.

Экраны не управляют обходом напрямую — они просят об этом контроллер и слушают
его сигналы. Благодаря этому состояние «включено/выключено» всегда одно на всё
приложение: дашборд, список стратегий и значок в трее не могут разойтись.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from app.core import (
    batfile,
    coreinfo,
    coverage,
    foreign,
    netspeed,
    paths,
    processes,
    repair,
    service,
    stability,
    status_client,
    strategies,
    telegram,
    vpnpause,
    watch,
    winws,
)
from app.core.batfile import StrategySpec
from app.core.config import Settings
from app.core.diagnostics import vpn
from app.core.telegram import TelegramProxy
from app.core.winws import WinwsProcess
from app.ui.update_service import UpdateService
from app.ui.workers import Task

log = logging.getLogger(__name__)

POLL_INTERVAL_MS = 3000
NETWORK_INTERVAL_MS = 30_000


@dataclass
class Status:
    """Снимок состояния обхода для интерфейса."""

    core_present: bool = False
    core_version: str = ""
    strategy_count: int = 0

    service_state: str = "not_installed"
    service_strategy: str = ""
    winws_count: int = 0
    run_mode: str = "service"
    active_strategy: str = ""
    selected_strategy: str = ""
    active_vpn: str = ""
    # Туннель, из-за которого обход на паузе (`vpnpause`), или пусто.
    vpn_paused: str = ""
    # VPN, из-за которого пауза нужна прямо сейчас: выбранный адаптер или
    # программа, а без выбора — тот же `active_vpn`.
    vpn_trigger: str = ""
    # Папка другой установки zapret, если она есть: служба у неё и у нас одна
    # и та же, и без этого состояние на экране относилось бы к ней молча.
    foreign_install: str = ""
    active_profiles: tuple[str, ...] = ()
    # Что сделать с профилем приложения по итогам опроса: («start»|«stop», имя).
    profile_action: tuple[str, str] = ("", "")
    telegram_installed: bool = False
    telegram_running: bool = False
    telegram_version: str = ""
    # Подключился ли к прокси клиент. Поднять его мало — прокси ещё нужно
    # прописать в самом Telegram, и об этом забывают.
    telegram_connected: bool = False
    # Telegram стучится в прокси, а до серверов не доходит ничего: ни напрямую, ни
    # через Cloudflare. Считается по строке статистики в журнале прокси.
    telegram_stuck: bool = False
    network_label: str = ""
    network_quality: netspeed.Quality = "unknown"
    log_tail: list[str] = field(default_factory=list)
    youtube_ws_mode: str = ""
    youtube_ws_modes: tuple[str, ...] = ()
    service_via_helper: bool = False

    @property
    def is_active(self) -> bool:
        return self.winws_count > 0

    @property
    def state_label(self) -> str:
        if not self.core_present:
            return "ядро не установлено"
        if not self.is_active:
            if self.vpn_paused:
                return "обход на паузе: работает VPN"
            return "обход выключен"
        if self.run_mode == "service":
            return "обход работает как служба"
        return "обход работает как процесс"


class Controller(QObject):
    """Единая точка управления обходом."""

    managed_service = False

    status_changed = pyqtSignal(object)
    busy_changed = pyqtSignal(bool)
    # Занятость прокси — отдельным сигналом: общий помечал занятой кнопку
    # обхода, и та гасла пунктиром, пока включается Telegram.
    telegram_busy = pyqtSignal(bool)
    error = pyqtSignal(str)
    message = pyqtSignal(str)
    log_line = pyqtSignal(str)
    # Путь к чужой установке, которую затронет включение обхода. Решение за
    # человеком, поэтому контроллер только сообщает, а спрашивает интерфейс.
    foreign_conflict = pyqtSignal(str)
    # Сообщение сторожа и признак того, что он сам переключил стратегию.
    watch_alert = pyqtSignal(str, bool)
    # Проверка сторожа прошла целиком. В окне об этом не говорят — «всё
    # работает» не новость, — но снять прежнюю тревогу больше нечему.
    watch_calm = pyqtSignal()
    # Результат любой быстрой проверки — своей или сторожевой.
    check_done = pyqtSignal(object)
    # Другая стратегия держится заметно лучше включённой: подсказка, а не переключение.
    advice = pyqtSignal(str)

    def __init__(self, settings: Settings, parent: QObject | None = None):
        super().__init__(parent)
        self.settings = settings
        self.update_service = UpdateService(self)
        self.status = Status()
        self._process: WinwsProcess | None = None
        # Профиль приложения поднимается отдельным экземпляром winws: так
        # основная стратегия остаётся нетронутой, а сломанный профиль
        # выключается одной кнопкой.
        # Профилей может работать несколько сразу: каждый — свой экземпляр
        # winws со своим фильтром, а к WinDivert их цепляется сколько
        # угодно. Раньше здесь была одна пара «процесс и имя», и второй
        # профиль молча гасил первый.
        self._profiles: dict[str, WinwsProcess] = {}
        self._busy = False

        # Прокси для Telegram живёт столько же, сколько приложение: иначе он
        # останавливался бы при каждом переключении экрана.
        self.telegram = TelegramProxy()

        self._core_switch_task: Task | None = None
        self._poll_task: Task | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self.poll)
        self._network_quality: netspeed.Quality = "unknown"
        self._network_task: Task | None = None
        self._network_timer = QTimer(self)
        self._network_timer.timeout.connect(self._check_network)

        # Сторож: своя задача и свой таймер. Проверка ходит в сеть и длится
        # секунды, поэтому опрос состояния её ждать не должен.
        self._watch_worker = None
        self._watch_tried: list[str] = []
        # Что не прошло в прошлый раз, и о чём уже сказано (см. `_watch_result`).
        self._watch_suspects: list[str] = []
        self._watch_reported: list[str] = []
        self._watch_rechecking = False
        # Не прошла ли прошлая проверка сторожа: в журнал идёт только провал, повторившийся дважды.
        self._watch_last_failed = False
        # О какой паре «включённая → лучше» уже сказано: совет повторять незачем.
        self._advised: set[tuple[str, str]] = set()
        # Профиль поднимается и гасится не сам по себе, а по итогам опроса,
        # и действие не должно запускать само себя заново.
        self._profile_busy = False
        self._profile_failed = ""
        # Профиль, который человек выключил руками. Поднимать его обратно
        # нельзя до перезапуска приложения, иначе выключить его вообще
        # невозможно: следующая же проверка видит игру и включает снова.
        self._profile_declined = ""
        self._telegram_task: Task | None = None
        # Идёт подбор на своём экране: починке и сторожу мешать ему нельзя.
        self.picking = False
        self._repair: object | None = None
        self.last_check: object | None = None
        self.last_check_at: datetime | None = None
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self.watch_now)
        # Пауза на время VPN: что видели на прошлых опросах, и не идёт ли
        # сейчас само переключение — `stop` и `start` публикуют состояние,
        # и публикация привела бы сюда же.
        self._vpn = vpnpause.Tracker()
        self._vpn_switching = False

    @property
    def repair(self):
        """Кнопка «Почини». Создаётся при первом обращении: она тянет за собой экранные потоки."""
        if self._repair is None:
            from app.ui.repair import RepairFlow

            self._repair = RepairFlow(self)
        return self._repair

    def start_polling(self) -> None:
        self.poll()
        self._timer.start()
        self._check_network()
        self._network_timer.start(NETWORK_INTERVAL_MS)
        self.restart_watch()

    def stop_polling(self) -> None:
        self._timer.stop()
        self._watch_timer.stop()
        self._network_timer.stop()
        if self._network_task is not None and self._network_task.isRunning():
            self._network_task.wait(3000)
        if self._poll_task is not None and self._poll_task.isRunning():
            self._poll_task.wait(3000)

    def _check_network(self) -> None:
        if self._network_task is not None and self._network_task.isRunning():
            return
        task = Task(netspeed.probe_quality)
        task.done.connect(self._set_network_quality)
        self._network_task = task
        task.start()

    def _set_network_quality(self, quality: netspeed.Quality) -> None:
        self._network_quality = quality

    # --- сторож ---------------------------------------------------------

    def restart_watch(self) -> None:
        """Перезапускает таймер сторожа по текущим настройкам."""
        self._watch_timer.stop()
        if not self.settings.watch_enabled:
            return

        minutes = max(1, self.settings.watch_interval_minutes)
        self._watch_timer.start(minutes * 60 * 1000)
        log.info("Сторож проверяет обход раз в %d мин", minutes)

    def watch_now(self) -> None:
        """Запускает проверку сторожа, если предыдущая уже закончилась."""
        from app.ui.workers import QuickCheckWorker

        if self._watch_worker is not None and self._watch_worker.isRunning():
            return
        if not self.status.core_present:
            return
        # Подбор и починка сами гасят обход: сторож принял бы это за поломку.
        if self.picking or (self._repair is not None and self._repair.running):
            return

        self._watch_worker = QuickCheckWorker(
            timeout=self.settings.probe_timeout, parallel=self.settings.probe_parallel
        )
        self._watch_worker.done.connect(self._watch_result)
        self._watch_worker.start()

    def remember_check(self, check, record: bool = True) -> None:
        """Запоминает результат проверки, откуда бы он ни пришёл."""
        self.last_check = check
        self.last_check_at = datetime.now()
        if record:
            self._note_stability(check)
        self.check_done.emit(check)
        # Человек только что убедился, что всё работает, — красной отметке
        # в трее здесь делать нечего. Ждать ради этого сторожа незачем: он
        # ходит раз в несколько минут.
        if check.everything_works:
            self.watch_calm.emit()

    def _note_stability(self, check) -> None:
        """Записывает проверку в журнал стратегии.

        Только когда известно, что проверялось: при выключенном обходе и через VPN результат не про
        стратегию. Если не открылось вообще ничего, то скорее всего нет интернета, и ставить это
        стратегии в вину нельзя.
        """
        status = self.status
        if not status.is_active or status.active_vpn or not status.active_strategy:
            return
        if check.working:
            ignored = getattr(check, "ignored", None)
            if ignored is None:
                ignored = coverage.uncovered_target_names()
            passed = repair.check_passes(check.results, ignored)
            if not passed and status.network_quality == "unstable":
                return
            stability.record(
                status.active_strategy,
                passed,
                working=list(check.working),
                broken=list(check.broken),
            )
            self._advise(status.active_strategy)

    def _advise(self, active: str) -> None:
        """Подсказывает стратегию, которая за две недели держалась заметно лучше.

        Только подсказка: переключать без спроса тут не за что, проверки другой стратегии
        собраны в другие дни. Об одной и той же паре говорим один раз за запуск.
        """
        better, theirs, ours = stability.better_choice(active)
        if not better or (active, better) in self._advised:
            return
        self._advised.add((active, better))
        self.advice.emit(
            f"За две недели «{better}» держалась лучше включённой «{active}»: прошла {theirs}% "
            f"проверок против {ours}%. Переключиться можно в разделе «Стратегии»."
        )

    def _watch_result(self, check) -> None:
        """Решает, что делать с результатом проверки."""
        # Одиночный провал в журнал не идёт: одна цель, не ответившая за таймаут, обнуляла
        # «без сбоев» и занижала оценку стратегии, которая на деле работала. Провал, повторившийся
        # на следующей проверке (перепроверка через минуту), записывается.
        failed = bool(check.broken)
        self.remember_check(check, record=not failed or self._watch_last_failed)
        self._watch_last_failed = failed
        status = self.status
        decision = watch.decide(
            check.broken,
            active=status.is_active,
            vpn=bool(status.active_vpn),
            autoswitch=self.settings.watch_autoswitch,
            # Сначала те, что дольше держатся, а не те, что раньше отмечены звёздочкой.
            favorites=stability.rank(list(self.settings.favorites)),
            current=status.active_strategy or self.settings.selected_strategy,
            tried=self._watch_tried,
        )

        if decision.quiet:
            self._watch_suspects = []
            self._watch_reported = []
            self._watch_rechecking = False
            # Всё в порядке — счётчик попыток можно обнулить: следующая
            # поломка начнётся с чистого листа. Сюда же попадает выключенный
            # обход: проверка находит закрытые сервисы, но ломаться было
            # нечему, и тревогу надо снять. Иначе красная отметка висит до
            # перезапуска, хотя обход давно выключен.
            self._watch_tried.clear()
            # И сказать об этом вслух: отметку на значке трея снимать больше
            # некому, а не гаснущая тревога через день читается как часть
            # картинки, а не как новость.
            self.watch_calm.emit()
            return

        # Тревога только после второго провала подряд, а перепроверка одна: при мигающей сети
        # иначе проверки шли бы каждую минуту.
        broken = watch.confirmed(check.broken, self._watch_suspects)
        self._watch_suspects = list(check.broken)
        if not broken:
            if not self._watch_rechecking:
                self._watch_rechecking = True
                self._schedule_watch_recheck()
            return
        self._watch_rechecking = False

        decision = watch.decide(
            broken,
            active=status.is_active,
            vpn=bool(status.active_vpn),
            autoswitch=self.settings.watch_autoswitch,
            favorites=stability.rank(list(self.settings.favorites)),
            current=status.active_strategy or self.settings.selected_strategy,
            tried=self._watch_tried,
        )

        # Об одном и том же говорим один раз: отметка в трее и так остаётся, а уведомление
        # каждые 15 минут приучает его не читать. Частичная починка тоже не новость о поломке.
        if not decision.switch_to and set(broken) <= set(self._watch_reported):
            return
        self._watch_reported = list(broken)

        self.watch_alert.emit(decision.message, bool(decision.switch_to))
        if not decision.switch_to:
            return

        # У новой стратегии свой счёт: провалы прежней ей в вину не ставим.
        self._watch_suspects = []
        self._watch_reported = []
        self._watch_tried.append(decision.switch_to)
        self.select_strategy(decision.switch_to)
        self.restart()

    def _schedule_watch_recheck(self) -> None:
        QTimer.singleShot(watch.RECHECK_SECONDS * 1000, self.watch_now)

    # --- состояние ------------------------------------------------------

    def _gather(self) -> Status:
        """Собирает состояние системы.

        Запрашивает состояние служб и процессов, читает файлы ядра.
        Фоновый поток держит эти операции вне цикла интерфейса.
        """
        info = coreinfo.describe()
        service_state, service_via_helper = status_client.core_status()
        service_present = service_state != "not_installed"
        snapshot = processes.all_names()
        winws_pids = processes.pids_named(*paths.WINWS_NAMES, snapshot=snapshot)
        running = len(winws_pids)

        # Чужую установку ищем только когда есть по чему искать: без службы и
        # без запущенных winws следов всё равно нет, а опрос идёт каждые
        # несколько секунд.
        stranger = (
            foreign.detect(service_present=service_present, winws_pids=winws_pids)
            if service_present or running else None
        )

        own_process_alive = self._process is not None and self._process.is_alive()
        # Спрашиваем один раз: соединения прокси перебираются тем же
        # способом, и делать это дважды за опрос незачем.
        proxy_running = telegram.is_running_anywhere(snapshot)

        network_quality = self._network_quality
        network_label = netspeed.label(network_quality)
        if network_label == "сети нет":
            network_quality = "unknown"

        status = Status(
            core_present=info.present,
            core_version=info.version,
            strategy_count=info.strategy_count,
            service_state=service_state,
            service_via_helper=service_via_helper,
            service_strategy=service.installed_strategy(),
            winws_count=running,
            run_mode="process" if own_process_alive else "service",
            selected_strategy=self.settings.selected_strategy,
            active_vpn=tunnel.adapter if (tunnel := vpn.detect_fast()) else "",
            vpn_paused=self.settings.vpn_paused,
            foreign_install=str(stranger.root) if stranger else "",
            telegram_installed=telegram.is_installed(),
            telegram_version=telegram.installed_version(),
            telegram_connected=telegram.has_clients() if proxy_running else False,
            telegram_stuck=telegram.is_stuck(telegram.last_stats()) if proxy_running else False,
            network_label=network_label,
            network_quality=network_quality,
            telegram_running=proxy_running,
            active_profiles=self._alive_profiles(),
            profile_action=self._decide_about_profiles(),
            log_tail=list(self._process.output) if self._process else [],
        )

        # Только при включённой паузе: перебор процессов ради выбранной
        # программы стоит денег, а опрос идёт каждые три секунды.
        if self.settings.pause_for_vpn or self.settings.vpn_paused:
            status.vpn_trigger = vpnpause.trigger(self.settings.vpn_target, status.active_vpn)

        if own_process_alive:
            status.active_strategy = self.settings.selected_strategy
        elif service_state == "running":
            status.active_strategy = status.service_strategy

        youtube_ws_strategy = self._youtube_ws_strategy(status)
        if youtube_ws_strategy is not None:
            # Стратегия или ядро могли исчезнуть во время замены файлов.
            with suppress(OSError):
                status.youtube_ws_mode, status.youtube_ws_modes = batfile.youtube_ws_settings(
                    youtube_ws_strategy,
                )
        return status

    @staticmethod
    def _youtube_ws_strategy(status: Status) -> Path | None:
        if not status.core_present or status.foreign_install:
            return None
        name = status.active_strategy if status.is_active else status.selected_strategy
        if not name or Path(name).name != name:
            return None
        return paths.core_dir() / f"{name}.bat"

    def set_youtube_ws_mode(self, mode: str) -> bool:
        if not self.require_core_admin():
            return False
        path = self._youtube_ws_strategy(self.status)
        if path is None:
            return False
        if mode == self.status.youtube_ws_mode:
            return True
        try:
            batfile.save_youtube_ws_mode(path, mode)
        except (OSError, ValueError) as error:
            self.error.emit(f"Не удалось изменить режим загрузки YouTube. {error}")
            return False
        status = self.refresh()
        message = "Режим загрузки YouTube сохранён."
        if status.is_active:
            message += " Перезапустите обход, чтобы применить изменение."
        self.message.emit(message)
        return True

    def _publish(self, status: Status) -> None:
        self.status = status
        self.status_changed.emit(status)

        self._follow_vpn(status)

        action, name = status.profile_action
        if action:
            self._follow_apps(action, name)

    def _follow_vpn(self, status: Status) -> None:
        """Ставит обход на паузу при VPN и снимает её, когда VPN выключили."""
        if self._vpn_switching:
            return
        action = vpnpause.decide(
            self._vpn,
            status.vpn_trigger,
            enabled=self.settings.pause_for_vpn,
            active=status.is_active,
            paused=bool(self.settings.vpn_paused),
            busy=self._busy or self.picking,
        )
        if not action:
            return

        self._vpn_switching = True
        try:
            if action == vpnpause.PAUSE:
                self._pause_for_vpn(status.vpn_trigger)
            else:
                self._resume_after_vpn()
        finally:
            self._vpn_switching = False

    def _pause_for_vpn(self, tunnel: str) -> None:
        log.info("Трафик идёт через %s — ставлю обход на паузу", tunnel)
        # Отметка раньше выключения: `stop` публикует состояние, и окно
        # должно сразу показать паузу, а не «обход выключен».
        self.hold_for_vpn(tunnel)
        self.stop()
        if self.status.is_active:
            # Выключить не вышло — и паузы, значит, нет: снимать нечего.
            self.settings.vpn_paused = ""
            self.settings.save()
            return
        self.message.emit(f"Обход на паузе, пока работает {tunnel}. Включится сам после VPN")

    def _resume_after_vpn(self) -> None:
        log.info("VPN выключен — снимаю паузу обхода")
        self.settings.vpn_paused = ""
        self.settings.save()
        self.start()
        if self.status.is_active:
            self.message.emit("VPN выключен — обход включён снова")

    def hold_for_vpn(self, tunnel: str) -> None:
        """Отмечает паузу, не трогая сам обход: при запуске его просто не включают."""
        self.settings.vpn_paused = tunnel
        self.settings.save()

    def cancel_vpn_pause(self) -> None:
        """Выключает обход, стоящий на паузе: после VPN он сам уже не включится.

        Жёлтая кнопка — это «включено, но ждёт», и нажатие на неё выключает,
        как на зелёной. Включить обход при работающем VPN этим не выйдет: для
        этого снимают галочку.
        """
        log.info("Пауза обхода снята вручную — обход выключен")
        self.settings.vpn_paused = ""
        self.settings.save()
        self.message.emit("Обход выключен")
        self.refresh()

    def refresh(self) -> Status:
        """Синхронно перечитывает состояние — после действий пользователя."""
        status = self._gather()
        self._publish(status)
        return status

    def poll(self) -> None:
        """Фоновое обновление состояния по таймеру.

        Пока предыдущий опрос не закончился, новый не запускается: на медленной
        машине `sc query` иногда отвечает дольше периода таймера.
        """
        if self._poll_task is not None and self._poll_task.isRunning():
            return

        task = Task(self._gather)
        task.done.connect(self._publish)
        task.failed.connect(lambda message: log.warning("Опрос состояния не удался: %s", message))
        self._poll_task = task
        task.start()

    # --- управление -----------------------------------------------------

    def selected_spec(self) -> StrategySpec | None:
        """Разобранная выбранная стратегия; при пустом выборе — первая из списка."""
        name = self.settings.selected_strategy
        if name:
            spec = strategies.load_one(name)
            if spec is not None:
                return spec

        available = strategies.load_all()
        if not available:
            return None

        self.settings.selected_strategy = available[0].name
        self.settings.save()
        return available[0]

    def require_core_admin(self) -> bool:
        if not self.managed_service:
            return True
        self.error.emit("Для этого действия запустите ZapretXmel от имени администратора.")
        return False

    def select_strategy(self, name: str) -> None:
        self.settings.selected_strategy = name
        self.settings.save()
        self.refresh()

    def start(self, replace_foreign: bool = False) -> None:
        """Включает обход — или ставит на паузу, если стоит галочка и работает VPN.

        Включить, чтобы через шесть секунд выключить, незачем: обход сразу
        встаёт на паузу и включится сам, когда VPN выключат. Это касается любого
        включения — кнопкой, из трея, после смены стратегии или обновления ядра.
        """
        tunnel = self.status.vpn_trigger
        if self.settings.pause_for_vpn and tunnel:
            log.info("Трафик идёт через %s — обход не включаю, ставлю на паузу", tunnel)
            self.hold_for_vpn(tunnel)
            self.message.emit(f"Обход включится сам, когда выключат {tunnel}")
            self.refresh()
            return

        if self.settings.vpn_paused:
            self.settings.vpn_paused = ""
            self.settings.save()
        self._launch(replace_foreign)

    def _launch(self, replace_foreign: bool) -> None:
        """Сам запуск — службой или обычным процессом, без оглядки на VPN."""
        if self.managed_service:
            self._switch_managed(enable=True)
            return
        spec = self.selected_spec()
        if spec is None:
            self.error.emit("Не выбрана стратегия — сначала установите ядро.")
            return

        # Чужую установку нельзя подвинуть молча: служба будет пересоздана на
        # наш путь, а в режиме процесса её winws вдобавок снимут. Спрашиваем —
        # и только потом трогаем.
        if self.status.foreign_install and not replace_foreign:
            self.foreign_conflict.emit(self.status.foreign_install)
            return

        self._set_busy(True)
        try:
            if self.settings.run_mode == "service":
                service.install(spec)
                self.message.emit(f"Служба запущена со стратегией «{spec.name}»")
            else:
                winws.kill_all()
                self._process = WinwsProcess(on_output=self.log_line.emit)
                self._process.start(spec)
                if not winws.wait_until_ready(self._process):
                    raise RuntimeError("процесс winws не запустился — смотрите раздел «Логи»")
                self.message.emit(f"Обход запущен со стратегией «{spec.name}»")
        except Exception as error:  # noqa: BLE001 — причину показываем пользователю
            log.exception("Не удалось включить обход")
            self.error.emit(str(error))
        finally:
            self._set_busy(False)
            self.refresh()

    def _switch_managed(self, *, enable: bool) -> None:
        if self._core_switch_task is not None and self._core_switch_task.isRunning():
            return
        if not status_client.can_control_core():
            self.error.emit("Настройте службу ядра в ZapretXmel от имени администратора.")
            return
        installed = service.installed_strategy()
        selected = self.settings.selected_strategy
        if (
            self.status.foreign_install or not installed
            or (enable and self.settings.run_mode != "service")
            or (enable and selected and selected != installed)
        ):
            self.error.emit("Для этого действия запустите ZapretXmel от имени администратора.")
            return
        self._set_busy(True)
        task = Task(status_client.control_core, enable=enable)
        task.done.connect(self._managed_switch_done)
        task.failed.connect(self.error.emit)
        task.finished.connect(self._managed_switch_finished)
        self._core_switch_task = task
        task.start()

    def _managed_switch_done(self, _result: object) -> None:
        self.message.emit("Команда передана службе ядра")

    def _managed_switch_finished(self) -> None:
        self._set_busy(False)
        self.refresh()

    def stop(self) -> None:
        """Выключает обход."""
        if self.managed_service:
            self._switch_managed(enable=False)
            return
        self._set_busy(True)
        try:
            if self._process is not None:
                self._process.stop()
                self._process = None

            if service.is_installed():
                service.remove()

            winws.kill_all()
            self.message.emit("Обход выключен")
        except Exception as error:  # noqa: BLE001 — причину показываем пользователю
            log.exception("Не удалось выключить обход")
            self.error.emit(str(error))
        finally:
            self._set_busy(False)
            self.refresh()

    def toggle(self) -> None:
        if self.status.is_active:
            self.stop()
        elif self.settings.vpn_paused:
            self.cancel_vpn_pause()
        else:
            self.start()

    def _decide_about_profiles(self) -> tuple[str, str]:
        """Что сделать с профилем приложения: («start»|«stop», имя профиля).

        Решается в фоновом опросе: перебор процессов стоит денег, а в потоке
        интерфейса он подвешивал бы окно каждые несколько секунд. Само же
        действие выполняет интерфейс — запуск winws трогает состояние
        контроллера.
        """
        from app.core import appprofile, appwatch

        profiles = [item for item in appprofile.load_all() if item.auto_start]
        if not profiles:
            return ("", "")

        running = appwatch.running_executables([item.exe for item in profiles])

        # Приложение закрыли — забываем, что запуск профиля не удался:
        # в следующий раз попробовать стоит, причина могла быть разовой.
        for attribute in ("_profile_failed", "_profile_declined"):
            name = getattr(self, attribute)
            if not name:
                continue
            profile = next((item for item in profiles if item.name == name), None)
            if profile is None or not appwatch.is_running(profile.exe, running):
                setattr(self, attribute, "")

        alive = self._alive_profiles()
        for profile in profiles:
            action = appwatch.decide(
                profile.exe,
                auto=True,
                profile_active=profile.name in alive,
                running=running,
            )
            if action:
                return (action, profile.name)

        return ("", "")

    def _follow_apps(self, action: str, name: str) -> None:
        """Поднимает или гасит профиль вслед за приложением.

        Входить сюда повторно нельзя. `start_profile` начинается со
        `stop_profile`, тот зовёт `refresh`, `refresh` публикует состояние, а
        публикация снова приводит сюда — профиль ведь ещё не поднят. Выходила
        бесконечная рекурсия: программа падала с RecursionError и падала
        снова после перезапуска, потому что галочка автозапуска лежит в самом
        профиле и всё начиналось заново.
        """
        from app.core import appprofile

        if self._profile_busy:
            return

        if action == "stop":
            log.info("Приложение профиля «%s» закрылось — гашу профиль", name)
            self.stop_profile(name)
            self.message.emit(f"Профиль «{name}» выключен вместе с приложением")
            return

        # Неудачный запуск не повторяем до следующего запуска приложения:
        # иначе каждая проверка снова лезет поднимать winws, и журнал
        # заполняется одной строкой в тысячи повторов.
        if name in (self._profile_failed, self._profile_declined):
            return

        # Профиль — тот же winws, и с VPN он конфликтует так же, как обход.
        if self.settings.vpn_paused:
            return

        profile = next((item for item in appprofile.load_all() if item.name == name), None)
        if profile is None:
            return

        log.info("Приложение профиля «%s» запущено — поднимаю профиль", name)
        self.start_profile(profile)

    def _alive_profiles(self) -> tuple[str, ...]:
        """Имена работающих профилей. Умершие по дороге отсюда убираются."""
        for name, process in list(self._profiles.items()):
            if not process.is_alive():
                del self._profiles[name]
        return tuple(sorted(self._profiles))

    def start_profile(self, profile) -> None:
        """Поднимает профиль ещё одним экземпляром winws.

        Прежние профили не гасятся: к WinDivert можно прицепить несколько
        экземпляров, и человек вправе держать включёнными профиль игры и
        профиль клиента одновременно.
        """
        from app.core import appprofile

        if not self.require_core_admin():
            return
        if profile.name in self._profiles:
            return

        spec = self.selected_spec()
        if spec is None:
            self.error.emit("Сначала выберите стратегию — из неё берётся способ обхода.")
            return

        # Флаг держится на всё действие: внутри зовётся refresh, а тот
        # публикует состояние и снова спрашивает, не пора ли поднять профиль.
        self._profile_busy = True
        try:
            try:
                built = appprofile.as_spec(profile, spec)
                process = WinwsProcess(on_output=self.log_line.emit)
                process.start(built)
                if not winws.wait_until_ready(process):
                    raise RuntimeError("процесс winws не поднялся — смотрите раздел «Логи»")
            except Exception as error:  # noqa: BLE001 — причину показываем пользователю
                log.exception("Не удалось включить профиль приложения")
                self._profile_failed = profile.name
                self.error.emit(str(error))
                return

            self._profiles[profile.name] = process
            self._profile_failed = ""
            self.message.emit(f"Профиль «{profile.name}» включён")
        finally:
            self._profile_busy = False

        self.refresh()

    def stop_profile(self, name: str = "", by_hand: bool = False) -> None:
        """Гасит профиль по имени. Без имени — все сразу.

        `by_hand` значит, что человек нажал «Выключить». Такой профиль с
        галочкой «включать вместе с приложением» надо запомнить: приложение
        всё ещё запущено, и следующая же проверка подняла бы его обратно —
        со стороны кнопка выглядела неработающей.
        """
        wanted = [name] if name else list(self._profiles)
        if by_hand and name:
            self._profile_declined = name

        was_busy, self._profile_busy = self._profile_busy, True
        try:
            for item in wanted:
                process = self._profiles.pop(item, None)
                if process is not None:
                    process.stop()
        finally:
            self._profile_busy = was_busy

        if not was_busy:
            self.refresh()

    def toggle_telegram(self) -> None:
        """Включает или выключает прокси для Telegram.

        Состояние берём по запущенным процессам, а не у своего объекта:
        прокси отпускает родителя сразу после старта, дескриптор тут же
        мёртв, и каждое нажатие поднимало ещё один экземпляр — в трее
        копились их значки.

        Работа уходит в поток: остановка ждёт, пока прокси закроется сам
        (он убирает за собой значок в трее), и в потоке интерфейса это
        были секунды застывшего окна.
        """
        if self._telegram_task is not None and self._telegram_task.isRunning():
            return

        self.telegram_busy.emit(True)
        self._telegram_task = Task(self._switch_telegram)
        self._telegram_task.done.connect(self._telegram_switched)
        self._telegram_task.failed.connect(self._telegram_failed)
        self._telegram_task.start()

    def _switch_telegram(self) -> str:
        if telegram.is_running_anywhere():
            self.telegram.stop()
            telegram.kill_running()
            return "Прокси для Telegram остановлен"

        state = self.telegram.start()
        return (
            f"Прокси слушает {state.host}:{state.port} — "
            "нажмите «Открыть в Telegram» на вкладке Telegram"
        )

    def _telegram_switched(self, message: str) -> None:
        self.telegram_busy.emit(False)
        self.message.emit(message)
        self.refresh()

    def _telegram_failed(self, message: str) -> None:
        self.telegram_busy.emit(False)
        log.warning("Не удалось переключить прокси для Telegram: %s", message)
        self.error.emit(message)
        self.refresh()

    def relocate(self, target):
        """Переносит установку в другую папку и возвращает новый путь к программе.

        Путь нужен интерфейсу: после переезда .exe работает ещё старый файл,
        и программу надо перезапустить с нового места.

        Обход гасится до переноса: файлы ядра заняты запущенным winws, а служба
        помнит абсолютный путь к нему. После переезда обход поднимается заново
        с новым путём, если был включён.
        """
        from pathlib import Path

        from app.core import location

        if not self.require_core_admin():
            return None
        was_active = self.status.is_active
        telegram_was_running = self.telegram.is_running()

        self._set_busy(True)
        try:
            if telegram_was_running:
                self.telegram.stop()
            if was_active:
                self.stop()

            result = location.relocate(Path(target))
            self.message.emit(f"Папка установки: {result.target} ({result.summary})")
        except Exception as error:  # noqa: BLE001 — причину показываем пользователю
            log.exception("Не удалось перенести установку")
            self.error.emit(str(error))
            return None
        finally:
            self._set_busy(False)

        if was_active:
            self.start(replace_foreign=True)
        if telegram_was_running and telegram.is_installed():
            self.toggle_telegram()
        self.refresh()
        return result.executable

    def start_after_core_update(self) -> None:
        """Возвращает обход после того, как ядро обновилось само.

        Апстрим иногда переименовывает и убирает стратегии. Тогда выбранной
        больше нет, и молча включать первую по алфавиту нельзя: берём ту, что
        держалась лучше всех по журналу, и говорим об этом.
        """
        from app.core import stability

        wanted = self.settings.selected_strategy
        if wanted and strategies.load_one(wanted) is None:
            names = [spec.name for spec in strategies.load_all()]
            if names:
                choice = stability.rank(names)[0]
                self.settings.selected_strategy = choice
                self.settings.save()
                log.info("После обновления ядра нет стратегии «%s», беру «%s»", wanted, choice)
                self.advice.emit(
                    f"В новом ядре нет стратегии «{wanted}». Включена «{choice}» — "
                    "она лучше других держалась по журналу."
                )
        self.start()

    def restart(self) -> None:
        """Перезапуск нужен после смены стратегии, списков или игрового фильтра."""
        if not self.require_core_admin():
            return
        was_active = self.status.is_active
        self.stop()
        if was_active:
            self.start()

    def shutdown(self) -> None:
        """Корректно гасит собственный процесс при закрытии приложения.

        Служба продолжает работать намеренно: её для того и ставят, чтобы обход
        жил без запущенного интерфейса.
        """
        self.stop_polling()
        if self._core_switch_task is not None and self._core_switch_task.isRunning():
            self._core_switch_task.wait()
        self.telegram.stop()
        for process in self._profiles.values():
            process.stop()
        self._profiles.clear()
        if self._process is not None:
            self._process.stop()
            self._process = None

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.busy_changed.emit(busy)

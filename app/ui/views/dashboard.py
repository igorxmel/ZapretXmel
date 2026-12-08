"""Главный экран: включение обхода и общее состояние."""

from __future__ import annotations

import logging

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core import ai_dns, hosts, service, vpnpause
from app.ui import dialogs
from app.ui.controller import Controller, Status
from app.ui.theme.tokens import BRAND, COLORS, SPACE
from app.ui.views.controls import PowerPair, PowerTile, QuickPanel, StatusNotices
from app.ui.widgets import Card, Divider, KeyValueRow, StatusPill, view_header
from app.ui.workers import Task

PICK_APP = "pick-app"


class _FreshCombo(QComboBox):
    """Список, который перечитывает пункты перед каждым открытием.

    Адаптер VPN появляется, только когда VPN подключён: список, собранный при
    запуске программы, его бы не знал.
    """

    def __init__(self, refill, parent: QWidget | None = None):
        super().__init__(parent)
        self._refill = refill

    def showPopup(self) -> None:  # noqa: N802 — имя из Qt
        self._refill()
        super().showPopup()


class DashboardView(QWidget):
    """Две кнопки и ответ на вопрос «работает ли сейчас обход»."""

    # Полоса прокрутки у края окна, а не посреди правого поля.
    scrolls_to_edge = True

    navigate = pyqtSignal(str)
    install_core_requested = pyqtSignal()
    install_proxy_requested = pyqtSignal()
    check_updates_requested = pyqtSignal()

    def __init__(self, controller: Controller, parent: QWidget | None = None):
        super().__init__(parent)
        self.controller = controller
        self._ai_dns_task: Task | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # Обзор высокий. Без прокрутки на ноутбуке с увеличением экрана (1920×1080 при
        # 150%) его низ обрезался, а окно не могло стать меньше содержимого и
        # вырастало за край экрана.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content = QWidget()
        layout = QVBoxLayout(content)
        # Правое поле окна теперь здесь, внутри прокрутки.
        layout.setContentsMargins(0, 0, SPACE["xl"], 0)
        layout.setSpacing(SPACE["lg"])
        scroll.setWidget(content)

        layout.addWidget(view_header("Обзор", "Состояние обхода блокировок и быстрые действия"))

        self._notices = StatusNotices()
        layout.addWidget(self._notices)

        layout.addWidget(self._build_power_card())

        details = QHBoxLayout()
        details.setSpacing(SPACE["lg"])
        details.addWidget(self._build_status_card(), 1)
        details.addWidget(self._build_actions_card(), 1)
        # Карточки тянутся до низа окна: на большом экране под ними оставалась
        # пустая полоса в полэкрана.
        layout.addLayout(details, 1)

        controller.status_changed.connect(self.apply_status)

    # --- сборка интерфейса ---------------------------------------------

    def _build_power_card(self) -> Card:
        card = Card()
        body = card.body()
        body.setSpacing(SPACE["md"])

        self._ai_dns = PowerTile("AI DNS", accent=BRAND["ai_dns"], auto_toggle=False)
        self._ai_dns.button.setObjectName("AiDnsToggle")
        self._ai_dns.button.setToolTip(
            "Проверяет доступ к ChatGPT, Claude и Gemini через GeoHideDNS. "
            "Проверенные адреса добавляются в отдельную секцию hosts."
        )
        self._ai_dns.toggled.connect(self._toggle_ai_dns)
        self._power = PowerPair(self.controller, spacing=SPACE["xxl"], extra=self._ai_dns)
        self._power.install_core_requested.connect(self.install_core_requested)
        self._power.install_proxy_requested.connect(self.install_proxy_requested)
        body.addWidget(self._power)

        self._reload_ai_dns()
        return card

    def _build_vpn_block(self, body) -> None:
        """VPN в карточке состояния: что найдено и гасить ли обход при нём.

        На обзоре, а не в настройках: VPN включают и выключают каждый день. И в
        «Состоянии», а не под кнопками: там рядом то, что VPN и показывает, —
        работает ли обход сейчас, — и было пусто.
        """
        self._row_vpn = KeyValueRow("VPN")
        self._row_vpn.setToolTip(
            "Адаптер, через который сейчас идёт трафик, если он похож на VPN"
        )
        body.addWidget(self._row_vpn)

        self._pause_for_vpn = QCheckBox("Выключать обход, пока работает VPN")
        self._pause_for_vpn.setToolTip(
            "Через VPN перестают открываться как раз сайты и приложения из списков обхода. "
            "Пока туннель включён, обход стоит на паузе, а когда VPN выключат, "
            "включается снова. Если включить обход вручную, он останется включённым"
        )
        self._pause_for_vpn.setChecked(self.controller.settings.pause_for_vpn)
        self._pause_for_vpn.toggled.connect(self._toggle_pause_for_vpn)

        # Какой VPN ждать. Обычно туннель находится сам, но клиент может назвать
        # адаптер нейтрально, а кому-то нужна пауза по самой программе.
        self._vpn_target = _FreshCombo(self._fill_vpn_targets)
        self._vpn_target.setToolTip(
            "Обычно VPN находится сам — по адаптеру, через который идёт трафик. "
            "Если не находится, выберите его адаптер. Программа подходит, когда "
            "адаптера нет: тогда пауза держится, пока программа запущена, даже "
            "если VPN в ней не подключён"
        )
        self._fill_vpn_targets()
        self._vpn_target.activated.connect(self._choose_vpn_target)
        self._vpn_target.setEnabled(self._pause_for_vpn.isChecked())

        body.addWidget(self._pause_for_vpn)
        body.addWidget(self._vpn_target)

    def _toggle_pause_for_vpn(self, enabled: bool) -> None:
        # Ставит паузу или снимает её следующий опрос, через пару секунд.
        self.controller.settings.pause_for_vpn = enabled
        self.controller.settings.save()
        self._vpn_target.setEnabled(enabled)

    def _fill_vpn_targets(self) -> None:
        current = self.controller.settings.vpn_target
        targets = [""] + [vpnpause.ADAPTER + name for name in vpnpause.adapters()]
        if current and current not in targets:
            targets.append(current)

        self._vpn_target.blockSignals(True)
        self._vpn_target.clear()
        for target in targets:
            self._vpn_target.addItem(vpnpause.label(target), target)
        self._vpn_target.addItem("Выбрать программу…", PICK_APP)
        self._vpn_target.setCurrentIndex(max(0, self._vpn_target.findData(current)))
        self._vpn_target.blockSignals(False)

    def _choose_vpn_target(self, index: int) -> None:
        target = self._vpn_target.itemData(index)
        if target == PICK_APP:
            path, _ = QFileDialog.getOpenFileName(
                self, "Программа VPN", "", "Программы (*.exe)"
            )
            if not path:
                self._fill_vpn_targets()
                return
            target = vpnpause.APP + path.replace("/", "\\")

        self.controller.settings.vpn_target = target
        self.controller.settings.save()
        self._fill_vpn_targets()

    def _build_status_card(self) -> Card:
        card = Card("Состояние")
        body = card.body()

        self._pill_service = StatusPill("служба", COLORS["text_muted"])
        self._pill_process = StatusPill("winws", COLORS["text_muted"])
        # «winws: 1» само по себе человеку ничего не говорит: он не обязан
        # знать, что это за процесс и почему их может быть несколько.
        self._pill_process.setToolTip(
            "winws — программа из сборки zapret, которая и делает обход: она "
            "перехватывает пакеты и меняет их так, чтобы фильтр провайдера не "
            "понял, куда вы идёте.\n\nЦифра — сколько таких процессов "
            "работает. Обычно один; второй появляется, когда включён профиль "
            "приложения."
        )
        pills = QHBoxLayout()
        pills.setSpacing(SPACE["lg"])
        pills.addWidget(self._pill_service)
        pills.addWidget(self._pill_process)
        pills.addStretch(1)
        body.addLayout(pills)

        self._row_core = KeyValueRow("Версия ядра")
        self._row_mode = KeyValueRow("Режим запуска")
        self._row_strategies = KeyValueRow("Стратегий доступно")

        # Прокси — вторая включаемая вещь, и у неё своё состояние: он может
        # работать, но не быть прописанным в самом Telegram, и тогда толку
        # от него никакого.
        self._row_proxy = KeyValueRow("Прокси для Telegram")
        self._row_proxy.setToolTip(
            "Поднять прокси мало — его ещё нужно добавить в настройках "
            "Telegram. Кнопка «Открыть в Telegram» на вкладке Telegram "
            "делает это за вас."
        )

        # Чтобы не гадали на программу, когда лежит интернет.
        self._row_network = KeyValueRow("Сеть")
        self._row_network.setToolTip(
            "Проверяем несколько внешних адресов. Повторные потери или скачки "
            "задержки на разных узлах могут указывать на нестабильную связь. "
            "Если ответов вовсе нет, пинги могли быть отключены."
        )

        for row in (
            self._row_core,
            self._row_mode,
            self._row_strategies,
            self._row_proxy,
            self._row_network,
        ):
            body.addWidget(row)

        self._ai_dns_status = QLabel()
        self._ai_dns_status.setObjectName("Muted")
        self._ai_dns_status.setWordWrap(True)
        self._ai_dns_status.hide()
        body.addWidget(self._ai_dns_status)

        self._build_vpn_block(body)
        KeyValueRow.line_up(
            self._row_core, self._row_mode, self._row_strategies, self._row_proxy,
            self._row_network, self._row_vpn,
        )

        body.addStretch(1)
        return card

    def _build_actions_card(self) -> Card:
        card = Card("Быстрые действия")
        body = card.body()

        self._panel = QuickPanel(self.controller, show_youtube_ws=True)
        body.addWidget(self._panel)

        body.addWidget(Divider())

        # Единственная оставшаяся ссылка: подбор — это не действие на один
        # щелчок, у него свой экран с выбором сервисов и таблицей.
        autopick = QPushButton("Подобрать стратегию автоматически")
        autopick.clicked.connect(lambda: self.navigate.emit("autopick"))
        body.addWidget(autopick)

        updates_button = QPushButton("Проверить обновления")
        updates_button.setToolTip(
            "Программа, ядро zapret и прокси для Telegram. Сама она спрашивает "
            "об этом раз в шесть часов"
        )
        updates_button.clicked.connect(self.check_updates_requested.emit)
        body.addWidget(updates_button)

        body.addStretch(1)
        return card

    def confirm_repair(self) -> None:
        self._panel._repair_clicked()

    def reload(self) -> None:
        self._panel.reload()
        self._reload_ai_dns()

    def _reload_ai_dns(self) -> None:
        readable = hosts.status().readable
        enabled = readable and hosts.ai_enabled()
        if not readable:
            state = "нет доступа к hosts"
        elif self._ai_dns_task is not None:
            state = "применяю настройки…"
        else:
            state = "включён" if enabled else "выключен"
        self._ai_dns.apply(active=enabled, enabled=readable, state=state)

    def _show_ai_dns_status(self, message: str) -> None:
        self._ai_dns_status.setText(f"AI DNS · {message}" if message else "")
        self._ai_dns_status.setVisible(bool(message))

    def _toggle_ai_dns(self) -> None:
        if not self._ai_dns.button.isEnabled() or not self.controller.require_core_admin():
            return
        self._ai_dns.button.set_busy(True)
        enabled = not hosts.ai_enabled()
        settings = self.controller.settings
        if enabled and settings.ai_dns_confirmed is not True:
            if not dialogs.confirm_ai_dns(self):
                self._reload_ai_dns()
                self._ai_dns.button.set_busy(False)
                return
            settings.ai_dns_confirmed = True
            try:
                settings.save()
            except OSError:
                logging.getLogger(__name__).warning(
                    "Не удалось сохранить подтверждение AI DNS", exc_info=True,
                )
        self._show_ai_dns_status("")
        self._ai_dns.apply(
            active=not enabled, enabled=True,
            state="проверяю адреса…" if enabled else "убираю записи…",
        )
        self._ai_dns_task = Task(ai_dns.set_enabled, enabled)
        self._ai_dns_task.done.connect(self._ai_dns_done)
        self._ai_dns_task.failed.connect(self._show_ai_dns_status)
        self._ai_dns_task.finished.connect(self._ai_dns_finished)
        self._ai_dns_task.start()

    def _ai_dns_done(self, result: tuple[int, tuple[str, ...]]) -> None:
        _, reached = result
        if reached:
            self._show_ai_dns_status("доступ по HTTPS подтверждён для " + ", ".join(reached))

    def _ai_dns_finished(self) -> None:
        if self._ai_dns_task is not None:
            self._ai_dns_task.deleteLater()
            self._ai_dns_task = None
        self._reload_ai_dns()
        self._ai_dns.button.set_busy(False)

    def apply_status(self, status: Status) -> None:
        self._panel.apply_status(status)
        self._notices.apply_status(status)
        self._power.apply_status(status)

        running = status.service_state == "running"
        self._pill_service.set_state(
            f"служба: {service.LABELS.get(status.service_state, status.service_state)}",
            COLORS["success"] if running else COLORS["text_muted"],
        )
        self._pill_service.setToolTip(
            "Статус ядра получен через фоновую службу ZapretXmel"
            if status.service_via_helper else ""
        )
        self._pill_process.set_state(
            f"winws: {status.winws_count}",
            COLORS["success"] if status.winws_count else COLORS["text_muted"],
        )

        self._row_core.set_value(status.core_version or "—")
        service_mode = self.controller.settings.run_mode == "service"
        self._row_mode.set_value("служба Windows" if service_mode else "обычный процесс")
        self._row_strategies.set_value(str(status.strategy_count))
        self._row_proxy.set_value(self._proxy_state(status))
        self._row_network.set_value(status.network_label or "—")
        self._row_network.set_value_color(
            COLORS["warning"] if status.network_quality == "unstable" else COLORS["text"]
        )
        self._row_vpn.set_value(self._vpn_state(status))

    @staticmethod
    def _vpn_state(status: Status) -> str:
        if status.vpn_paused and not status.is_active:
            return f"{status.vpn_trigger or status.vpn_paused} · обход на паузе"
        return status.vpn_trigger or status.active_vpn or "не обнаружен"

    @staticmethod
    def _proxy_state(status: Status) -> str:
        """Состояние прокси одной строкой — от «нет» до «им пользуются»."""
        if not status.telegram_installed:
            return "не установлен"

        version = status.telegram_version or "версия неизвестна"
        if not status.telegram_running:
            return f"остановлен · {version}"
        if status.telegram_connected:
            return f"работает, Telegram подключён · {version}"
        return f"работает, но не добавлен в Telegram · {version}"

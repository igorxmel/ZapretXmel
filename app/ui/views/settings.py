"""Экран настроек: режим запуска, игровой фильтр, IP-набор, фейки, автозапуск."""

from __future__ import annotations

import logging
from contextlib import suppress
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont, QFontDatabase
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core import (
    autostart,
    backup,
    fakes,
    gamefilter,
    ipset,
    location,
    paths,
    shortcut,
    uninstall,
)
from app.core.gamefilter import GameFilter
from app.ui import dialogs, fonts, motion, polish
from app.ui.controller import Controller
from app.ui.theme import use_theme
from app.ui.theme.tokens import COLORS, SPACE
from app.ui.tray import STYLES as TRAY_ICON_STYLES
from app.ui.widgets import Card, Divider, KeyValueRow, SectionTitle, TabStrip, view_header
from app.ui.workers import Task

log = logging.getLogger(__name__)

# Оформление. «Как в Windows» спрашивает систему при каждом запуске.
THEMES = {
    "Тёмное": "dark",
    "Светлое": "light",
    "Как в Windows": "system",
}

# Оформление значка в трее берётся оттуда, где он и рисуется: держать
# подписи в двух местах — верный способ развести их по содержанию.
TRAY_STYLES = TRAY_ICON_STYLES

# Последний пункт списка шрифтов — ввести название своего.
CUSTOM_FONT = "*"

# Вид карточек: подпись в списке → значение в настройках.
CARD_TITLES = {title: key for key, title in polish.CARD_STYLES.items()}

# Масштаб интерфейса. 0 — не вмешиваться в то, что задано в Windows.
SCALES = {
    "Как в Windows": 0.0,
    "80% — для ноутбуков": 0.8,
    "90%": 0.9,
    "100%": 1.0,
    "110%": 1.1,
    "125%": 1.25,
}

RUN_MODES = {
    "Служба Windows": "service",
    "Обычный процесс": "process",
}

# Про автозапуск легко ошибиться: в режиме службы обход и так поднимается
# вместе с Windows, и галочки здесь нужны только ради окна.
AUTOSTART_HINTS = {
    "service": (
        "Обход в режиме службы и так стартует вместе с Windows — даже до входа "
        "в систему и без запущенного приложения. Эти галочки нужны только для "
        "самого окна и значка в трее."
    ),
    "process": (
        "В режиме обычного процесса обход живёт вместе с приложением. Чтобы он "
        "поднимался сам, включите обе галочки: запуск с Windows и включение обхода."
    ),
}

RUN_MODE_HINTS = {
    "service": "Обход работает и без запущенного приложения, стартует вместе с системой.",
    "process": "Обход живёт, пока открыто приложение, зато виден его вывод в разделе «Логи».",
}

GAME_MODES = {
    "Выключен": "disabled",
    "TCP и UDP": "all",
    "Только TCP": "tcp",
    "Только UDP": "udp",
}

IPSET_MODES = {
    "Любые адреса": "any",
    "По списку": "loaded",
    "Выключен": "none",
}

IPSET_HINTS = {
    "any": "Обход применяется ко всему трафику на портах стратегии. Самый широкий режим.",
    "loaded": "Обход работает только по адресам из скачанного списка.",
    "none": "Фильтр по адресам не применяется — работают только списки доменов.",
}



class SettingsView(QWidget):
    """Настройки приложения и параметры сборки zapret."""

    # Значок рисует трей, а не этот экран: просим перерисовать его сам.
    tray_style_changed = pyqtSignal()

    def __init__(self, controller: Controller, parent: QWidget | None = None):
        super().__init__(parent)
        self.controller = controller
        self._loading = False
        self._relocate_task: Task | None = None
        self._remove_task: Task | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE["lg"])
        layout.addWidget(
            view_header("Настройки", "Приложение, проверки и параметры сборки zapret.")
        )

        # Разделы сверху, по одному на экране. В две колонки всё сразу читалось
        # тяжело: запуск, папка, ярлыки, оформление и перенос настроек жили в одной
        # карточке, а до удаления приходилось листать.
        sections = [
            ("launch", "Запуск", self._build_launch_card),
            ("look", "Внешний вид", self._build_look_card),
            ("checks", "Проверки", self._build_checks_card),
            ("bundle", "Сборка zapret", self._build_bundle_card),
            ("files", "Файлы", self._build_files_card),
            ("uninstall", "Удаление", self._build_uninstall_card),
        ]
        self._tabs = TabStrip([(key, title) for key, title, _ in sections])
        layout.addWidget(self._tabs)

        self._pages = QStackedWidget()
        self._page_index: dict[str, int] = {}
        for key, _, build in sections:
            self._page_index[key] = self._pages.addWidget(self._page(build()))
        layout.addWidget(self._pages, 1)
        self._tabs.changed.connect(lambda key: self._pages.setCurrentIndex(self._page_index[key]))

    def show_tab(self, key: str) -> None:
        self._tabs.select(key)

    @staticmethod
    def _page(card: Card) -> QScrollArea:
        """Раздел — одна карточка на всё окно, как на других экранах.

        Узкая карточка, прижатая к верху, оставляла справа и снизу пустое поле. Содержимое
        внутри прижато к верху, а лишнее место уходит вниз карточки: иначе галочки и
        подписи разъезжались бы по высоте.

        С прокруткой: настроек в разделе бывает больше, чем влезает в невысокое окно, и
        без неё Qt сжимает карточку ниже её высоты — подписи наползают на галочки.
        """
        # Название раздела уже на вкладке сверху — повторять его в карточке незачем.
        for title in card.findChildren(SectionTitle):
            title.hide()
        card.body().addStretch(1)

        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(card, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    def _build_launch_card(self) -> Card:
        card = Card("Запуск")
        body = card.body()

        body.addWidget(QLabel("Как запускать обход"))
        self._run_mode = QComboBox()
        self._run_mode.addItems(RUN_MODES.keys())
        self._run_mode.currentIndexChanged.connect(self._save_run_mode)
        body.addWidget(self._run_mode)

        self._run_mode_hint = QLabel("")
        self._run_mode_hint.setObjectName("Muted")
        self._run_mode_hint.setWordWrap(True)
        body.addWidget(self._run_mode_hint)

        self._autostart = QCheckBox("Запускать приложение вместе с Windows")
        self._autostart.toggled.connect(self._toggle_autostart)
        body.addWidget(self._autostart)

        self._start_bypass = QCheckBox("Включать обход при запуске приложения")
        self._start_bypass.toggled.connect(self._save_flags)
        body.addWidget(self._start_bypass)

        self._autostart_hint = QLabel("")
        self._autostart_hint.setObjectName("Muted")
        self._autostart_hint.setWordWrap(True)
        body.addWidget(self._autostart_hint)

        self._start_proxy = QCheckBox("Включать прокси для Telegram при запуске")
        self._start_proxy.setToolTip(
            "Прокси работает дочерним процессом программы: своей службы у него "
            "нет, и сам с Windows он не стартует"
        )
        self._start_proxy.toggled.connect(self._save_flags)
        body.addWidget(self._start_proxy)

        self._start_minimized = QCheckBox("Запускать свёрнутым в трей")
        self._start_minimized.toggled.connect(self._save_flags)
        body.addWidget(self._start_minimized)

        self._minimize_to_tray = QCheckBox("Сворачивать в трей вместо закрытия")
        self._minimize_to_tray.toggled.connect(self._save_flags)
        body.addWidget(self._minimize_to_tray)

        return card

    def _build_look_card(self) -> Card:
        from app.ui.shell_picker import ShellCatalogButton

        card = Card("Внешний вид")
        body = card.body()

        body.addWidget(QLabel("Оформление"))
        self._theme = QComboBox()
        for title in THEMES:
            self._theme.addItem(title)
        self._theme.currentTextChanged.connect(self._change_theme)
        body.addWidget(self._theme)

        self._shells = ShellCatalogButton()
        self._shells.clicked.connect(self._show_shell_picker)
        body.addWidget(self._shells)

        body.addWidget(QLabel("Значок в трее"))
        self._tray_style = QComboBox()
        for title in TRAY_STYLES:
            self._tray_style.addItem(title)
        self._tray_style.setToolTip(
            "«Классика» — логотип с цветными точками состояния, тот же, что "
            "на панели задач. «Современный» — упрощённый логотип без тонких "
            "деталей, крупнее и на весь кадр: в трее значок показывается в "
            "шестнадцать пикселей, и мелочь там сливается."
        )
        self._tray_style.currentTextChanged.connect(self._change_tray_style)
        body.addWidget(self._tray_style)

        body.addWidget(QLabel("Масштаб интерфейса"))
        self._scale = QComboBox()
        for title in SCALES:
            self._scale.addItem(title)
        self._scale.setToolTip(
            "Множится на увеличение, выставленное в Windows. Если там 125% "
            "и окно кажется громоздким — возьмите 80%, получится обычный "
            "размер."
        )
        self._scale.currentTextChanged.connect(lambda title: self._restart_for(
            "ui_scale", SCALES.get(title, 0.0), title.lower()
        ))
        body.addWidget(self._scale)

        body.addWidget(QLabel("Шрифт"))
        self._font = QComboBox()
        self._font.setToolTip(
            "Встроенные шрифты идут вместе с программой и в систему не ставятся. "
            "Свой — любой шрифт, уже установленный в Windows: впишите его название."
        )
        self._font.currentIndexChanged.connect(self._font_chosen)
        body.addWidget(self._font)

        self._font_custom = QWidget()
        custom_row = QHBoxLayout(self._font_custom)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(SPACE["sm"])
        self._font_name = QLineEdit()
        self._font_name.setPlaceholderText("Название установленного шрифта, например Calibri")
        # Подсказка по уже установленным: название не нужно помнить точно.
        completer = QCompleter(QFontDatabase.families(), self._font_name)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._font_name.setCompleter(completer)
        self._font_name.returnPressed.connect(self._apply_custom_font)
        custom_row.addWidget(self._font_name, 1)
        apply_font = QPushButton("Применить")
        apply_font.clicked.connect(self._apply_custom_font)
        custom_row.addWidget(apply_font)
        self._font_custom.hide()
        body.addWidget(self._font_custom)

        self._font_note = QLabel("")
        self._font_note.setObjectName("Muted")
        self._font_note.setWordWrap(True)
        body.addWidget(self._font_note)

        body.addWidget(QLabel("Карточки"))
        self._card_style = QComboBox()
        for title in polish.CARD_STYLES.values():
            self._card_style.addItem(title)
        self._card_style.setToolTip(
            "Как карточки отделяются от фона. «Плоские» — вид до 0.4.11. «С контуром» — "
            "заметная рамка. «Приподнятые» — заливка чуть светлее фона и блик на верхнем "
            "ребре. «С градиентом» — верх светлее низа; серые подписи на нём читаются хуже."
        )
        self._card_style.currentTextChanged.connect(self._save_look)
        body.addWidget(self._card_style)

        body.addWidget(Divider())
        self._animations = QCheckBox("Анимации в интерфейсе")
        self._animations.setToolTip(
            "Плавная смена состояния у кнопок, переезд подсветки в меню и блик "
            "на полосах загрузки. Движение здесь служебное — подсказывает, что "
            "состояние сменилось или работа идёт. На слабой машине или через "
            "удалённый рабочий стол его можно убрать."
        )
        self._animations.toggled.connect(self._save_flags)
        body.addWidget(self._animations)

        self._smooth_pages = QCheckBox("Плавная смена разделов и окон")
        self._smooth_pages.setToolTip(
            "Раздел проявляется при переходе, а справка и диалоги — при открытии. "
            "Без «Анимаций в интерфейсе» не работает."
        )
        self._smooth_pages.toggled.connect(self._save_look)
        body.addWidget(self._smooth_pages)

        self._floating_toasts = QCheckBox("Уведомления поверх окна")
        self._floating_toasts.setToolTip(
            "Сообщения всплывают капсулой внизу окна. Без галочки — строкой под "
            "разделом, как раньше: она сдвигает страницу на свою высоту."
        )
        self._floating_toasts.toggled.connect(self._save_look)
        body.addWidget(self._floating_toasts)


        return card

    def _build_files_card(self) -> Card:
        card = Card("Файлы")
        body = card.body()

        # Куда всё складывается — вопрос, который возникает у каждого: по
        # умолчанию папка берётся рядом с исполняемым файлом, то есть чаще
        # всего в «Загрузках». Это стоит и показать, и дать сменить.
        self._folder_row = KeyValueRow("Папка установки")
        body.addWidget(self._folder_row)

        self._folder_hint = QLabel("")
        self._folder_hint.setObjectName("Muted")
        self._folder_hint.setWordWrap(True)
        body.addWidget(self._folder_hint)

        folder_buttons = QHBoxLayout()
        folder_buttons.setSpacing(SPACE["sm"])

        open_folder = QPushButton("Открыть папку")
        open_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.install_root())))
        )
        folder_buttons.addWidget(open_folder)

        change_folder = QPushButton("Сменить папку…")
        change_folder.clicked.connect(self._change_install_folder)
        folder_buttons.addWidget(change_folder)

        body.addLayout(folder_buttons)

        # Ярлыки — единственный способ найти программу потом: установщика
        # нет, сама она никуда не прописывается, а файл лежит там, куда его
        # положили.
        self._shortcut = QCheckBox("Ярлык на рабочем столе")
        self._shortcut.toggled.connect(self._toggle_shortcut)
        body.addWidget(self._shortcut)

        self._start_menu = QCheckBox("В меню «Пуск» — чтобы находилась поиском Windows")
        self._start_menu.setToolTip(
            "Поиск в «Пуске» просматривает папку с ярлыками программ. "
            "Пока нас там нет, набрать «zapret» и запустить не получится."
        )
        self._start_menu.toggled.connect(self._toggle_start_menu)
        body.addWidget(self._start_menu)

        body.addWidget(Divider())

        welcome = QPushButton("Показать окно знакомства")
        welcome.setToolTip("То самое окно с шагами настройки, что открывается при первом запуске")
        welcome.clicked.connect(self._show_welcome)
        body.addWidget(welcome)

        transfer = QHBoxLayout()
        transfer.setSpacing(SPACE["sm"])

        export_button = QPushButton("Выгрузить настройки")
        export_button.setToolTip(
            "Настройки, свои списки, цели, профили и стратегии одним файлом. Ключи нейросети "
            "в него не попадают."
        )
        export_button.clicked.connect(self._export_settings)
        transfer.addWidget(export_button)

        import_button = QPushButton("Загрузить настройки")
        import_button.clicked.connect(self._import_settings)
        transfer.addWidget(import_button)
        body.addLayout(transfer)

        return card

    def _export_settings(self) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self, "Выгрузить настройки", "ZapretXmel-настройки.zip", "Архив (*.zip)"
        )
        if not name:
            return
        try:
            self.export_backup(Path(name))
        except OSError as error:
            self.controller.error.emit(f"Не удалось выгрузить настройки: {error}")

    def export_backup(self, target: Path) -> int:
        count = backup.export(target, self.controller.settings)
        self.controller.message.emit(f"Настройки выгружены, своих файлов: {count}")
        return count

    def _import_settings(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Загрузить настройки", "", "Архив (*.zip)")
        if not name:
            return

        if not dialogs.confirm(
            self,
            "Загрузить настройки",
            "Загружайте только свой архив.",
            "Настройки и одноимённые файлы будут заменены. Стратегии из архива запускаются с "
            "правами администратора, поэтому чужому файлу доверять нельзя.",
            action="Загрузить",
        ):
            return

        try:
            self.restore_backup(Path(name))
        except backup.BackupError as error:
            self.controller.error.emit(f"Не удалось загрузить настройки: {error}")

    def restore_backup(self, source: Path) -> backup.ImportResult:
        result = backup.restore(source, self.controller.settings)
        self.reload()
        self.controller.refresh()
        note = f"Настройки загружены, файлов: {len(result.restored)}"
        if result.skipped:
            note += f", пропущено: {len(result.skipped)}"
        self.controller.message.emit(note)
        return result

    def _build_checks_card(self) -> Card:
        """Сторож и то, с какими сроками идут проверки.

        Отдельной карточкой, а не вперемешку с запуском и папкой: это
        настройки одного занятия — проверки сервисов, — и теми же числами
        пользуется кнопка «Проверить, работает ли сейчас».
        """
        card = Card("Проверки")
        body = card.body()

        # Проверка идёт один раз, через минуту после запуска, и молчит, если
        # всё свежее. Но и это кому-то лишнее — пусть выключается.
        # Сторож гоняет те же проверки, что и кнопка на главном экране,
        # только сам и по таймеру.
        self._watch = QCheckBox("Следить, работает ли обход")
        self._watch.setToolTip(
            "Раз в несколько минут проверяет те же сервисы и сообщает, если "
            "что-то перестало открываться"
        )
        self._watch.toggled.connect(self._save_flags)
        body.addWidget(self._watch)

        watch_row = QHBoxLayout()
        watch_row.setSpacing(SPACE["sm"])
        watch_row.addWidget(QLabel("Проверять раз в, минут"))

        self._watch_interval = QSpinBox()
        self._watch_interval.setRange(1, 240)
        self._watch_interval.valueChanged.connect(self._save_flags)
        watch_row.addWidget(self._watch_interval)
        watch_row.addStretch(1)
        body.addLayout(watch_row)

        self._watch_autoswitch = QCheckBox("Переключать на следующую избранную стратегию")
        self._watch_autoswitch.setToolTip(
            "Если обход сломался, сторож попробует другую стратегию из избранного. "
            "Перебирать все подряд он не станет — для этого есть подбор."
        )
        self._watch_autoswitch.toggled.connect(self._save_flags)
        body.addWidget(self._watch_autoswitch)

        body.addWidget(QLabel("Таймаут одной проверки, секунд"))
        self._timeout = QSpinBox()
        self._timeout.setRange(2, 30)
        self._timeout.valueChanged.connect(self._save_flags)
        body.addWidget(self._timeout)

        body.addWidget(QLabel("Сколько целей проверять одновременно"))
        self._parallel = QSpinBox()
        self._parallel.setRange(1, 32)
        self._parallel.valueChanged.connect(self._save_flags)
        body.addWidget(self._parallel)

        return card

    def _build_uninstall_card(self) -> Card:
        """Удаление того, что программа принесла на компьютер.

        Установщика у неё нет, в «Программах и компонентах» её не найти —
        значит, убирать за собой она должна сама, иначе после стирания .exe
        в системе остаются служба, драйвер и сотня мегабайт ядра.
        """
        card = Card("Удаление")
        body = card.body()

        note = QLabel(
            "Удаление идёт сразу и без корзины. Ядро и прокси потом "
            "ставятся заново из программы."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        body.addWidget(note)

        remove_core = QPushButton("Удалить ядро zapret")
        remove_core.setToolTip("Служба Windows, процессы winws, папка ядра и бэкапы")
        remove_core.clicked.connect(lambda: self._remove("core"))
        body.addWidget(remove_core)

        remove_proxy = QPushButton("Удалить прокси для Telegram")
        remove_proxy.setToolTip("Папка tgproxy вместе с настройками прокси")
        remove_proxy.clicked.connect(lambda: self._remove("proxy"))
        body.addWidget(remove_proxy)

        remove_all = QPushButton("Удалить все данные программы")
        remove_all.setObjectName("Danger")
        remove_all.setToolTip("Ядро, прокси, настройки, журналы и ярлык")
        remove_all.clicked.connect(lambda: self._remove("all"))
        body.addWidget(remove_all)

        return card

    def _build_bundle_card(self) -> Card:
        card = Card("Параметры сборки")
        body = card.body()

        where = QLabel(
            "Игровой фильтр и IP-набор хранятся в файлах самой сборки, поэтому "
            "консольное меню апстрима видит те же значения."
        )
        where.setObjectName("Muted")
        where.setWordWrap(True)
        body.addWidget(where)

        body.addWidget(QLabel("Игровой фильтр"))
        self._game_mode = QComboBox()
        self._game_mode.addItems(GAME_MODES.keys())
        self._game_mode.currentIndexChanged.connect(self._save_game_filter)
        body.addWidget(self._game_mode)

        ranges = QHBoxLayout()
        ranges.setSpacing(SPACE["sm"])
        self._game_tcp = QLineEdit()
        self._game_tcp.setPlaceholderText("Диапазон TCP, например 1024-65535")
        self._game_udp = QLineEdit()
        self._game_udp.setPlaceholderText("Диапазон UDP")
        ranges.addWidget(self._game_tcp)
        ranges.addWidget(self._game_udp)
        body.addLayout(ranges)

        apply_ranges = QPushButton("Сохранить диапазоны")
        apply_ranges.clicked.connect(self._save_game_filter)
        body.addWidget(apply_ranges)

        self._game_hint = QLabel("")
        self._game_hint.setObjectName("Muted")
        self._game_hint.setWordWrap(True)
        body.addWidget(self._game_hint)

        body.addWidget(QLabel("Фильтр по IP-адресам"))
        self._ipset_mode = QComboBox()
        self._ipset_mode.addItems(IPSET_MODES.keys())
        self._ipset_mode.currentIndexChanged.connect(self._save_ipset)
        body.addWidget(self._ipset_mode)

        self._ipset_hint = QLabel("")
        self._ipset_hint.setObjectName("Muted")
        self._ipset_hint.setWordWrap(True)
        body.addWidget(self._ipset_hint)

        body.addWidget(QLabel("Активные фейковые пакеты"))
        self._fake_slot = QComboBox()
        self._fake_source = QComboBox()
        fake_row = QHBoxLayout()
        fake_row.setSpacing(SPACE["sm"])
        fake_row.addWidget(self._fake_slot, 1)
        fake_row.addWidget(self._fake_source, 1)
        body.addLayout(fake_row)

        replace_button = QPushButton("Заменить фейк")
        replace_button.clicked.connect(self._replace_fake)
        body.addWidget(replace_button)

        return card

    # --- загрузка и сохранение ------------------------------------------

    def reload(self) -> None:
        self._loading = True
        try:
            settings = self.controller.settings

            self._select_by_value(self._run_mode, RUN_MODES, settings.run_mode)
            self._run_mode_hint.setText(RUN_MODE_HINTS[settings.run_mode])
            self._autostart_hint.setText(AUTOSTART_HINTS[settings.run_mode])
            self._autostart.setChecked(autostart.enabled())
            self._start_bypass.setChecked(settings.start_bypass_on_launch)
            self._start_proxy.setChecked(settings.start_proxy_on_launch)
            self._start_minimized.setChecked(settings.start_minimized)
            self._minimize_to_tray.setChecked(settings.minimize_to_tray)
            self._watch.setChecked(settings.watch_enabled)
            self._watch_interval.setValue(settings.watch_interval_minutes)
            self._watch_autoswitch.setChecked(settings.watch_autoswitch)
            self._watch_interval.setEnabled(settings.watch_enabled)
            self._watch_autoswitch.setEnabled(settings.watch_enabled)
            self._folder_row.set_value(str(paths.install_root()))
            self._shortcut.setChecked(shortcut.exists())
            self._start_menu.setChecked(shortcut.exists(shortcut.START_MENU))
            self._animations.setChecked(self.controller.settings.animations)
            self._fill_fonts(self.controller.settings.ui_font)
            self._smooth_pages.setChecked(self.controller.settings.smooth_pages)
            self._floating_toasts.setChecked(self.controller.settings.floating_toasts)
            self._select_by_value(
                self._card_style, CARD_TITLES, self.controller.settings.card_style
            )
            self._select_by_value(self._scale, SCALES, self.controller.settings.ui_scale)
            self._select_by_value(self._theme, THEMES, self.controller.settings.theme)
            self._select_by_value(
                self._tray_style, TRAY_STYLES, self.controller.settings.tray_style
            )
            # Установленной программе ярлыки сделал установщик, и убирает их он
            # же. Свои рядом с ними были бы вторыми в «Пуске».
            self._shortcut.setVisible(not paths.is_installed())
            self._start_menu.setVisible(not paths.is_installed())
            self._shortcut.setEnabled(paths.is_frozen())
            self._shortcut.setToolTip(
                ""
                if paths.is_frozen()
                else "Доступно в собранной версии: из исходников ярлык вёл бы на интерпретатор"
            )
            self._folder_hint.setText(
                "Здесь лежат ядро zapret, настройки, логи и бэкапы."
                + (
                    " Сейчас это папка рядом с программой: перенести всё можно,"
                    " просто перенеся её целиком."
                    if paths.is_portable()
                    else " Сама программа при этом осталась в своей папке."
                )
            )
            self._timeout.setValue(settings.probe_timeout)
            self._parallel.setValue(settings.probe_parallel)

            game = gamefilter.load()
            self._select_by_value(self._game_mode, GAME_MODES, game.mode)
            self._game_tcp.setText(game.tcp_range)
            self._game_udp.setText(game.udp_range)
            self._game_hint.setText(
                "При выключенном фильтре в стратегию подставляется порт-заглушка 12 — "
                "так секция не задевает реальный трафик."
            )

            current_ipset = ipset.status()
            self._select_by_value(self._ipset_mode, IPSET_MODES, current_ipset)
            self._ipset_hint.setText(IPSET_HINTS[current_ipset])
            self._reload_fakes()
        finally:
            self._loading = False

    def _reload_fakes(self) -> None:
        self._fake_slot.clear()
        for slot in fakes.slots():
            label = f"{slot.title} — сейчас {slot.current or 'не задан'}"
            self._fake_slot.addItem(label, slot.filename)

        self._fake_source.clear()
        for path in fakes.available():
            self._fake_source.addItem(path.stem, path.stem)

    @staticmethod
    def _select_by_value(combo: QComboBox, mapping: dict[str, str], value: str) -> None:
        for index, key in enumerate(mapping):
            if mapping[key] == value:
                combo.setCurrentIndex(index)
                return

    # --- место установки ------------------------------------------------

    def _change_install_folder(self) -> None:
        """Спрашивает новую папку и переносит в неё установку."""
        # Открываем на уровень выше: диалог, открытый в самой установке,
        # подталкивает выбрать папку внутри неё — а туда переносить нельзя.
        start = paths.install_root().parent
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Куда складывать ядро и настройки",
            str(start if start.exists() else paths.install_root()),
        )
        if not chosen:
            return

        self.relocate_to(Path(chosen))

    def relocate_to(self, folder: Path, *, guard=None, notify=None) -> bool:
        target = location.folder_for(folder)
        reason = location.check_target(target)
        if reason:
            if guard is None:
                self._refuse_folder(reason)
            if notify is not None:
                notify(state="failed", error="Папка не подходит для переноса.")
            return False

        if not self._confirm_relocation(target, on_top=guard is not None):
            return False
        if guard is not None:
            guard()
        if self._relocate_task is not None and self._relocate_task.isRunning():
            if notify is not None:
                notify(state="failed", error="Перенос уже выполняется.")
            return False

        self._relocate_task = Task(self.controller.relocate, target)
        if notify is not None:
            self._relocate_task.done.connect(lambda moved: notify(
                state="done" if moved else "failed",
                **({} if moved else {"error": "Перенос не выполнен."}),
            ))
            self._relocate_task.failed.connect(lambda _error: notify(
                state="failed", error="Перенос не выполнен.",
            ))
        self._relocate_task.done.connect(self._relocated)
        self._relocate_task.failed.connect(self.controller.error.emit)
        self._relocate_task.start()
        self._folder_hint.setText(f"Переношу установку в {target}…")
        return True

    def _relocated(self, moved_to) -> None:
        """Завершает переезд: обновляет ярлык и перезапускает программу.

        Перезапуск не предлагается, а выполняется: файл .exe уже лежит в
        новой папке, а работающий процесс помнит прежний путь и писал бы
        данные туда, где программы больше нет.
        """
        self.reload()
        if not moved_to:
            return

        shortcut.retarget(moved_to)
        self._folder_hint.setText(f"Программа переехала в {moved_to.parent}, перезапускаю…")

        try:
            location.restart(moved_to)
        except Exception as error:  # noqa: BLE001 — причину показываем пользователю
            self.controller.error.emit(str(error))
            return

        QApplication.quit()

    def _change_tray_style(self, title: str) -> None:
        """Меняет оформление значка в трее сразу.

        Перезапуск тут не нужен и был бы издевательством: значок
        перерисовывается одной строкой, а выбирают его как раз на глаз —
        посмотрели, не понравилось, вернули обратно.
        """
        if self._loading:
            return

        self.set_tray_style(TRAY_STYLES.get(title, "classic"))

    def set_tray_style(self, wanted: str) -> None:
        if wanted == self.controller.settings.tray_style:
            return

        self.controller.settings.tray_style = wanted
        self.controller.settings.save()
        self.tray_style_changed.emit()

    def _change_theme(self, title: str) -> None:
        """Меняет оформление сразу, без перезапуска."""
        if self._loading:
            return

        wanted = THEMES.get(title, "dark")
        if wanted == self.controller.settings.theme:
            return

        self.controller.settings.theme = wanted
        self.controller.settings.save()
        use_theme(wanted)

        # Часть подписей красится не стилями, а по месту — они обновятся
        # вместе с состоянием.
        self.controller.refresh()

    def _restart_for(self, field: str, value, what: str) -> None:
        """Запоминает настройку и предлагает перезапуск.

        И тема, и масштаб задаются один раз при запуске: Qt собирает
        таблицу стилей и считает размеры, когда приложение создаётся.
        Делать вид, что применилось на ходу, было бы хуже всего.
        """
        if self._loading or getattr(self.controller.settings, field) == value:
            return

        # Спрашиваем до того, как запомнить: «Отмена» должна отменять, а не
        # оставлять выбранное до следующего запуска — именно так это и
        # выглядело, и выбор в списке оставался новым.
        if not dialogs.confirm(
            self,
            "Нужен перезапуск",
            f"Применить {what}?",
            "Размер окна Qt задаёт при запуске, поменять его на ходу нельзя "
            "— программа закроется и откроется заново.",
            action="Перезапустить",
        ):
            self.reload()
            return

        self.restart_with_setting(field, value)

    def restart_with_setting(self, field: str, value) -> bool:
        settings = self.controller.settings
        previous = getattr(settings, field)
        setattr(settings, field, value)
        try:
            settings.save()
            location.restart(paths.executable())
        except Exception as error:  # noqa: BLE001 — причину показываем пользователю
            setattr(settings, field, previous)
            with suppress(OSError):
                settings.save()
            self.controller.error.emit(str(error))
            return False

        QApplication.quit()
        return True

    def _toggle_shortcut(self, wanted: bool) -> None:
        self._toggle_link(shortcut.DESKTOP, wanted)

    def _toggle_start_menu(self, wanted: bool) -> None:
        self._toggle_link(shortcut.START_MENU, wanted)

    def _toggle_link(self, where: str, wanted: bool) -> None:
        if self._loading:
            return

        title = shortcut.TITLES[where]
        if wanted:
            ok = shortcut.create(where=where)
            self.controller.message.emit(
                f"Создан {title}" if ok else f"Не удалось создать {title}"
            )
        else:
            shortcut.remove(where)
            self.controller.message.emit(f"Удалён {title}")

    def _refuse_folder(self, reason: str) -> None:
        dialogs.tell(self, "Папка не подходит", reason, tone="warning")

    def _confirm_relocation(self, target: Path, *, on_top: bool = False) -> bool:
        """Переезд останавливает обход и трогает сотню мегабайт — спросим прямо."""
        size = location.installed_size_mb()
        free = location.free_space_mb(target)

        details = [
            f"Переносится {size} МБ, на диске свободно {free} МБ.",
            "Программа переедет вместе с данными и перезапустится оттуда — "
            "в прежней папке не останется ничего.",
            "Обход выключится на время переноса и включится заново: служба "
            "помнит полный путь к winws.exe, и после переезда её нужно поставить снова.",
        ]
        if free and size > free:
            details.insert(1, "Места на диске может не хватить.")

        return dialogs.confirm(
            None if on_top else self,
            "Сменить папку установки",
            f"Перенести ядро и настройки в {target}?",
            "\n\n".join(details),
            action="Перенести",
            on_top=on_top,
        )

    # --- удаление --------------------------------------------------------

    def _remove(self, what: str) -> None:
        self.remove_component(what)

    def remove_component(self, what: str, *, guard=None, notify=None) -> bool:
        """Убирает ядро, прокси или всё сразу — после прямого подтверждения."""
        titles = {
            "core": (
                "ядро zapret",
                "Будут сняты служба и процессы winws, удалены папка ядра и "
                "бэкапы. Стратегии и свои списки тоже исчезнут.",
            ),
            "proxy": (
                "прокси для Telegram",
                "Прокси будет остановлен, его папка удалена. В настройках "
                "самого Telegram он останется прописанным — уберите его там "
                "вручную.",
            ),
            "all": (
                "все данные программы",
                "Будет удалено всё: ядро, прокси, настройки, журналы и ярлыки.",
            ),
        }
        title, details = titles[what]

        if what == "all":
            details += "\n\nОстанется: " + ", ".join(uninstall.leftovers()) + "."

        if not dialogs.confirm(
            None if guard is not None else self,
            "Удаление",
            f"Удалить {title}?",
            details + "\n\nОтменить это нельзя.",
            action="Удалить",
            danger=True,
            on_top=guard is not None,
        ):
            return False
        if guard is not None:
            guard()
        if self._remove_task is not None and self._remove_task.isRunning():
            if notify is not None:
                notify(state="failed", error="Удаление уже выполняется.")
            return False

        actions = {
            "core": uninstall.remove_core,
            "proxy": uninstall.remove_proxy,
            "all": uninstall.remove_everything,
        }
        # Снятие службы ходит в `sc`, а папка ядра — это сотня мегабайт:
        # в потоке интерфейса окно замерло бы до конца удаления.
        self._remove_task = Task(actions[what])
        if notify is not None:
            self._remove_task.done.connect(lambda result: notify(
                state="done", removedCount=len(result.gone), keptCount=len(result.kept),
                needsReboot=result.needs_reboot,
            ))
            self._remove_task.failed.connect(lambda _error: notify(
                state="failed", error="Не удалось удалить компонент.",
            ))
        self._remove_task.done.connect(
            lambda result: self._removed(what, result, on_top=guard is not None),
        )
        self._remove_task.failed.connect(self.controller.error.emit)
        self._remove_task.start()
        self.controller.message.emit(f"Удаляю {title}…")
        return True

    def _removed(self, what: str, result: uninstall.Removed, *, on_top: bool = False) -> None:
        self.controller.message.emit(f"Удаление: {result.summary}")
        self.controller.refresh()
        self.reload()

        if what == "all":
            self._say_goodbye(on_top=on_top)

    def _say_goodbye(self, *, on_top: bool = False) -> None:
        """Объясняет, что осталось сделать руками, и закрывает программу."""
        dialogs.tell(
            None if on_top else self,
            "Готово",
            "Данные программы удалены.",
            f"Осталось стереть сам файл {paths.executable().name} — работающую "
            "программу Windows удалить не даёт, а делать это за вас после "
            "выхода мы не станем: так ведут себя ровно те программы, от "
            "которых защищают антивирусы.\n\nСейчас программа закроется.",
            tone="success",
            button="Закрыть",
            on_top=on_top,
        )
        QApplication.quit()

    def _show_welcome(self) -> None:
        # Окно знакомства живёт в главном окне: оно модальное и должно
        # перекрывать всё приложение, а не один экран настроек.
        window = self.window()
        if hasattr(window, "show_welcome"):
            window.show_welcome()

    def _save_run_mode(self) -> None:
        if self._loading:
            return
        self.set_run_mode(RUN_MODES[self._run_mode.currentText()])

    def set_run_mode(self, mode: str) -> None:
        self.controller.settings.run_mode = mode
        self.controller.settings.save()
        self._run_mode_hint.setText(RUN_MODE_HINTS[mode])
        self._autostart_hint.setText(AUTOSTART_HINTS[mode])
        self.controller.message.emit("Режим запуска изменится при следующем включении обхода")

    # --- шрифт -------------------------------------------------------------

    def _fill_fonts(self, current: str) -> None:
        """Список шрифтов; каждый пункт набран своим шрифтом — видно, что выбираешь."""
        self._font.clear()
        self._font.addItem(f"Как в Windows ({fonts.SYSTEM})", "")
        for family in fonts.bundled():
            self._font.addItem(family, family)
            self._font.setItemData(self._font.count() - 1, QFont(family), Qt.ItemDataRole.FontRole)
        self._font.addItem("Другой — ввести название…", CUSTOM_FONT)

        index = self._font.findData(current) if current else 0
        if index < 0:
            index = self._font.count() - 1
            self._font_name.setText(current)
        self._font.setCurrentIndex(index)
        self._font_custom.setVisible(self._font.currentData() == CUSTOM_FONT)
        self._show_font_support(current or fonts.SYSTEM)

    def _font_chosen(self, _index: int) -> None:
        if self._loading:
            return
        chosen = self._font.currentData()
        custom = chosen == CUSTOM_FONT
        self._font_custom.setVisible(custom)
        if custom:
            self._font_name.setFocus()
            self._font_note.setText(
                "Впишите название шрифта, установленного в Windows, и нажмите «Применить»."
            )
            self._font_note.setStyleSheet("")
            return
        self._set_font(chosen or "")

    def _apply_custom_font(self) -> None:
        found = fonts.support(self._font_name.text())
        if not found.family:
            return
        self._show_font_support(found)
        if found.usable:
            self._font_name.setText(found.family)
            self._set_font(found.family, note=False)

    def _set_font(self, family: str, note: bool = True) -> None:
        settings = self.controller.settings
        applied = fonts.apply(family)
        if family and applied != family:
            self._show_font_support(family)
            return
        settings.ui_font = family
        settings.save()
        use_theme(settings.theme)
        if note:
            self._show_font_support(family or fonts.SYSTEM)

    def _show_font_support(self, family: str | fonts.Support) -> None:
        found = fonts.support(family) if isinstance(family, str) else family
        tone = (
            COLORS["success"] if found.complete
            else COLORS["warning"] if found.usable else COLORS["danger"]
        )
        self._font_note.setText(found.describe())
        self._font_note.setStyleSheet(f"color: {tone};")

    def _show_shell_picker(self) -> None:
        from app.ui.shell_picker import picker_for

        picker = picker_for(self.window())
        picker.show()
        picker.raise_()
        picker.activateWindow()

    def _save_look(self, *_args) -> None:
        if self._loading:
            return
        settings = self.controller.settings
        cards = CARD_TITLES.get(self._card_style.currentText(), polish.DEFAULT_CARDS)
        restyle = cards != settings.card_style
        settings.card_style = cards
        settings.smooth_pages = self._smooth_pages.isChecked()
        settings.floating_toasts = self._floating_toasts.isChecked()
        settings.save()
        polish.configure(cards, settings.smooth_pages, settings.floating_toasts)
        # Вид карточек — часть таблицы стилей, её надо пересобрать.
        if restyle:
            use_theme(settings.theme)

    def _save_flags(self) -> None:
        if self._loading:
            return
        settings = self.controller.settings
        settings.start_bypass_on_launch = self._start_bypass.isChecked()
        settings.start_proxy_on_launch = self._start_proxy.isChecked()
        settings.start_minimized = self._start_minimized.isChecked()
        settings.minimize_to_tray = self._minimize_to_tray.isChecked()
        settings.animations = self._animations.isChecked()
        # Срабатывает сразу: длительность спрашивается в момент запуска
        # анимации, а не при создании виджета.
        motion.set_enabled(settings.animations)
        self._shells.sync_motion()
        settings.watch_enabled = self._watch.isChecked()
        settings.watch_interval_minutes = self._watch_interval.value()
        settings.watch_autoswitch = self._watch_autoswitch.isChecked()
        self._watch_interval.setEnabled(settings.watch_enabled)
        self._watch_autoswitch.setEnabled(settings.watch_enabled)
        settings.probe_timeout = self._timeout.value()
        settings.probe_parallel = self._parallel.value()
        settings.save()

        # Таймер сторожа живёт в контроллере и должен узнать о новой частоте
        # сразу, а не после перезапуска программы.
        self.controller.restart_watch()

    def _toggle_autostart(self, enabled: bool) -> None:
        if self._loading:
            return
        if not self.set_windows_autostart(enabled):
            self.controller.error.emit("Не удалось изменить автозапуск")

    def set_windows_autostart(self, enabled: bool) -> bool:
        if not autostart.set_enabled(enabled):
            return False
        self.controller.settings.autostart_with_windows = enabled
        self.controller.settings.save()
        return True

    def _save_game_filter(self) -> None:
        if self._loading:
            return

        mode = GAME_MODES[self._game_mode.currentText()]
        tcp = gamefilter.validate_range(self._game_tcp.text()) or gamefilter.DEFAULT_RANGE
        udp = gamefilter.validate_range(self._game_udp.text()) or gamefilter.DEFAULT_RANGE

        for label, field in (("TCP", self._game_tcp), ("UDP", self._game_udp)):
            raw = field.text().strip()
            if raw and gamefilter.validate_range(raw) is None:
                self.controller.error.emit(
                    f"Диапазон {label} указан неверно — пример: 1024-65535"
                )
                return

        gamefilter.save(GameFilter(mode=mode, tcp_range=tcp, udp_range=udp))
        self._game_tcp.setText(tcp)
        self._game_udp.setText(udp)
        self.controller.message.emit(
            "Игровой фильтр сохранён. Перезапустите обход, чтобы он применился."
        )

    def _save_ipset(self) -> None:
        if self._loading:
            return
        mode = IPSET_MODES[self._ipset_mode.currentText()]
        try:
            ipset.set_mode(mode)
        except FileNotFoundError as error:
            self.controller.error.emit(str(error))
            self.reload()
            return

        self._ipset_hint.setText(IPSET_HINTS[mode])
        self.controller.message.emit(f"Режим IP-набора: {ipset.LABELS[mode]}")

    def _replace_fake(self) -> None:
        slot = self._fake_slot.currentData()
        source = self._fake_source.currentData()
        if not slot or not source:
            return
        try:
            fakes.replace(slot, source)
        except (FileNotFoundError, ValueError, OSError) as error:
            self.controller.error.emit(str(error))
            return

        self._reload_fakes()
        self.controller.message.emit(
            f"Активный фейк заменён на {source}. Перезапустите обход."
        )
        self._game_hint.setStyleSheet(f"color: {COLORS['text_muted']};")


# --- автозапуск ---------------------------------------------------------



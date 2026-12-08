"""Выбор оболочки и загрузка одобренного пакета в рабочем потоке."""

from __future__ import annotations

import logging
from contextlib import suppress
from functools import partial
from math import cos, sin, tau
from threading import Thread

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QLocale,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core import community_ui, paths, standard_shell_preview, ui_packages
from app.ui import dialogs, motion
from app.ui.frameless import FramelessWindow
from app.ui.shell_gallery import ShellGallery, read_pixmap
from app.ui.theme.tokens import BRAND, SPACE
from app.ui.web_demo import start_demo
from app.ui.widgets import TabStrip

log = logging.getLogger(__name__)


def picker_for(window) -> ShellPicker:
    picker = getattr(window, "_shell_picker", None)
    if picker is None:
        picker = window._shell_picker = ShellPicker(window)
    return picker


class ShellCatalogButton(QPushButton):
    """Обводка и плавное движение звёздочек при наведении."""

    def __init__(self):
        super().__init__("Оболочки сообщества…")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False
        self._progress = 0.0
        self._reveal = QVariantAnimation(self)
        self._reveal.setStartValue(0.0)
        self._reveal.setEndValue(1.0)
        self._reveal.setDuration(680)
        self._reveal.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._reveal.valueChanged.connect(self._animate)

        self._phase = 0.0
        self._float = QVariantAnimation(self)
        self._float.setStartValue(0.0)
        self._float.setEndValue(tau)
        self._float.setDuration(3400)
        self._float.setLoopCount(-1)
        self._float.valueChanged.connect(self._animate_stars)

    def _animate(self, value):
        self._progress = float(value)
        self.update()

    def _animate_stars(self, value):
        self._phase = float(value)
        self.update(max(0, self.width() - 42), 0, 42, self.height())

    def sync_motion(self) -> None:
        if self._hovered and motion.enabled():
            if self._float.state() != QAbstractAnimation.State.Running:
                self._float.start()
            return
        self._float.stop()
        self._animate_stars(0.0)
        self._reveal.stop()
        self._animate(float(self._hovered))

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self._hovered = True
        self.sync_motion()
        if motion.enabled():
            self._animate(0.0)
            self._reveal.start()

    def leaveEvent(self, event):  # noqa: N802
        self._hovered = False
        self.sync_motion()
        super().leaveEvent(event)

    def hideEvent(self, event):  # noqa: N802
        self._hovered = False
        self.sync_motion()
        super().hideEvent(event)

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        fill = QColor(BRAND["orange"])
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if not rect.isValid() or self._progress <= 0:
            return
        progress = self._progress if self.isEnabled() else self._progress * 0.45
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            wash = QLinearGradient(rect.bottomLeft(), rect.topRight())
            fill.setAlphaF(0.025 * progress)
            wash.setColorAt(0.0, fill)
            fill.setAlphaF(0.23 * progress)
            wash.setColorAt(1.0, fill)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(wash)
            painter.drawRoundedRect(rect, 6, 6)

            outline = QColor(BRAND["orange"])
            outline.setAlphaF(progress)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(outline, 1.4))
            painter.drawRoundedRect(rect, 6, 6)

            painter.setOpacity(progress)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(BRAND["orange"]))
            stars = ((23, -3, 6), (12, -7, 3), (14, 7, 3.5))
            for index, (dx, dy, radius) in enumerate(stars):
                phase = self._phase + index * tau / 3
                x = rect.right() - dx + 0.8 * cos(phase)
                y = rect.center().y() + dy + 1.7 * sin(phase)
                inner = radius * 0.27
                painter.drawPolygon(QPolygonF([
                    QPointF(x, y - radius), QPointF(x + inner, y - inner),
                    QPointF(x + radius, y), QPointF(x + inner, y + inner),
                    QPointF(x, y + radius), QPointF(x - inner, y + inner),
                    QPointF(x - radius, y), QPointF(x - inner, y - inner),
                ]))


class ShellPicker(FramelessWindow):
    _completed = pyqtSignal(object, object, str)
    _catalog_completed = pyqtSignal(object, str)

    def __init__(self, window):
        title = "Оболочки сообщества"
        super().__init__(title, caption=title)
        self.setParent(window, self.windowFlags())
        self._window = window
        self._standard = standard_shell_preview.entry(BRAND["orange"])
        self._standard_icon = QIcon(str(paths.icon_file()))
        self._busy = False
        self._catalog: dict[str, community_ui.Entry] | None = None
        self._catalog_loading = False
        self._catalog_completed.connect(self._finish_catalog)
        self._styled_row: QWidget | None = None
        self._completed.connect(self._finished)
        self.setMinimumSize(620, 550)
        self.resize(910, 640)

        body = QVBoxLayout(self.body)
        body.setContentsMargins(*(SPACE["lg"],) * 4)
        body.setSpacing(SPACE["md"])

        self._tabs = TabStrip([("library", "Мои оболочки"), ("catalog", "Каталог")])
        self._tabs.changed.connect(self._switch_tab)
        body.addWidget(self._tabs)

        self._choices = QListWidget()
        self._choices.setObjectName("ShellList")
        self._choices.setAccessibleName("Мои оболочки")
        self._choices.currentItemChanged.connect(self._selection_changed)
        self._choices.itemDoubleClicked.connect(self._activate_selected)
        self._empty_catalog = QLabel()
        self._empty_catalog.setObjectName("ShellEmptyCatalog")
        self._empty_catalog.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_catalog.setWordWrap(True)
        self._list_pages = QStackedWidget()
        self._list_pages.addWidget(self._choices)
        self._list_pages.addWidget(self._empty_catalog)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск оболочек")
        self._search.setAccessibleName("Поиск оболочек")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_catalog)
        self._sidebar = QWidget()
        sidebar = QVBoxLayout(self._sidebar)
        sidebar.setContentsMargins(0, 0, 0, 0)
        sidebar.setSpacing(SPACE["sm"])
        self._refresh = QPushButton("Обновить")
        self._refresh.setToolTip("Загрузить одобренный каталог GitHub")
        self._refresh.clicked.connect(self._fetch_catalog)
        search_row = QHBoxLayout()
        search_row.setSpacing(SPACE["sm"])
        search_row.addWidget(self._search, 1)
        search_row.addWidget(self._refresh)
        sidebar.addLayout(search_row)
        sidebar.addWidget(self._list_pages, 1)
        self._add = QPushButton("Добавить оболочку")
        self._add.setObjectName("Primary")
        self._add.clicked.connect(self._add_selected)
        self._details = self._build_details()
        content = QHBoxLayout()
        content.setSpacing(SPACE["lg"])
        content.addWidget(self._sidebar)
        content.addWidget(self._details, 1)
        body.addLayout(content, 1)

        self._status = QLabel()
        self._status.setObjectName("Muted")
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self._status)

        actions = QHBoxLayout()
        self._remove = QPushButton("Убрать из списка")
        self._remove.clicked.connect(self._remove_selected)
        actions.addWidget(self._remove)
        actions.addStretch(1)
        self._open = QPushButton("Применить")
        self._open.setObjectName("Primary")
        self._open.clicked.connect(self._open_selected)
        actions.addWidget(self._open)
        body.addLayout(actions)
        self._switch_tab("library")

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if not event.spontaneous() and not self._busy:
            self._tabs.select("library")

    def _switch_tab(self, tab: str) -> None:
        catalog = tab == "catalog"
        self._choices.setAccessibleName("Каталог оболочек" if catalog else "Мои оболочки")
        self._choices.setObjectName("ShellCatalogList" if catalog else "ShellList")
        self._choices.style().unpolish(self._choices)
        self._choices.style().polish(self._choices)
        self._refresh.setVisible(catalog)
        self._search.setVisible(catalog)
        self._add.setVisible(catalog)
        self._status.setVisible(not catalog)
        self._remove.setVisible(not catalog)
        self._open.setVisible(not catalog)
        previous = self._current()
        selected = self._window.settings.desktop_shell
        if previous.startswith("github:") and previous[7:] in self._library():
            selected = previous
        self._reload("" if catalog else selected)
        if not catalog:
            self._status.setText("Выбранная оболочка заменяет главное окно программы.")
        elif self._catalog is not None:
            self._catalog_status()
        if self.isVisible() and self._catalog is None and (catalog or self._library()):
            self._fetch_catalog()

    def _build_details(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("ShellDetails")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(*(SPACE["lg"],) * 4)
        layout.setSpacing(SPACE["sm"])
        self._detail_title = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self._detail_title.setObjectName("ViewTitle")
        self._detail_meta = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self._detail_meta.setObjectName("Muted")
        header = QHBoxLayout()
        header.setSpacing(SPACE["sm"])
        header.addWidget(self._detail_title, 1)
        header.addWidget(self._add, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        layout.addWidget(self._detail_meta)
        self._description = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self._description.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        description_scroll = QScrollArea()
        description_scroll.setFrameShape(QFrame.Shape.NoFrame)
        description_scroll.setWidgetResizable(True)
        description_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        description_scroll.setFixedHeight(48)
        description_scroll.setWidget(self._description)
        layout.addWidget(description_scroll)
        self._gallery = ShellGallery()
        layout.addWidget(self._gallery, 1)
        return panel

    def _filter_catalog(self) -> None:
        if self._tabs.current() == "catalog":
            self._reload(self._current())
            self._catalog_status()

    def _selection_changed(self) -> None:
        self._update_actions()
        catalog = self._tabs.current() == "catalog"
        choice = self._current()
        entry = (self._catalog or {}).get(choice[7:]) if choice else None
        if entry is None and choice:
            entry = community_ui.Entry(choice[7:])
        standard = not catalog and not choice
        if standard:
            entry = self._standard
        preview = entry.preview if entry else None
        self._details.setVisible(catalog or entry is not None)
        if catalog or entry is not None:
            self._sidebar.setFixedWidth(216)
        else:
            self._sidebar.setMinimumWidth(0)
            self._sidebar.setMaximumWidth(16777215)
        self._detail_title.setText(entry.title if entry else "")
        if standard and preview:
            metadata = f"Автор: {preview.author} · Версия ZapretXmel {preview.minimum}"
        elif preview:
            metadata = (
                f"Автор: {preview.author} · ZapretXmel {preview.minimum} и новее"
                f" · {self._package_size(entry)}"
            )
        else:
            metadata = ""
        self._detail_meta.setText(metadata)
        self._description.setText(preview.description if preview else "")
        self._add.setVisible(catalog and entry is not None)
        self._gallery.set_entry(
            entry, local_reader=standard_shell_preview.read_asset if standard else None,
        )
        if self._styled_row is not None:
            self._styled_row.setStyleSheet("")
            self._styled_row = None
        item = self._choices.currentItem()
        row = self._choices.itemWidget(item) if item else None
        if entry is not None and row is not None:
            accent = row.property("accent") or BRAND["orange"]
            colour = QColor(accent)
            fill = f"rgba({colour.red()}, {colour.green()}, {colour.blue()}, 38)"
            row.setStyleSheet(
                f"QWidget#ShellRow {{ background: {fill}; border-left: 2px solid {accent}; }}"
            )
            self._styled_row = row

    def _current(self) -> str:
        item = self._choices.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _library(self) -> list[str]:
        return self._window.settings.community_shells

    @staticmethod
    def _package_size(entry: community_ui.Entry) -> str:
        size = entry.preview.package_bytes if entry.preview else None
        return QLocale().formattedDataSize(size, 1) if size is not None else "Размер неизвестен"

    def _reload(self, selected: str) -> None:
        saved = self._window.settings.desktop_shell
        catalog = self._tabs.current() == "catalog"
        available = self._catalog or {}
        if catalog:
            query = self._search.text().strip().casefold()
            entries = []
            for entry in sorted(available.values(), key=lambda item: item.title.casefold()):
                if entry.name in self._library():
                    continue
                preview = entry.preview
                subtitle = preview.author if preview else "Из каталога GitHub"
                description = preview.description if preview else ""
                if query in f"{entry.title} {subtitle} {description}".casefold():
                    entries.append((f"github:{entry.name}", entry.title, subtitle, entry))
        else:
            entries = [("", self._standard.title, "Встроенная оболочка", self._standard)]
            for name in self._library():
                entry = available.get(name, community_ui.Entry(name))
                source = entry.preview.author if entry.preview else "Из каталога GitHub"
                entries.append((f"github:{name}", entry.title, source, entry))
        self._choices.blockSignals(True)
        self._styled_row = None
        self._choices.clear()
        selection = 0
        for index, (choice, title, source, entry) in enumerate(entries):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title} — {source}")
            item.setData(Qt.ItemDataRole.UserRole, choice)
            item.setSizeHint(QSize(0, 65))
            self._choices.addItem(item)
            row = QWidget()
            row.setObjectName("ShellRow")
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            row.setProperty("accent", entry.preview.accent if entry and entry.preview else "")
            layout = QHBoxLayout(row)
            layout.setContentsMargins(12, 3, 12, 3)
            if not choice:
                icon = QLabel()
                icon.setPixmap(self._standard_icon.pixmap(QSize(34, 34), self.devicePixelRatioF()))
                layout.addWidget(icon)
            elif entry is not None and entry.icon:
                pixmap = read_pixmap(entry.icon, 256)
                if not pixmap.isNull():
                    icon = QLabel()
                    icon.setPixmap(pixmap.scaled(
                        34, 34, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    ))
                    layout.addWidget(icon)
            labels = QVBoxLayout()
            labels.setSpacing(2)
            labels.setContentsMargins(0, 0, 0, 0)
            labels.addWidget(QLabel(title, textFormat=Qt.TextFormat.PlainText, wordWrap=True))
            metadata = f"{source} · {self._package_size(entry)}" if choice else source
            if not catalog and choice == saved:
                metadata = f"Основная · {metadata}"
            subtitle = QLabel(metadata, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
            subtitle.setObjectName("Muted")
            labels.addWidget(subtitle)
            layout.addLayout(labels, 1)
            self._choices.setItemWidget(item, row)
            if choice == selected:
                selection = index
        self._choices.setCurrentRow(selection)
        self._choices.blockSignals(False)
        self._list_pages.setCurrentWidget(self._choices if entries else self._empty_catalog)
        self._selection_changed()

    def _update_actions(self) -> None:
        choice = self._current()
        self._open.setEnabled(
            not self._busy and self._choices.currentItem() is not None
            and (bool(choice) or bool(self._window.settings.desktop_shell))
        )
        self._remove.setEnabled(not self._busy and choice.startswith("github:"))
        self._refresh.setEnabled(not self._busy and not self._catalog_loading)
        self._add.setEnabled(not self._busy and choice.startswith("github:"))
        self._tabs.setEnabled(not self._busy)

    def _save_library(self, names: list[str], *, reset: bool = False) -> bool:
        settings = self._window.settings
        old_names, old_shell = settings.community_shells, settings.desktop_shell
        settings.community_shells = names
        if reset:
            settings.desktop_shell = ""
        try:
            settings.save()
        except OSError:
            settings.community_shells, settings.desktop_shell = old_names, old_shell
            self._message("Не удалось сохранить список оболочек.")
            log.warning("Не удалось сохранить список оболочек", exc_info=True)
            return False
        return True

    def _remove_selected(self) -> None:
        choice = self._current()
        if self._busy or not choice.startswith("github:"):
            return
        name = choice[7:]
        active = choice == self._window.settings.desktop_shell
        names = [entry for entry in self._library() if entry != name]
        if self._save_library(names, reset=active):
            self._reload(self._window.settings.desktop_shell)
            self._status.setText(
                "Оболочка убрана. Для запуска выбран стандартный интерфейс."
                if active else "Оболочка убрана из списка."
            )

    def _run(self, function, on_done, *args, automatic: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        self._update_actions()
        self._message("Загрузка с GitHub…")

        finished = partial(self._report_result, on_done, automatic)

        def download():
            try:
                result = function(*args)
                error = ""
            except ui_packages.PackageError as failure:
                result, error = None, str(failure)
            with suppress(RuntimeError):  # окно могло закрыться при выходе из приложения
                self._completed.emit(finished, result, error)

        Thread(target=download, daemon=True).start()

    def _finished(self, on_done, result, error: str) -> None:
        self._busy = False
        self._update_actions()
        on_done(result, error)

    def _report_result(self, on_done, automatic: bool, result, error: str) -> None:
        if error:
            self._message(error)
            if automatic:
                log.warning("Сохранённая оболочка недоступна: %s", error)
                self._window.finish_saved_shell_start(False)
        else:
            on_done(result)

    def _fetch_catalog(self) -> None:
        if self._catalog_loading:
            return
        self._catalog_loading = True
        self._update_actions()
        if self._tabs.current() == "catalog":
            self._message("Загружаю каталог…")

        def fetch():
            try:
                entries, error = community_ui.catalog_entries(), ""
            except ui_packages.PackageError as failure:
                entries, error = None, str(failure)
            with suppress(RuntimeError):
                self._catalog_completed.emit(entries, error)

        Thread(target=fetch, daemon=True).start()

    def _finish_catalog(self, entries, error: str) -> None:
        self._catalog_loading = False
        self._update_actions()
        if error:
            if self._tabs.current() == "catalog":
                self._message(error)
        else:
            self._show_catalog(entries)

    def _show_catalog(self, entries: list[community_ui.Entry]) -> None:
        self._catalog = {entry.name: entry for entry in entries}
        self._reload(self._current())
        if self._tabs.current() == "catalog":
            self._catalog_status()

    def _message(self, text: str) -> None:
        empty = self._list_pages.currentWidget() is self._empty_catalog
        self._status.setText("" if empty else text)
        self._status.setVisible(not empty and bool(text))
        if empty:
            self._empty_catalog.setText(text)

    def _catalog_status(self) -> None:
        if not self._catalog:
            text = "В каталоге пока нет пользовательских оболочек."
        elif not self._choices.count():
            text = (
                "Ничего не найдено."
                if self._search.text().strip() else "Все оболочки из каталога уже добавлены."
            )
        else:
            text = ""
        self._message(text)

    def _add_selected(self) -> None:
        choice = self._current()
        name = choice[7:]
        if self._busy or name not in (self._catalog or ()) or name in self._library():
            return
        if self._save_library([*self._library(), name]):
            self._tabs.select("library")
            self._status.setText("Оболочка добавлена. Нажмите «Применить», чтобы открыть её.")

    def _activate_selected(self) -> None:
        if self._tabs.current() == "library":
            self._open_selected()

    def _open_selected(self) -> None:
        if self._busy or not self._open.isEnabled():
            return
        choice = self._current()
        if choice:
            self._open_choice(choice, automatic=False)
        else:
            self._window.use_standard_shell()
            self.close()

    def open_saved(self) -> None:
        choice = self._window.settings.desktop_shell
        if choice and self._window.saved_shell_starting:
            self._open_choice(choice, automatic=True)

    def _open_choice(self, choice: str, *, automatic: bool) -> None:
        launch = partial(self._launch, choice, automatic)
        self._run(community_ui.load, launch, choice[7:], automatic=automatic)

    def _launch(self, choice: str, automatic: bool, package: ui_packages.UiPackage) -> None:
        settings = self._window.settings
        if not automatic and not self.isVisible():
            return
        if automatic and (
            settings.desktop_shell != choice or not self._window.saved_shell_starting
        ):
            return

        if not automatic and package.missing and not dialogs.confirm(
            self, "Возможности оболочки",
            "Эти функции доступны через стандартный интерфейс:",
            "\n".join(f"• {label}" for label in package.missing),
            action="Использовать оболочку",
        ):
            return

        def remember() -> None:
            if settings.desktop_shell != choice:
                old = settings.desktop_shell
                settings.desktop_shell = choice
                try:
                    settings.save()
                except OSError:
                    settings.desktop_shell = old
                    log.warning("Не удалось сохранить выбранную оболочку", exc_info=True)

        on_ready = partial(self._window.finish_saved_shell_start, True) if automatic else remember
        if start_demo(
            QApplication.instance(), self._window, routes=package.routes, open_webview=True,
            automatic=automatic, on_ready=on_ready, titlebar=package.titlebar,
            dialog_style=package.dialogs,
        ):
            self._status.setText("Открывается оболочка…")
            self.close()

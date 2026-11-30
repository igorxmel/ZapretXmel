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
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QConicalGradient, QLinearGradient, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core import community_ui, ui_packages
from app.ui import dialogs, motion, polish
from app.ui.frameless import TitleBar
from app.ui.theme.tokens import BRAND, COLORS, SPACE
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
            sweep = QConicalGradient(rect.center(), 90)
            sweep.setColorAt(0.0, outline)
            if self._progress < 0.998:
                sweep.setColorAt(max(0.001, self._progress - 0.035), outline)
                outline.setAlpha(0)
                sweep.setColorAt(self._progress, outline)
                sweep.setColorAt(1.0, outline)
            else:
                sweep.setColorAt(1.0, outline)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QBrush(sweep), 1.4))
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


class ShellPicker(QDialog):
    _completed = pyqtSignal(object, object, str)

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._busy = False
        self._catalog: tuple[str, ...] | None = None
        self._completed.connect(self._finished)
        self.setWindowTitle("Оболочки сообщества")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setMinimumSize(460, 350)
        self.resize(540, 410)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        frame = QFrame()
        frame.setObjectName("WindowFrame")
        layout.addWidget(frame)
        shell = QVBoxLayout(frame)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        title = self.windowTitle()
        shell.addWidget(TitleBar(self, title, compact=True, caption=title))

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(*(SPACE["lg"],) * 4)
        body.setSpacing(SPACE["md"])
        shell.addWidget(content, 1)

        heading = QHBoxLayout()
        self._tabs = TabStrip([("library", "Мои оболочки"), ("catalog", "Каталог")])
        self._tabs.changed.connect(self._switch_tab)
        heading.addWidget(self._tabs, 1)
        self._refresh = QPushButton("Обновить")
        self._refresh.setFixedHeight(self._tabs.buttons["catalog"].sizeHint().height())
        self._refresh.setToolTip("Загрузить одобренный каталог GitHub")
        self._refresh.clicked.connect(self._fetch_catalog)
        heading.addWidget(self._refresh)
        body.addLayout(heading)

        self._choices = QListWidget()
        self._choices.setObjectName("ShellList")
        self._choices.setAccessibleName("Мои оболочки")
        self._choices.currentItemChanged.connect(self._update_actions)
        self._choices.itemDoubleClicked.connect(self._activate_selected)
        self._empty_catalog = QLabel()
        self._empty_catalog.setObjectName("ShellEmptyCatalog")
        self._empty_catalog.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_catalog.setWordWrap(True)
        self._list_pages = QStackedWidget()
        self._list_pages.addWidget(self._choices)
        self._list_pages.addWidget(self._empty_catalog)
        body.addWidget(self._list_pages, 1)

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
        self._add = QPushButton("Добавить")
        self._add.setObjectName("Primary")
        self._add.clicked.connect(self._add_selected)
        actions.addWidget(self._add)
        body.addLayout(actions)
        self._switch_tab("library")

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if not self._busy:
            self._tabs.select("library")
        if not event.spontaneous():
            polish.fade_window(self)

    def _switch_tab(self, tab: str) -> None:
        catalog = tab == "catalog"
        self._choices.setAccessibleName("Каталог оболочек" if catalog else "Мои оболочки")
        self._refresh.setVisible(catalog)
        self._add.setVisible(catalog)
        self._remove.setVisible(not catalog)
        self._open.setVisible(not catalog)
        self._reload("" if catalog else self._window.settings.desktop_shell)
        if not catalog:
            self._status.setText("Выбранная оболочка заменяет главное окно программы.")
        elif self._catalog is None:
            self._fetch_catalog()
        else:
            self._catalog_status()

    def _current(self) -> str:
        item = self._choices.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _library(self) -> list[str]:
        return self._window.settings.community_shells

    def _reload(self, selected: str) -> None:
        saved = self._window.settings.desktop_shell
        catalog = self._tabs.current() == "catalog"
        if catalog:
            names = [name for name in self._catalog or () if name not in self._library()]
            entries = [(f"github:{name}", name, "Из каталога GitHub") for name in names]
        else:
            entries = [("", "Стандартный интерфейс", "Основное окно ZapretXmel")]
            entries.extend(
                (f"github:{name}", name, "Из каталога GitHub") for name in self._library()
            )
        self._choices.clear()
        selection = 0
        for index, (choice, title, source) in enumerate(entries):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title} — {source}")
            item.setData(Qt.ItemDataRole.UserRole, choice)
            item.setSizeHint(QSize(0, 57))
            self._choices.addItem(item)
            row = QWidget()
            row.setObjectName("ShellRow")
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(12, 3, 12, 3)
            labels = QVBoxLayout()
            labels.setSpacing(2)
            labels.addWidget(QLabel(title, textFormat=Qt.TextFormat.PlainText))
            subtitle = QLabel(source)
            subtitle.setObjectName("Muted")
            labels.addWidget(subtitle)
            layout.addLayout(labels, 1)
            if not catalog and choice == saved:
                current = QLabel("Основная")
                current.setStyleSheet(f"color: {COLORS['success']};")
                layout.addWidget(current)
            self._choices.setItemWidget(item, row)
            if choice == selected:
                selection = index
        self._choices.setCurrentRow(selection)
        self._list_pages.setCurrentWidget(self._choices if entries else self._empty_catalog)
        self._update_actions()

    def _update_actions(self) -> None:
        choice = self._current()
        self._open.setEnabled(
            not self._busy and self._choices.currentItem() is not None
            and (bool(choice) or bool(self._window.settings.desktop_shell))
        )
        self._remove.setEnabled(not self._busy and choice.startswith("github:"))
        self._refresh.setEnabled(not self._busy)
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
            self._status.setText("Не удалось сохранить список оболочек.")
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
        self._run(community_ui.catalog, self._show_catalog)

    def _show_catalog(self, entries: dict[str, str]) -> None:
        self._catalog = tuple(sorted(entries))
        if self._tabs.current() == "catalog":
            self._reload(self._current())
            self._catalog_status()

    def _message(self, text: str) -> None:
        empty = self._list_pages.currentWidget() is self._empty_catalog
        self._status.setText("" if empty else text)
        if empty:
            self._empty_catalog.setText(text)

    def _catalog_status(self) -> None:
        if not self._catalog:
            text = "В каталоге пока нет пользовательских оболочек."
        elif not self._choices.count():
            text = "Все оболочки из каталога уже добавлены."
        else:
            text = "Выберите оболочку, чтобы добавить её в свой список."
        self._message(text)

    def _add_selected(self) -> None:
        choice = self._current()
        name = choice[7:]
        if self._busy or name not in (self._catalog or ()) or name in self._library():
            return
        if self._save_library([*self._library(), name]):
            self._tabs.select("library")
            self._choices.setCurrentRow(self._choices.count() - 1)
            self._status.setText("Оболочка добавлена. Нажмите «Применить», чтобы открыть её.")

    def _activate_selected(self) -> None:
        if self._tabs.current() == "catalog":
            self._add_selected()
        else:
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
            automatic=automatic, on_ready=on_ready,
        ):
            self._status.setText("Открывается оболочка…")
            self.close()

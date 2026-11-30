"""Выбор оболочки и загрузка одобренного пакета в рабочем потоке."""

from __future__ import annotations

import logging
from contextlib import suppress
from functools import partial
from threading import Thread

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from app.core import community_ui, paths, ui_packages
from app.ui import dialogs
from app.ui.web_demo import show_session, start_demo

log = logging.getLogger(__name__)


def picker_for(window) -> ShellPicker:
    picker = getattr(window, "_shell_picker", None)
    if picker is None:
        picker = window._shell_picker = ShellPicker(window)
    return picker


class ShellPicker(QDialog):
    _completed = pyqtSignal(object, object, str)

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._busy = False
        self._completed.connect(self._finished)
        self.setWindowTitle("Оболочки сообщества")
        self.resize(460, 220)
        layout = QVBoxLayout(self)
        self._choices = QComboBox()
        self._choices.addItem("Пульт · встроенный", "builtin")
        saved = window.settings.desktop_shell
        if saved.startswith("github:"):
            self._add_remote(saved[7:])
        self._choices.setCurrentIndex(max(0, self._choices.findData(saved)))
        layout.addWidget(self._choices)

        self._status = QLabel("Выберите оболочку или загрузите одобренный каталог GitHub.")
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._status)

        self._refresh = QPushButton("Загрузить каталог GitHub")
        self._refresh.clicked.connect(self._fetch_catalog)
        layout.addWidget(self._refresh)
        self._open = QPushButton("Сделать основным интерфейсом")
        self._open.clicked.connect(self._open_selected)
        layout.addWidget(self._open)
        session = QPushButton("Текущий сеанс…")
        session.clicked.connect(self._show_session)
        layout.addWidget(session)
        standard = QPushButton("Использовать стандартный интерфейс")
        standard.clicked.connect(self._use_standard)
        layout.addWidget(standard)

    def _use_standard(self) -> None:
        self._window.use_standard_shell()
        self._status.setText("Выбран стандартный интерфейс.")
        self.close()

    def _show_session(self) -> None:
        if not show_session(self._window):
            self._status.setText("Сеанс не открыт. Выберите оболочку для запуска.")

    def _run(self, function, on_done, *args, automatic: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        self._open.setEnabled(False)
        self._refresh.setEnabled(False)
        self._status.setText("Загрузка с GitHub…")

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
        self._open.setEnabled(True)
        self._refresh.setEnabled(True)
        on_done(result, error)

    def _report_result(self, on_done, automatic: bool, result, error: str) -> None:
        if error:
            self._status.setText(error)
            if automatic:
                log.warning("Сохранённая оболочка недоступна: %s", error)
                self._window.finish_saved_shell_start(False)
        else:
            on_done(result)

    def _fetch_catalog(self) -> None:
        self._run(community_ui.catalog, self._show_catalog)

    def _add_remote(self, name: str) -> None:
        title = "Пульт" if name == "console" else name
        self._choices.addItem(f"{title} · GitHub", f"github:{name}")

    def _show_catalog(self, entries: dict[str, str]) -> None:
        selected = self._choices.currentData()
        while self._choices.count() > 1:
            self._choices.removeItem(1)
        for name in sorted(entries):
            self._add_remote(name)
        self._choices.setCurrentIndex(max(0, self._choices.findData(selected)))
        self._status.setText(f"Оболочек в одобренном каталоге: {len(entries)}.")

    def _open_selected(self) -> None:
        self._open_choice(self._choices.currentData(), automatic=False)

    def open_saved(self) -> None:
        choice = self._window.settings.desktop_shell
        if choice and self._window.saved_shell_starting:
            self._open_choice(choice, automatic=True)

    def _open_choice(self, choice: str, *, automatic: bool) -> None:
        launch = partial(self._launch, choice, automatic)
        if choice == "builtin":
            try:
                package = ui_packages.load_desktop_package(
                    paths.assets_dir() / "web-ui-demo", "console"
                )
            except ui_packages.PackageError as error:
                self._report_result(launch, automatic, None, str(error))
            else:
                launch(package)
        else:
            self._run(community_ui.load, launch, choice[7:], automatic=automatic)

    def _launch(self, choice: str, automatic: bool, package: ui_packages.UiPackage) -> None:
        settings = self._window.settings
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

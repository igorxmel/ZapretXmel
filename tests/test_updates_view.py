"""Подсветка того, что устарело, и галочки «не напоминать».

Нужен QApplication. Поводом стали люди, которые обновляли ядро и считали, что
обновили всё: прокси на соседней кнопке оставался старым, и этого не было видно.
"""

from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QApplication

from app.core import updates
from app.core.config import Settings
from app.core.updater import github
from app.ui.controller import Controller
from app.ui.views.updates import CORE, PROXY, UpdatesView


def _available(what: str, section: str = "updates") -> updates.Available:
    release = github.Release(tag="v9", name="9", body="", published_at="2026-11-01T00:00:00Z")
    return updates.Available(what, "1", "9", section, release)


CORE_UPDATE = _available(updates.CORE)
PROXY_UPDATE = _available(updates.PROXY, "telegram")


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def view(app: QApplication, monkeypatch: pytest.MonkeyPatch) -> UpdatesView:
    monkeypatch.setattr(Settings, "save", lambda _self: None)
    return UpdatesView(Controller(Settings()))


def _alert(view: UpdatesView, source: str) -> bool:
    return view._source_buttons[source].property("alert") is True


def test_outdated_source_is_highlighted(view: UpdatesView) -> None:
    view.set_pending([PROXY_UPDATE])

    assert _alert(view, PROXY)
    assert not _alert(view, CORE)


def test_highlight_goes_after_update(view: UpdatesView) -> None:
    view.set_pending([PROXY_UPDATE])
    view.set_pending([])

    assert not _alert(view, PROXY)


def test_ignored_source_is_not_highlighted(view: UpdatesView) -> None:
    view.set_pending([PROXY_UPDATE])

    view._set_ignored(PROXY, True)

    assert not _alert(view, PROXY)
    assert view.controller.settings.ignored_updates == [PROXY]

    view._set_ignored(PROXY, False)

    assert _alert(view, PROXY)
    assert view.controller.settings.ignored_updates == []


def test_view_opens_the_source_that_needs_updating(view: UpdatesView) -> None:
    """Иначе человек видел актуальное ядро и уходил, не заметив прокси."""
    assert view._source == CORE

    view.show_known_updates([PROXY_UPDATE])

    assert view._source == PROXY
    assert view._source_buttons[PROXY].isChecked()


def test_ignored_source_does_not_steal_the_card(view: UpdatesView) -> None:
    view._set_ignored(PROXY, True)

    view.show_known_updates([PROXY_UPDATE])

    assert view._source == CORE


def test_checkbox_follows_selected_source(view: UpdatesView) -> None:
    view._set_ignored(PROXY, True)

    view._switch_source(PROXY)
    assert view._source_ignore.isChecked()

    view._switch_source(CORE)
    assert not view._source_ignore.isChecked()


def test_core_version_does_not_stay_on_the_proxy_page(view: UpdatesView) -> None:
    view.set_pending([CORE_UPDATE])
    view._switch_source(CORE)
    assert view._row_latest._value.text() != "—"

    view._switch_source(PROXY)

    assert view._row_latest._value.text() == "—"


def test_selected_chip_has_room_for_bold_text(view: UpdatesView) -> None:
    """Выбранная кнопка пишется жирным, и текст в ней обрезался по краям."""
    for button in view._source_buttons.values():
        assert button.minimumWidth() >= button.sizeHint().width()


def test_reminders_skip_ignored_sources() -> None:
    found = [CORE_UPDATE, PROXY_UPDATE]

    assert updates.without_ignored(found, [PROXY]) == [CORE_UPDATE]
    assert updates.without_ignored(found, []) == found


def test_ignored_choice_survives_restart() -> None:
    assert Settings.from_dict({"ignored_updates": [PROXY]}).ignored_updates == [PROXY]
    assert Settings.from_dict({}).ignored_updates == []


def test_shell_app_update_stages_without_requesting_restart(view, monkeypatch):
    from PyQt6.QtCore import QObject, pyqtSignal

    from app.ui import update_service

    class Worker(QObject):
        progress = pyqtSignal(str)
        percent = pyqtSignal(int)
        done = pyqtSignal(str)
        failed = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, _release):
            super().__init__()

        def start(self):
            self.percent.emit(42)
            assert not view.controller.update_service.start(updates.SOURCE_PROXY)
            assert view._app_progress.value() == 42
            self.done.emit("9")
            self.finished.emit()

    monkeypatch.setattr(update_service, "AppUpdateWorker", Worker)
    monkeypatch.setattr(update_service.selfupdate, "newest_here", lambda: "1")
    staged, restarts, progress = [], [], []
    monkeypatch.setattr(view, "_offer_restart", lambda: staged.append(True))
    view.restart_requested.connect(restarts.append)

    service = view.controller.update_service
    assert service.start(
        updates.SOURCE_APP, _available(updates.APP).release,
        origin="shell", observe=progress.append,
    )
    assert staged == [True] and not restarts and not service.busy()
    assert [(state.phase, state.percent, state.version) for state in progress] == [
        ("starting", 0, ""),
        ("running", 42, ""),
        ("done", 100, "9"),
    ]


def test_policy_is_rolled_back_if_saving_fails(view, monkeypatch):
    from dataclasses import replace

    service = view.controller.update_service
    original = service.policy

    def fail(_settings):
        raise OSError("test I/O failure")

    monkeypatch.setattr(Settings, "save", fail)
    with pytest.raises(OSError):
        service.set_policy(replace(original, auto=True, ignored=(PROXY,)))
    assert service.policy == original
    assert not view._auto_box.isChecked()


def test_check_restarts_after_testing_policy_changes(view, monkeypatch):
    from dataclasses import replace

    from PyQt6.QtCore import QObject, pyqtSignal

    from app.ui import update_service

    calls = []

    class Pending(QObject):
        done = pyqtSignal(object)
        failed = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, check):
            super().__init__()
            self.check = check

        def start(self):
            calls.append(self)

    monkeypatch.setattr(update_service, "Task", Pending)
    monkeypatch.setattr(updates, "check_all", lambda testing: [PROXY_UPDATE] if testing else [])
    service = view.controller.update_service
    service.check_all()
    assert service.checking
    service.set_policy(replace(service.policy, testing=True))

    calls[0].done.emit(calls[0].check())
    calls[0].finished.emit()
    assert service.checking and len(calls) == 2 and not service.available

    calls[1].done.emit(calls[1].check())
    calls[1].finished.emit()
    assert not service.checking and service.available == [PROXY_UPDATE]
    assert view._testing.isChecked()

"""Обновление компонентов приложения и состояние выполнения для интерфейсов."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PyQt6.QtCore import QObject, pyqtSignal

from app.core import foreign, paths, telegram, updates
from app.core.updater import github, install, selfupdate
from app.ui.workers import AppUpdateWorker, CoreUpdateWorker, Task, TelegramInstallWorker

if TYPE_CHECKING:
    from app.ui.controller import Controller


@dataclass(frozen=True)
class UpdateState:
    source: str
    origin: str
    phase: Literal["starting", "running", "done", "failed"]
    percent: int = 0
    message: str = ""
    version: str = ""


@dataclass(frozen=True)
class UpdatePolicy:
    auto: bool
    testing: bool
    ignored: tuple[str, ...]


class UpdateService(QObject):
    changed = pyqtSignal(object)
    available_changed = pyqtSignal(object, object)
    check_failed = pyqtSignal(str)
    policy_changed = pyqtSignal(object, object)

    def __init__(self, controller: Controller):
        super().__init__(controller)
        self._controller = controller
        self.available: list[updates.Available] = []
        self.staged_app = ""
        self._checks: dict[str, Task] = {}
        self._state: UpdateState | None = None
        self._observe: Callable[[UpdateState], None] | None = None

    @property
    def policy(self) -> UpdatePolicy:
        settings = self._controller.settings
        return UpdatePolicy(settings.auto_update, settings.testing_builds,
                            tuple(settings.ignored_updates))

    def set_policy(self, policy: UpdatePolicy) -> None:
        previous = self.policy
        if policy == previous:
            return

        settings = self._controller.settings
        settings.auto_update = policy.auto
        settings.testing_builds = policy.testing
        settings.ignored_updates = list(dict.fromkeys(policy.ignored))
        try:
            settings.save()
        except OSError:
            settings.auto_update = previous.auto
            settings.testing_builds = previous.testing
            settings.ignored_updates = list(previous.ignored)
            raise
        self.policy_changed.emit(previous, self.policy)

    @property
    def checking(self) -> bool:
        return "all" in self._checks

    def check_all(self) -> bool:
        testing = self.policy.testing
        def complete(callback, result):
            if self.policy.testing != testing:
                self.check_all()
            else:
                callback(result)

        return self._check(
            "all", lambda: updates.check_all(testing),
            lambda found: complete(self.set_available, found),
            lambda message: complete(self.check_failed.emit, message),
        )

    def check_component(self, source: str, done, failed) -> bool:
        testing = self.policy.testing
        checks = {
            updates.SOURCE_APP: lambda: selfupdate.check(testing=testing),
            updates.SOURCE_CORE: github.latest_release,
            updates.SOURCE_PROXY: telegram.latest_release,
        }
        check = checks.get(source)
        if check is None:
            return False

        def complete(callback, result):
            if source == updates.SOURCE_APP and self.policy.testing != testing:
                self.check_component(source, done, failed)
            else:
                callback(result)

        return self._check(source, check, lambda result: complete(done, result),
                           lambda error: complete(failed, error))

    def _check(self, source, check, done, failed) -> bool:
        if source in self._checks:
            return False
        task = Task(check)
        task.setParent(self)
        self._checks[source] = task

        def complete(callback, result):
            self._checks.pop(source, None)
            callback(result)

        task.done.connect(lambda value: complete(done, value))
        task.failed.connect(lambda message: complete(failed, message))
        task.finished.connect(task.deleteLater)
        task.start()
        return True

    def set_available(self, found: list[updates.Available]) -> None:
        previous = self.available
        self.available = [
            item for item in found
            if not (item.what == updates.APP and item.latest == self.staged_app)
        ]
        self.available_changed.emit(previous, self.available)

    def busy(self, source: str | None = None) -> bool:
        return self._state is not None and (source is None or self._state.source == source)

    def start(
        self,
        source: str,
        release: github.Release | None = None,
        *,
        origin: str = "manual",
        observe: Callable[[UpdateState], None] | None = None,
    ) -> bool:
        if self.busy():
            return False
        if source == updates.SOURCE_APP:
            if paths.uses_protected_core() and getattr(self._controller, "managed_service", False):
                self._controller.require_core_admin()
                return False
            if release is None or (
                origin == "shell" and not github.is_newer(release.version, selfupdate.newest_here())
            ):
                return False
            worker = AppUpdateWorker(release)
        elif source == updates.SOURCE_CORE:
            if getattr(self._controller, "managed_service", False):
                self._controller.require_core_admin()
                return False
            paths.ensure_dirs()
            worker = CoreUpdateWorker(release, paths.core_downloads_dir(), prepare_only=True)
            worker.prepared.connect(self._install_prepared_core)
        elif source == updates.SOURCE_PROXY:
            worker = TelegramInstallWorker()
        else:
            return False

        self._state = UpdateState(source, origin, "starting")
        self._observe = observe
        worker.setParent(self)
        worker.finished.connect(worker.deleteLater)
        worker.progress.connect(self._message)
        worker.percent.connect(self._percent)
        worker.done.connect(self._done)
        worker.failed.connect(self._failed)
        self._publish(self._state)
        try:
            worker.start()
        except (OSError, RuntimeError) as error:
            worker.deleteLater()
            self._failed(str(error))
        return True

    def _install_prepared_core(self, bundle: Path) -> None:
        try:
            if foreign.detect() is not None:
                self._failed("Остановите чужую установку перед обновлением ядра.")
                return
            self._controller.stop()
            self._message("Установка новой версии…")
            task = Task(install.install_prepared_core, bundle)
            task.setParent(self)
            task.done.connect(self._done)
            task.failed.connect(self._failed)
            task.finished.connect(task.deleteLater)
            task.start()
        except (OSError, RuntimeError) as error:
            self._failed(str(error))

    def _publish(self, state: UpdateState) -> None:
        observe = self._observe
        if state.phase in ("done", "failed"):
            self._state = None
            self._observe = None
        else:
            self._state = state
        if observe is not None:
            observe(state)
        self.changed.emit(state)

    def _message(self, message: str) -> None:
        if self._state is not None:
            self._publish(replace(self._state, phase="running", message=message))

    def _percent(self, percent: int) -> None:
        if self._state is not None:
            self._publish(replace(self._state, phase="running", percent=percent))

    def _done(self, version: str) -> None:
        if self._state is not None:
            self._publish(replace(self._state, phase="done", percent=100, version=version))

    def _failed(self, message: str) -> None:
        if self._state is not None:
            self._publish(replace(self._state, phase="failed", message=message))

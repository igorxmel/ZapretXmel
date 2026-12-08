"""Холодный старт Shell API: все GET/POST маршруты на свежем MainWindow без открытия вкладок."""

from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QFileDialog

from app import __version__
from app.core import autostart, hosts, paths, shortcut, updates
from app.core.config import Settings
from app.core.probe import dpi
from app.ui import dialogs, motion, shell_api
from app.ui.shell import MainWindow
from app.ui.views import autopick as autopick_view_mod
from app.ui.views import diagnostics as diagnostics_view_mod
from app.ui.web_demo import API, API_GET, API_POST, DemoServer, UiApi


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _pump_until(app: QApplication, done: threading.Event, timeout: float = 6.0) -> None:
    deadline = time.monotonic() + timeout
    while not done.is_set():
        app.processEvents()
        if time.monotonic() >= deadline:
            pytest.fail("HTTP-запрос к оболочке не завершился вовремя")
        time.sleep(0.005)
    app.processEvents()


def _http_call(
    app: QApplication,
    server: DemoServer,
    method: str,
    action: str,
    body: bytes | dict | None = None,
    *,
    authorized: bool = True,
) -> tuple[int, dict]:
    outcome: dict = {}
    done = threading.Event()

    def worker() -> None:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            headers = {"Host": server.host}
            if authorized:
                headers["Authorization"] = f"Bearer {server.token}"
            raw: bytes | None = None
            if method == "POST":
                headers["Origin"] = server.origin
                headers["Content-Type"] = "application/json"
                if isinstance(body, bytes):
                    raw = body
                elif body is not None:
                    raw = json.dumps(body).encode("utf-8")
                else:
                    raw = b"{}"
            conn.request(method, f"{API}/{action}", body=raw, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            outcome["status"] = resp.status
            outcome["json"] = json.loads(data.decode("utf-8")) if data else {}
        except Exception as exc:  # noqa: BLE001
            outcome["exc"] = exc
        finally:
            conn.close()
            done.set()

    threading.Thread(target=worker, daemon=True).start()
    _pump_until(app, done)
    if "exc" in outcome:
        raise outcome["exc"]
    return outcome["status"], outcome["json"]


def _pump_operation(app: QApplication, server: DemoServer, op_id: int) -> dict:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status, data = _http_call(app, server, "GET", "operation-status")
        assert status == 200
        op = data.get("operation")
        if op and op.get("id") == op_id and op.get("state") not in {"waiting", "running"}:
            return op
        app.processEvents()
        time.sleep(0.02)
    pytest.fail(f"Операция {op_id} не завершилась вовремя")


@pytest.fixture
def cold_shell(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Поднимает MainWindow/UiApi/DemoServer без единого показа окна и вкладок."""
    core_dir = tmp_path / "core"
    data_dir = tmp_path / "data"
    logs_dir = tmp_path / "logs"
    backups_dir = tmp_path / "backups"
    downloads_dir = tmp_path / "downloads"
    history_dir = tmp_path / "history"
    for folder in (data_dir, logs_dir, backups_dir, downloads_dir, history_dir):
        folder.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(paths, "install_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "core_dir", lambda: core_dir)
    monkeypatch.setattr(paths, "data_dir", lambda: data_dir)
    monkeypatch.setattr(paths, "logs_dir", lambda: logs_dir)
    monkeypatch.setattr(paths, "backups_dir", lambda: backups_dir)
    monkeypatch.setattr(paths, "downloads_dir", lambda: downloads_dir)
    monkeypatch.setattr(paths, "history_dir", lambda: history_dir)
    monkeypatch.setattr(paths, "config_file", lambda: data_dir / "settings.json")
    monkeypatch.setattr(hosts, "hosts_path", lambda: tmp_path / "hosts")

    monkeypatch.setattr(shortcut, "exists", lambda _where="desktop": False)
    monkeypatch.setattr(shortcut, "create", lambda *_a, **_kw: True)
    monkeypatch.setattr(shortcut, "remove", lambda *_a, **_kw: True)
    monkeypatch.setattr(autostart, "enabled", lambda: False)
    monkeypatch.setattr(autostart, "set_enabled", lambda _enabled: True)

    monkeypatch.setattr(MainWindow, "_first_run", lambda _self: None)
    monkeypatch.setattr("app.ui.shell.ActivationListener.start", lambda _self: None)
    monkeypatch.setattr("app.ui.shell.Controller.start_polling", lambda _self: None)
    monkeypatch.setattr("app.ui.shell.Controller.poll", lambda _self: None)
    monkeypatch.setattr("app.ui.shell.Controller.refresh", lambda self: self.status)

    settings = Settings(
        first_run_done=True,
        last_seen_version=__version__,
        ignored_updates=list(updates.ALL_SOURCES),
    )
    window = MainWindow(settings)
    # Имитируем активный сеанс веб-оболочки; вкладки при этом НЕ открывались.
    api = UiApi(window)
    server = DemoServer({}, api.call)
    window._web_ui_session = (object(), lambda: None)
    server.start()

    yield SimpleNamespace(
        app=qapp,
        window=window,
        api=api,
        server=server,
        tmp_path=tmp_path,
        core_dir=core_dir,
        data_dir=data_dir,
        logs_dir=logs_dir,
    )

    api.closed = True
    api.actions.close()
    window._web_ui_session = None
    server.close()
    window._quitting = True
    window.close()
    qapp.processEvents()


def test_all_get_routes_cold_start_fresh_state(cold_shell) -> None:
    """Все GET-маршруты на холодном MainWindow с пустым состоянием возвращают 200 и JSON dict."""
    for action in sorted(API_GET):
        status, data = _http_call(cold_shell.app, cold_shell.server, "GET", action)
        assert status == 200, f"GET {action} вернул {status}: {data}"
        assert isinstance(data, dict), f"GET {action} вернул не dict"


def test_all_get_routes_with_locked_hosts_and_foreign_install(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET-маршруты не падают при заблокированном hosts и чужой установке."""
    locked = cold_shell.tmp_path / "locked_hosts"
    locked.write_text("127.0.0.1 localhost\n", encoding="utf-8")

    def deny_read_text(*_a, **_kw):
        raise PermissionError("blocked by antivirus")

    monkeypatch.setattr(hosts, "_read", lambda: (_ for _ in ()).throw(hosts.HostsLocked()))
    cold_shell.window.controller.status.foreign_install = str(cold_shell.tmp_path / "other")

    for action in sorted(API_GET):
        status, data = _http_call(cold_shell.app, cold_shell.server, "GET", action)
        assert status == 200, f"GET {action} (locked hosts / foreign) вернул {status}: {data}"
        assert isinstance(data, dict)


def test_all_post_routes_empty_and_invalid_payloads_never_500(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Все POST-маршруты с {} и невалидными payload'ами никогда не возвращают 500."""
    # Мокаем диалоги, потоки и внешние вызовы, чтобы не запускать реальные процессы/сеть.
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: False)
    monkeypatch.setattr(QFileDialog, "exec", lambda _self: 0)
    monkeypatch.setattr(shell_api.QTimer, "singleShot", lambda _ms, _cb: None)
    monkeypatch.setattr(
        cold_shell.window.controller,
        "update_service",
        SimpleNamespace(
            policy=SimpleNamespace(auto=False, testing=False, ignored=()),
            available=[],
            checking=False,
            busy=lambda *_a, **_kw: False,
            check_all=lambda: True,
            set_policy=lambda _p: None,
            start=lambda *_a, **_kw: False,
        ),
    )
    monkeypatch.setattr(
        diagnostics_view_mod.Task,
        "start",
        lambda self: None,
    )
    monkeypatch.setattr(
        "app.ui.views.controls.QuickCheckWorker.start",
        lambda self: None,
    )
    monkeypatch.setattr(
        "app.ui.views.strategies.Task.start",
        lambda self: None,
    )
    monkeypatch.setattr(
        shell_api.community,
        "catalog",
        lambda: [],
    )
    monkeypatch.setattr(
        shell_api.ipset,
        "update_list",
        lambda: 0,
    )
    monkeypatch.setattr(
        shell_api.telegram,
        "new_secret",
        lambda: "0" * 32,
    )

    invalid_payloads = [
        {},
        {
            "name": 123,
            "id": {"nested": "bad"},
            "enabled": 1,
            "mode": "invalid-mode",
            "values": {"unknownKey": True},
            "action": "unknown-action",
            "host": 42,
            "component": "unknown",
            "provider": "unknown",
            "direction": "sideways",
            "scale": True,
            "source": "unknown",
            "limit": True,
            "entries": [123, "bad\nline"],
            "section": "../secret",
            "command": "../secret",
            "item": "unknown-item",
            "kind": "unknown-kind",
            "slot": "unknown-slot",
            "style": "unknown-style",
            "family": 999,
            "clear": "yes",
            "autoUpdate": 1,
            "testingBuilds": "true",
            "ignoredUpdates": ["bad"],
            "tcpRange": "invalid",
            "udpRange": 123,
            "services": [123],
            "problem": 123,
            "model": "../../etc/passwd",
            "minHits": True,
            "text": 123,
        },
        {
            "values": {"probeTimeout": True, "probeParallel": -5},
            "limit": 0,
            "scale": -1.0,
            "enabled": "true",
            "create": 1,
            "addresses": ["not-an-ip"],
            "tcpPorts": [True],
            "udpPorts": [70000],
        },
    ]

    for action in sorted(API_POST):
        for payload in invalid_payloads:
            # Сбрасываем возможную отложенную операцию между шагами
            with cold_shell.api.actions._operation_lock:
                cold_shell.api.actions._operation = None
            status, data = _http_call(cold_shell.app, cold_shell.server, "POST", action, payload)
            assert status in {200, 400, 404, 409}, (
                f"POST {action} с {payload!r} вернул {status}: {data}"
            )
            assert status != 500, f"POST {action} упал с 500 на {payload!r}: {data}"


def test_nonfinite_json_and_large_payload_limits(cold_shell, monkeypatch) -> None:
    """NaN/Infinity отклоняются с 400, а длинный problem (>4096 байт) проходит лимит."""
    for bad in (b'{"scale": NaN}', b'{"scale": Infinity}', b'{"limit": -Infinity}'):
        status, _ = _http_call(cold_shell.app, cold_shell.server, "POST", "set-ui-scale", bad)
        assert status == 400

    monkeypatch.setattr(cold_shell.api.actions, "_choose_file", lambda *_a, **_kw: None)
    long_problem = "Проблема с соединением " * 120  # > 5000 байт UTF-8, < 3000 символов
    assert len(long_problem) <= 3000
    assert len(long_problem.encode("utf-8")) > 4096
    status, data = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "export-diagnostics",
        {"problem": long_problem},
    )
    assert status == 200 and "operationId" in data
    operation = _pump_operation(cold_shell.app, cold_shell.server, data["operationId"])
    assert operation["state"] == "cancelled"


def test_cold_start_autopick_services_and_dpi(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start-autopick работает на холодном MainWindow в режимах services, subset и dpi."""
    core_dir = cold_shell.core_dir
    (core_dir / "utils").mkdir(parents=True, exist_ok=True)
    (core_dir / "general.bat").write_text(
        "@echo off\nwinws.exe --wf-tcp=443 --dpi-desync=fake\n",
        encoding="utf-8",
    )
    (core_dir / "utils" / "targets.txt").write_text(
        '### YouTube\nYouTube = "https://www.youtube.com"\n',
        encoding="utf-8",
    )
    cold_shell.window.controller.status.core_present = True

    started_calls: list[tuple[str, list[str], int, bool]] = []

    class FakeAutoPickWorker:
        def __init__(self, specs, mode="services", chosen=None, dpi_targets=None, **_kw):
            started_calls.append((
                mode, [s.name for s in (chosen or [])], len(dpi_targets or []),
                _kw.get("tune", False),
            ))
            self.progress = SimpleNamespace(connect=lambda _cb: None)
            self.strategy_done = SimpleNamespace(connect=lambda _cb: None)
            self.done = SimpleNamespace(connect=lambda _cb: None)
            self.failed = SimpleNamespace(connect=lambda _cb: None)

        def start(self) -> None:
            pass

        def cancel(self) -> None:
            pass

    monkeypatch.setattr(autopick_view_mod, "AutoPickWorker", FakeAutoPickWorker)
    monkeypatch.setattr(autopick_view_mod.vpn, "detect_fast", lambda: None)
    monkeypatch.setattr(
        dpi, "load_suite", lambda: [dpi.DpiTarget("1", "Test", "US", "example.com")],
    )
    # Выполняем _start_now синхронно при _start
    monkeypatch.setattr(
        autopick_view_mod.QTimer,
        "singleShot",
        lambda _ms, cb: cb(),
    )

    # 1. Холодный старт в режиме services с конкретным списком
    status, data = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "start-autopick",
        {"mode": "services", "services": ["YouTube"]},
    )
    assert status == 200 and data == {"accepted": True}
    assert started_calls[-1][0] == "services"
    assert started_calls[-1][1] == ["YouTube"]

    # Сброс флага picking, чтобы проверить следующий режим
    cold_shell.window.views["autopick"]._set_running(False)

    assert not started_calls[-1][3]
    status, data = _http_call(
        cold_shell.app, cold_shell.server, "POST", "start-autopick",
        {"mode": "services", "services": ["YouTube"], "adaptive": True},
    )
    assert status == 200 and data == {"accepted": True}
    assert started_calls[-1][3]
    cold_shell.window.views["autopick"]._set_running(False)

    status, _ = _http_call(
        cold_shell.app, cold_shell.server, "POST", "start-autopick",
        {"mode": "dpi", "adaptive": True},
    )
    assert status == 400

    # 2. Режим dpi (также проверяем синхронный Task для dpi.load_suite)
    class SyncTask:
        def __init__(self, func, *args, **kwargs):
            self._func = func
            self._args = args
            self._kwargs = kwargs
            self._done_cb = []
            self._fail_cb = []
            self.done = SimpleNamespace(connect=self._done_cb.append)
            self.failed = SimpleNamespace(connect=self._fail_cb.append)

        def start(self) -> None:
            res = self._func(*self._args, **self._kwargs)
            for cb in self._done_cb:
                cb(res)

    monkeypatch.setattr(autopick_view_mod, "Task", SyncTask)
    status, data = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "start-autopick",
        {"mode": "dpi"},
    )
    assert status == 200 and data == {"accepted": True}
    assert started_calls[-1][0] == "dpi"


def test_autopick_refreshes_services_after_core_install(cold_shell, monkeypatch) -> None:
    view = cold_shell.window.views["autopick"]
    status = cold_shell.window.controller.status
    started = []
    monkeypatch.setattr(
        view, "_start",
        lambda *, shell, adaptive: started.append(
            [service.name for service in view._selected_services()],
        ),
    )
    status.core_present = False
    assert _http_call(cold_shell.app, cold_shell.server, "POST", "start-autopick", {})[0] == 409

    # Start with the controls already built, as they can be in the native window.
    view._rebuild_chips()
    targets = cold_shell.core_dir / "utils" / "targets.txt"
    targets.parent.mkdir(parents=True)
    targets.write_text(
        '### NewService\nNewService = "https://example.com"\n', encoding="utf-8",
    )
    (cold_shell.core_dir / "general.bat").write_text(
        "@echo off\nwinws.exe --wf-tcp=443 --dpi-desync=fake\n", encoding="utf-8",
    )
    status.core_present = True
    assert _http_call(
        cold_shell.app, cold_shell.server, "POST", "start-autopick",
        {"mode": "services", "services": ["NewService"]},
    ) == (200, {"accepted": True})
    assert started == [["NewService"]]


def test_cold_start_critical_flows_succeed(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Критические сценарии: диагностика, логи, списки, настройки прокси и приложения."""
    # 1. run-diagnostics
    monkeypatch.setattr(diagnostics_view_mod.Task, "start", lambda self: None)
    status, data = _http_call(cold_shell.app, cold_shell.server, "POST", "run-diagnostics", {})
    assert status == 200 and data == {"accepted": True}
    cold_shell.window.views["diagnostics"]._task = None

    # 2. run-network-diagnostics
    status, data = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "run-network-diagnostics",
        {"action": "connection", "host": "https://example.org/test"},
    )
    assert status == 200 and data == {"accepted": True}
    status, net_state = _http_call(cold_shell.app, cold_shell.server, "GET", "network-diagnostics")
    assert status == 200 and "running" in net_state

    # 3. read-logs (app, proxy, engine)
    (cold_shell.logs_dir / "app.log").write_text(
        "INFO started\nsecret=0123456789abcdef0123456789abcdef\n",
        encoding="utf-8",
    )
    for src in ("app", "proxy", "engine"):
        status, logs_data = _http_call(
            cold_shell.app,
            cold_shell.server,
            "POST",
            "read-logs",
            {"source": src, "limit": 50},
        )
        assert status == 200 and logs_data["source"] == src
        assert isinstance(logs_data["lines"], list)
    assert "0123456789abcdef" not in "\n".join(
        _http_call(
            cold_shell.app, cold_shell.server, "POST", "read-logs", {"source": "app"},
        )[1]["lines"]
    )

    # 4. save-list & read-list
    status, saved_list = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "save-list",
        {"id": "list-general-user.txt", "entries": ["example.com", "sub.example.org"]},
    )
    assert status == 200
    assert saved_list["entries"] == ["example.com", "sub.example.org"]

    # 5. set-proxy-settings
    status, proxy_cfg = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "set-proxy-settings",
        {"values": {"port": 2443, "verbose": True}},
    )
    assert status == 200 and proxy_cfg["values"]["port"] == 2443
    assert "secret" not in proxy_cfg["values"]

    # 6. set-app-settings (валидные и bool-вместо-int)
    status, bad_app = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "set-app-settings",
        {"values": {"probeTimeout": True}},
    )
    assert bad_app and status == 400
    status, app_cfg = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "set-app-settings",
        {"values": {"probeTimeout": 10, "watchEnabled": False}},
    )
    assert status == 200 and app_cfg["probeTimeout"] == 10 and app_cfg["watchEnabled"] is False


def test_save_profile_record_validation_keeps_recording_running(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка валидации save-profile-record не должна останавливать активный таймер записи."""
    actions = cold_shell.api.actions
    program = shell_api.appprofile.Program("C:/Example/app.exe", "Example", (101,))
    monkeypatch.setattr(shell_api.appprofile, "running_programs", lambda: [program])
    monkeypatch.setattr(shell_api.appprofile, "pids_of", lambda _exe: {101})
    monkeypatch.setattr(
        shell_api.appprofile, "Recorder", lambda _p, exe="": SimpleNamespace(seen={}),
    )
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: True)

    status, apps_resp = _http_call(cold_shell.app, cold_shell.server, "GET", "record-apps")
    assert status == 200
    app_id = apps_resp["apps"][0]["id"]

    status, started = _http_call(
        cold_shell.app, cold_shell.server, "POST", "start-profile-record", {"id": app_id},
    )
    assert status == 200
    op = _pump_operation(cold_shell.app, cold_shell.server, started["operationId"])
    assert op["state"] == "done"

    # Попытка сохранить с невалидным minHits=True -> 400, но запись всё ещё идёт
    status, _ = _http_call(
        cold_shell.app,
        cold_shell.server,
        "POST",
        "save-profile-record",
        {"name": "MyGame", "minHits": True},
    )
    assert status == 400
    assert actions.profile_record({})["running"] is True


def test_set_hosts_locked_surfaces_antivirus_message(
    cold_shell, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HostsLocked переводит операцию set-hosts в failed с понятным текстом, без 500."""
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: True)
    monkeypatch.setattr(hosts, "fetch_upstream", lambda: "127.0.0.1 example.com\n")
    monkeypatch.setattr(hosts, "apply", lambda _s: (_ for _ in ()).throw(hosts.HostsLocked()))

    status, started = _http_call(
        cold_shell.app, cold_shell.server, "POST", "set-hosts", {"enabled": True},
    )
    assert status == 200
    op = _pump_operation(cold_shell.app, cold_shell.server, started["operationId"])
    assert op["state"] == "failed"
    assert "hosts" in op["error"]


def test_closed_session_returns_409_instead_of_runtime_error(cold_shell) -> None:
    """Закрытие UiApi после отзыва сессии возвращает 409, а не 500 RuntimeError."""
    cold_shell.api.closed = True
    cold_shell.api.actions.close()
    status, data = _http_call(cold_shell.app, cold_shell.server, "GET", "state")
    assert status == 409
    assert "Сеанс" in data["error"]


def test_navigation_mark_stays_on_current_page_after_window_reopens(cold_shell):
    window = cold_shell.window
    window.show()
    cold_shell.app.processEvents()
    window.navigate("settings")
    window.hide()
    window.show()
    cold_shell.app.processEvents()
    assert window._stack.currentWidget() is window.views["settings"]
    assert window._nav_buttons["settings"].isChecked()
    assert window._sidebar.get_mark_y() == window._nav_buttons["settings"].y()


def test_dashboard_remembers_ai_dns_consent_across_toggles(cold_shell, monkeypatch):
    from app.core import ai_dns

    view = cold_shell.window.views["dashboard"]
    calls = []
    answers = iter((False, True))
    monkeypatch.setattr(motion, "duration", lambda _ms: 0)
    monkeypatch.setattr(cold_shell.window.controller, "require_core_admin", lambda: True)
    monkeypatch.setattr(hosts, "ai_enabled", lambda: bool(calls and calls[-1]))
    monkeypatch.setattr(hosts, "status", lambda: SimpleNamespace(readable=True))
    monkeypatch.setattr(dialogs, "confirm_ai_dns", lambda *_args: next(answers))

    def apply(enabled):
        calls.append(enabled)
        return 0, ()

    monkeypatch.setattr(ai_dns, "set_enabled", apply)
    view._reload_ai_dns()
    view._toggle_ai_dns()
    assert not calls and not Settings.load().ai_dns_confirmed

    for enabled in (True, False, True):
        view._toggle_ai_dns()
        deadline = time.monotonic() + 3
        while view._ai_dns_task is not None and time.monotonic() < deadline:
            cold_shell.app.processEvents()
            time.sleep(0.005)
        assert view._ai_dns_task is None and calls[-1] == enabled
        assert view._ai_dns.button.isEnabled()
        assert Settings.load().ai_dns_confirmed
    assert calls == [True, False, True]

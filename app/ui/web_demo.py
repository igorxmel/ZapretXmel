"""Локальный HTTP-канал для встроенной демонстрационной оболочки."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import monotonic

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout

from app.core import paths, strategies, ui_packages, webview_launch
from app.ui.shell_api import (
    LIST_LIMIT,
    READ_ACTIONS,
    UNGUARDED_ACTIONS,
    WRITE_ACTIONS,
    ApiError,
    ShellActions,
)

log = logging.getLogger(__name__)
API = f"/api/v{ui_packages.API_VERSION}"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'; worker-src 'none'"
)


API_GET = {"state", "strategies", "preferences", *READ_ACTIONS}
API_POST = {"select-strategy", "set-bypass", "set-proxy", *WRITE_ACTIONS}


class UiApi(QObject):
    """Публичные данные и команды. Контроллер вызывается только в потоке Qt."""

    requested = pyqtSignal(str, object, object)

    def __init__(self, window, dialog_style: dict[str, str | int] | None = None):
        super().__init__(window)
        self.window = window
        self.actions = ShellActions(window, dialog_style)
        self.closed = False
        self.requested.connect(self._dispatch)

    def call(self, action: str, payload: dict) -> dict:
        if self.closed:
            raise ApiError(409, "Сеанс оболочки завершён.")
        result: Future[dict] = Future()
        try:
            self.requested.emit(action, payload, result)
        except RuntimeError as error:
            raise ApiError(409, "Сеанс оболочки завершён.") from error
        try:
            return result.result(timeout=5)
        except TimeoutError as error:
            result.cancel()
            raise ApiError(503, "Приложение занято. Проверьте состояние.") from error

    @pyqtSlot(str, object, object)
    def _dispatch(self, action: str, payload: dict, result: Future) -> None:
        if not result.set_running_or_notify_cancel():
            return
        try:
            if self.closed:
                raise ApiError(409, "Сеанс оболочки завершён.")
            result.set_result(self.execute(action, payload))
        except Exception as error:  # noqa: BLE001 — отдаём ошибку HTTP-потоку
            result.set_exception(error)

    def execute(self, action: str, payload: dict) -> dict:
        controller = self.window.controller
        state = controller.status
        idle = (
            self.window._program_idle() and not controller.picking
            and not self.actions.operation_busy
        )
        if action in READ_ACTIONS:
            return READ_ACTIONS[action](self.actions, payload)
        if action in UNGUARDED_ACTIONS:
            return WRITE_ACTIONS[action](self.actions, payload)
        if action == "state":
            return {
                "api": ui_packages.API_VERSION,
                "core": state.core_present,
                "bypass": state.is_active,
                "paused": bool(state.vpn_paused),
                "strategyCount": state.strategy_count,
                "strategy": state.selected_strategy,
                "activeStrategy": state.active_strategy,
                "proxyInstalled": state.telegram_installed,
                "proxy": state.telegram_running,
                "proxyConnected": state.telegram_connected,
                "busy": not idle,
                "externalInstall": bool(state.foreign_install),
            }
        if action == "strategies":
            return {"strategies": [item.name for item in strategies.load_all()]}
        if action == "preferences":
            settings = controller.settings
            return {"theme": settings.theme, "compactMode": settings.compact_mode}
        if not idle:
            raise ApiError(409, "Дождитесь окончания текущей операции.")
        if action in WRITE_ACTIONS:
            return WRITE_ACTIONS[action](self.actions, payload)
        if action == "select-strategy":
            name = payload.get("name")
            if not isinstance(name, str) or not any(
                spec.name == name for spec in strategies.load_all()
            ):
                raise ApiError(400, "Стратегия отсутствует.")
            try:
                controller.select_strategy(name)
            except OSError as error:
                raise ApiError(500, "Не удалось сохранить выбранную стратегию.") from error
        elif action in {"set-bypass", "set-proxy"}:
            enabled = payload.get("enabled")
            if type(enabled) is not bool:
                raise ApiError(400, "Укажите enabled как true или false.")
            if action == "set-bypass":
                if state.foreign_install or not state.core_present:
                    raise ApiError(409, "Управление обходом доступно во встроенном окне.")
                if enabled and not state.is_active and not state.vpn_paused:
                    controller.start()
                elif not enabled and state.vpn_paused:
                    controller.cancel_vpn_pause()
                elif not enabled and state.is_active:
                    controller.stop()
            elif not state.telegram_installed:
                raise ApiError(409, "Сначала установите Telegram-прокси во встроенном окне.")
            elif controller._telegram_task is not None and controller._telegram_task.isRunning():
                raise ApiError(409, "Прокси ещё переключается.")
            elif enabled != state.telegram_running:
                controller.toggle_telegram()
        else:
            raise ApiError(404, "Команда отсутствует.")
        return {"accepted": True}


class DemoServer(HTTPServer):
    """Сервер одного сеанса, доступный через IPv4 loopback."""

    def __init__(self, routes: dict[str, tuple[str, bytes]], call: Callable[[str, dict], dict],
                 titlebar: ui_packages.TitlebarStyle | None = None):
        self.routes = routes
        self.titlebar = titlebar or {}
        self.call = call
        self.token = secrets.token_urlsafe(32)
        self.claimed = False
        self.host_seen = 0.0
        self.host_fault = ""
        self.host_closed = threading.Event()
        self.host_return = threading.Event()
        self.launch_ticket = secrets.token_urlsafe(32)
        self.launch_deadline = monotonic() + 20
        self.connected = threading.Event()
        self.revoked = threading.Event()
        super().__init__(("127.0.0.1", 0), DemoRequest)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address

    def start(self) -> None:
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.shutdown()
        self.server_close()


class DemoRequest(BaseHTTPRequestHandler):
    server: DemoServer

    def log_message(self, *_args) -> None:
        """Адрес сеанса и заголовки не попадают в журнал."""

    def _send(self, status: int, mime: str, body: bytes) -> None:
        self.send_response(status)
        content_type = mime if mime.startswith("image/") else f"{mime}; charset=utf-8"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "fullscreen=()")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, "application/json", json.dumps(value, allow_nan=False).encode("utf-8"))

    @staticmethod
    def _reject_json_constant(constant: str) -> None:
        raise ValueError(f"Недопустимое JSON-значение: {constant}")

    def _local_request(self, *, write: bool = False) -> bool:
        if self.server.revoked.is_set():
            self._json(410, {"error": "Сеанс завершён."})
            return False
        origin = self.headers.get("Origin")
        valid = self.headers.get("Host") == self.server.host and (
            origin == self.server.origin or (origin is None and not write)
        )
        if not valid:
            self._json(403, {"error": "Источник запроса отклонён."})
        return valid

    def _authorized(self) -> bool:
        token = self.headers.get("Authorization", "").encode("utf-8")
        if secrets.compare_digest(token, f"Bearer {self.server.token}".encode("ascii")):
            return True
        self._json(401, {"error": "Откройте адрес из окна ZapretXmel."})
        return False

    def _call(self, action: str, payload: dict) -> None:
        try:
            response = self.server.call(action, payload)
            body = json.dumps(response, allow_nan=False).encode("utf-8")
        except ApiError as error:
            self._json(error.status, {"error": str(error)})
        except Exception:  # noqa: BLE001 — внутренние сведения не передаются в браузер
            log.exception("Ошибка выполнения команды оболочки %s", action)
            self._json(500, {"error": "Команда завершилась ошибкой."})
        else:
            self._send(200, "application/json", body)
            if action == "state":
                self.server.connected.set()

    def do_GET(self) -> None:  # noqa: N802 — метод HTTPServer
        if not self._local_request():
            return
        if self.path in self.server.routes:
            mime, body = self.server.routes[self.path]
            self._send(200, mime, body)
        elif self.path.startswith(f"{API}/") and self.path[len(API) + 1:] in API_GET:
            if self._authorized():
                self._call(self.path.rsplit("/", 1)[1], {})
        else:
            self._json(404, {"error": "Страница отсутствует."})

    def do_POST(self) -> None:  # noqa: N802 — метод HTTPServer
        if not self._local_request(write=True):
            return
        if self.path == f"{API}/claim-session":
            self._claim_session()
            return
        if self.path in {f"{API}/host-{event}" for event in (
            "ping", "closed", "return", "high-load", "renderer-fault",
        )}:
            self._host_status()
            return
        if not self._authorized():
            return
        action = self.path[len(API) + 1:]
        if not self.path.startswith(f"{API}/") or action not in API_POST:
            # A bounded, authenticated body must be drained before closing the socket.
            # Otherwise Winsock may reset the connection before the client reads the 404.
            with suppress(ValueError, OSError):
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= 4096:
                    self.rfile.read(length)
            self._json(404, {"error": "Команда отсутствует."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            large_actions = {
                "save-list", "parse-list", "save-profile",
                "run-ai-diagnostics", "export-diagnostics", "set-proxy-settings",
            }
            limit = LIST_LIMIT if action in large_actions else 4096
            if not 0 < length <= limit:
                raise ValueError
            raw = self.rfile.read(length)
            if self.headers.get_content_type() != "application/json" or len(raw) != length:
                raise ValueError
            payload = json.loads(raw, parse_constant=self._reject_json_constant)
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, OSError):
            self._json(400, {"error": "Ожидается JSON-объект допустимого размера."})
        else:
            self._call(action, payload)


    def _host_status(self) -> None:
        header = self.headers.get("Authorization", "").encode("utf-8")
        expected = f"Bearer {self.server.launch_ticket}".encode("ascii")
        if not self.server.claimed or not secrets.compare_digest(header, expected):
            self._json(401, {"error": "Нужен ключ окна WebView2."})
            return
        if self.path == f"{API}/host-closed":
            self.server.host_closed.set()
        elif self.path == f"{API}/host-return":
            self.server.host_return.set()
        elif self.path == f"{API}/host-high-load":
            self.server.host_fault = "Оболочка долго нагружала процессор."
        elif self.path == f"{API}/host-renderer-fault":
            self.server.host_fault = "WebView2 перестал отвечать."
        self.server.host_seen = monotonic()
        self._json(200, {})

    def _claim_session(self) -> None:
        header = self.headers.get("Authorization", "").encode("utf-8")
        expected = f"Bearer {self.server.launch_ticket}".encode("ascii")
        if (
            not self.server.claimed
            and monotonic() < self.server.launch_deadline
            and secrets.compare_digest(header, expected)
        ):
            self.server.claimed = True
            self._json(200, {
                "url": f"{self.server.origin}/#{self.server.token}",
                "titlebar": self.server.titlebar,
            })
        else:
            self._json(401, {"error": "Одноразовый ключ уже использован или истёк."})


def show_session(window) -> bool:
    session = getattr(window, "_web_ui_session", None)
    if session is None:
        return False
    dialog, _ = session
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return True


def leave_desktop_shell(window) -> None:
    if getattr(window, "_web_ui_desktop", False):
        _, stop = window._web_ui_session
        stop()


def start_demo(
    app, window, *, routes=None, open_webview: bool = False,
    automatic: bool = False, on_ready: Callable[[], None] | None = None,
    package_name: str = "console", preview: bool = False,
    titlebar: ui_packages.TitlebarStyle | None = None,
    dialog_style: dict[str, str | int] | None = None,
) -> bool:
    def report_error(message: str) -> None:
        if automatic:
            log.warning("Основная оболочка недоступна: %s", message)
            window.finish_saved_shell_start(False)
        else:
            from app.ui import dialogs

            dialogs.tell(window, "Оболочки сообщества", message)

    api = UiApi(window, dialog_style)
    try:
        if routes is None:
            routes = ui_packages.load_package(paths.assets_dir() / "web-ui-demo", package_name)
        server = DemoServer(routes, api.call, titlebar)
    except ui_packages.PackageError as error:
        api.deleteLater()
        report_error(str(error))
        return False
    except OSError:
        api.deleteLater()
        report_error("Не удалось открыть локальный канал.")
        return False

    previous = getattr(window, "_web_ui_session", None)
    if previous is not None:
        _, stop = previous
        stop()
    server.start()

    dialog = QDialog(window)
    dialog.setWindowTitle("Сеанс оболочки ZapretXmel")
    dialog.resize(580, 140)
    layout = QVBoxLayout(dialog)
    status = QLabel("Скопируйте адрес и откройте его в браузере.")
    status.setWordWrap(True)
    layout.addWidget(status)
    address = QLineEdit(f"{server.origin}/#{server.token}")
    address.setReadOnly(True)
    layout.addWidget(address)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    copy = buttons.addButton("Скопировать адрес", QDialogButtonBox.ButtonRole.ActionRole)
    stop_button = buttons.addButton("Завершить сеанс", QDialogButtonBox.ButtonRole.ActionRole)
    address.setVisible(not open_webview)
    copy.setVisible(not open_webview)
    copy.clicked.connect(lambda: QApplication.clipboard().setText(address.text()))
    buttons.rejected.connect(dialog.close)
    layout.addWidget(buttons)

    readiness = QTimer(dialog)
    deadline = monotonic() + 18
    waiting = open_webview and webview_launch.launch(server.server_port, server.launch_ticket)

    def stop_session():
        if api.closed:
            return
        server.revoked.set()
        api.closed = True
        api.actions.close()
        api.deleteLater()
        app.aboutToQuit.disconnect(stop_session)
        window._web_ui_session = None
        window._web_ui_desktop = False
        window._web_ui_preview = False
        if getattr(window, "_web_ui_active", False):
            window._web_ui_active = False
            window._tray.set_desktop_shell(False)
        readiness.stop()
        dialog.hide()
        dialog.deleteLater()
        # shutdown() ждёт поток HTTP, поэтому не ждём его в цикле Qt.
        threading.Thread(target=server.close, daemon=True).start()

    def return_to_standard():
        if getattr(window, "_web_ui_active", False):
            window.present()
        else:
            stop_session()

    def update_status():
        now = monotonic()
        if not open_webview:
            if server.connected.is_set():
                status.setText("Подключение подтверждено.")
                readiness.stop()
            return
        if server.host_return.is_set():
            window.use_standard_shell()
            return
        fault = server.host_fault
        if not fault and getattr(window, "_web_ui_active", False) and now - server.host_seen > 8:
            fault = "Связь с оболочкой прервалась."
        if fault:
            log.warning("Возврат к штатному интерфейсу. %s", fault)
            window.use_standard_shell()
            window.controller.error.emit(fault)
            return
        if getattr(window, "_web_ui_active", False):
            if server.host_closed.is_set():
                return_to_standard()
            return
        if server.host_closed.is_set() or now >= deadline:
            stop_session()
            report_error("WebView2 не подключился. Оставили обычное окно.")
        elif server.host_seen and now - server.host_seen < 8 and server.connected.is_set():
            if on_ready is not None:
                on_ready()
            window._web_ui_active = True
            window._tray.set_desktop_shell(True)
            status.setText("Оболочка подключена.")
            window.hide()

    stop_button.clicked.connect(return_to_standard)
    app.aboutToQuit.connect(stop_session)
    window._web_ui_session = (dialog, stop_session)
    window._web_ui_desktop = open_webview
    window._web_ui_preview = preview
    readiness.timeout.connect(update_status)
    readiness.start(300)
    if open_webview:
        if not waiting:
            stop_session()
            report_error("Не удалось запустить WebView2.")
            return False
        status.setText("Открывается WebView2…")
    else:
        show_session(window)
    return True

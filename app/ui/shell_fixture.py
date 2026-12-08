"""Предпросмотр оболочки с данными, которые живут только в памяти."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from time import monotonic

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from app.core import guide, telegram, ui_packages, webview_launch
from app.ui import dialogs
from app.ui.web_demo import ApiError, DemoServer

_STRATEGIES = ["general (Демо)", "general (Запасная)"]
_PROFILE = "Steam · Пример"
_FIXTURE_ROWS = {
    "overview": {
        "coreVersion": "2.0.0", "networkQuality": "stable", "networkLabel": "Стабильная",
        "runMode": "service", "serviceState": "running", "winwsCount": 1,
        "proxyVersion": "1.0", "proxyStuck": False, "activeProfiles": [_PROFILE],
        "picking": False,
    },
    "strategies": {"strategies": _STRATEGIES},
    "preferences": {"theme": "dark", "compactMode": False},
    "profiles": {"profiles": [
        {"name": _PROFILE, "active": True, "autoStart": False, "empty": False,
         "summary": "1 адрес, учебный профиль"},
    ]},
    "connection-check": {"running": False, "repairing": False, "result": {
        "judged": 2, "working": ["YouTube", "Discord"], "broken": [], "verdict": "ok",
        "notes": "Тестовые данные",
    }},
    "autopick": {"running": False, "preparing": False, "progress": "Тестовый подбор завершён",
                 "report": {"mode": "services", "cancelled": False, "timings": {},
                            "best": _STRATEGIES[0], "scores": [{
                                "name": _STRATEGIES[0], "ok": 2, "error": 0, "blocked": 0,
                                "medianMs": 42, "baseline": False, "started": True, "http3": [],
                            }]}},
    "updates": {"checking": False, "stagedVersion": "", "updates": []},
    "diagnostics": {"running": False, "failed": False, "findings": [
        {"id": "demo-core", "severity": "ok", "title": "Демонстрационное ядро установлено"},
    ]},
    "ai-dns": {"readable": True, "enabled": True},
    "youtube-ws": {"mode": "off", "modes": ["off", "auto"]},
    "gaming-profiles": {"presets": ["Steam", "Roblox"]},
    "proxy-settings": {"values": {"port": telegram.DEFAULT_PORT, **telegram.SETTINGS}},
    "appearance": {"theme": "dark", "animations": True, "cardStyle": "flat",
                   "smoothPages": True, "floatingToasts": True},
    "list-types": {"lists": [{"id": "list-general.txt", "kind": "domain", "title": "Мои домены"}]},
    "operation-status": {"operation": None},
}
_WRITE = {
    "select-strategy", "apply-strategy", "set-bypass", "set-proxy", "set-ai-dns",
    "set-youtube-ws", "set-profile", "set-proxy-settings", "set-appearance",
    "check-updates", "quick-check", "run-diagnostics", "start-autopick", "cancel-autopick",
    "apply-autopick", "strategy-details", "read-logs", "read-list", "read-profile",
}


class FixtureApi:
    def __init__(self):
        self.rows = deepcopy(_FIXTURE_ROWS)
        self.state = {
            "api": ui_packages.API_VERSION, "fixture": True,
            "core": True, "bypass": True, "paused": False, "strategyCount": len(_STRATEGIES),
            "strategy": _STRATEGIES[0], "activeStrategy": _STRATEGIES[0],
            "proxyInstalled": True, "proxy": True, "proxyConnected": True,
            "busy": False, "externalInstall": False,
        }
        self._operation_id = 0

    def call(self, action: str, payload: dict) -> dict:
        if action == "capabilities":
            return {
                "api": ui_packages.API_VERSION, "appVersion": ui_packages.APP_VERSION,
                "fixture": True, "features": list(ui_packages.FEATURE_LABELS),
                "extensions": ["adaptive-autopick", "autopick-http3", "help-guide"],
                "get": sorted({*self.rows, "state", "help-content", "capabilities"}),
                "post": sorted(_WRITE), "nativeCommands": [], "nativeSections": [],
                "dialogStyle": ui_packages.DIALOG_STYLE_VERSION,
            }
        if action == "state":
            return self.state
        if action == "help-content":
            return {"markdown": guide.help_markdown(), "guide": [
                {"title": title, "keywords": keywords, "markdown": answer}
                for title, keywords, answer in guide.feature_articles()
            ]}
        if action in self.rows:
            return self.rows[action]
        if action not in _WRITE:
            raise ApiError(400, "Эта команда недоступна с тестовыми данными.")
        if action in {"select-strategy", "apply-strategy"}:
            name = payload.get("name")
            if name not in _STRATEGIES:
                raise ApiError(400, "Выберите тестовую стратегию.")
            self.state["strategy"] = name
            if action == "apply-strategy":
                self._set_bypass(True)
        elif action in {"set-bypass", "set-proxy", "set-ai-dns", "set-profile"}:
            enabled = payload.get("enabled")
            if type(enabled) is not bool:
                raise ApiError(400, "Укажите enabled как true или false.")
            if action == "set-bypass":
                self._set_bypass(enabled)
            elif action == "set-proxy":
                self.state.update(proxy=enabled, proxyConnected=enabled)
            elif action == "set-profile":
                self.rows["profiles"]["profiles"][0]["active"] = enabled
                self.rows["overview"]["activeProfiles"] = [_PROFILE] if enabled else []
            else:
                self.rows["ai-dns"]["enabled"] = enabled
                self._operation_id += 1
                self.rows["operation-status"]["operation"] = {
                    "id": self._operation_id, "kind": "set-ai-dns", "state": "done",
                    "enabled": enabled, "entries": int(enabled),
                    "reached": ["chatgpt.com"] if enabled else [],
                }
                return {"accepted": True, "operationId": self._operation_id}
        elif action == "set-youtube-ws":
            mode = payload.get("mode")
            state = self.rows["youtube-ws"]
            if mode not in state["modes"]:
                raise ApiError(400, "Укажите доступный тестовый режим.")
            state["mode"] = mode
            return state
        elif action in {"set-proxy-settings", "set-appearance"}:
            route = "proxy-settings" if action == "set-proxy-settings" else "appearance"
            values = payload.get("values")
            if not isinstance(values, dict):
                raise ApiError(400, "Укажите объект values.")
            target = self.rows[route]
            if route == "proxy-settings":
                target = target["values"]
            target.update({key: value for key, value in values.items() if key in target})
            return self.rows[route]
        elif action == "strategy-details":
            return {"name": payload.get("name", _STRATEGIES[0]), "sections": []}
        elif action == "read-logs":
            return {
                "source": payload.get("source", "app"),
                "lines": ["[ДЕМО] Оболочка подключена · тестовые данные"],
            }
        elif action == "read-list":
            return {"entries": ["example.org"], "invalidCount": 0}
        elif action == "read-profile":
            return {
                "name": _PROFILE, "addresses": ["192.0.2.1"], "autoStart": False,
                "tcpPorts": "443", "udpPorts": "443", "hasApplication": True,
            }
        elif action == "apply-autopick":
            self.state["strategy"] = _STRATEGIES[0]
            self._set_bypass(True)
        return {"accepted": True}

    def _set_bypass(self, enabled: bool) -> None:
        self.state["bypass"] = enabled
        self.state["activeStrategy"] = self.state["strategy"] if enabled else ""
        self.rows["overview"].update(
            serviceState="running" if enabled else "stopped", winwsCount=int(enabled),
        )


def run_fixture_preview(argv: list[str], folder: str | None) -> int:
    app = QApplication(argv)
    app.setApplicationName("ZapretXmel · Тестовые данные")
    app.setQuitOnLastWindowClosed(False)
    try:
        if not folder:
            raise ui_packages.PackageError(
                "Укажите --preview-shell=ПУТЬ вместе с --preview-fixtures."
            )
        package = ui_packages.load_preview_package(Path(folder))
        server = DemoServer(package.routes, FixtureApi().call, package.titlebar)
    except (ui_packages.PackageError, OSError) as error:
        dialogs.tell(None, "Предпросмотр оболочки · тестовые данные", str(error))
        return 1

    server.start()
    try:
        if not webview_launch.launch(server.server_port, server.launch_ticket):
            dialogs.tell(None, "Предпросмотр оболочки · тестовые данные",
                         "Не удалось запустить WebView2.")
            return 1
        deadline = monotonic() + 20
        timer = QTimer()

        def poll():
            now = monotonic()
            if server.host_fault:
                app.exit(1)
            elif server.host_return.is_set() or server.host_closed.is_set():
                app.quit()
            elif now > (server.host_seen + 8 if server.host_seen else deadline):
                app.exit(1)

        timer.timeout.connect(poll)
        timer.start(250)
        return app.exec()
    finally:
        server.revoked.set()
        server.close()

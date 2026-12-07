"""Действия оболочек на базе контроллера и штатных разделов."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import asdict, replace
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from uuid import uuid4

import psutil
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QFileDialog, QLineEdit

from app.core import (
    ai_dns,
    appprofile,
    backup,
    changelog,
    community,
    discordcache,
    fakes,
    gamefilter,
    guide,
    hosts,
    ipset,
    lists,
    nettools,
    paths,
    report,
    shortcut,
    stability,
    strategies,
    telegram,
    ui_packages,
    vpnpause,
)
from app.core import (
    updates as app_updates,
)
from app.core.diagnostics import ai, aihistory, bundle, snapshot
from app.core.diagnostics import secrets as diagnostic_secrets
from app.core.updater import install, selfupdate
from app.ui import dialogs, fonts, motion, polish
from app.ui.theme import use_theme
from app.ui.update_service import UpdatePolicy, UpdateState
from app.ui.views.settings import SCALES, TRAY_STYLES

log = logging.getLogger(__name__)

NATIVE_SECTIONS = (
    "dashboard", "strategies", "autopick", "lists", "profiles", "telegram",
    "diagnostics", "updates", "settings", "support", "logs", "help",
)
APPEARANCE_FIELDS = {
    "theme": "theme", "animations": "animations", "cardStyle": "card_style",
    "smoothPages": "smooth_pages", "floatingToasts": "floating_toasts",
}
PREFERENCES = {
    "startBypassOnLaunch": ("start_bypass_on_launch", None),
    "startProxyOnLaunch": ("start_proxy_on_launch", None),
    "startMinimized": ("start_minimized", None),
    "pauseForVpn": ("pause_for_vpn", None),
    "minimizeToTray": ("minimize_to_tray", None),
    "watchEnabled": ("watch_enabled", None),
    "watchAutoswitch": ("watch_autoswitch", None),
    "watchIntervalMinutes": ("watch_interval_minutes", (1, 240)),
    "probeTimeout": ("probe_timeout", (2, 30)),
    "probeParallel": ("probe_parallel", (1, 32)),
    "autopickStopEarly": ("autopick_stop_early", None),
}
LIST_LIMIT = 128 * 1024

# Only commands with fixed arguments and their own native permission/confirmation flow.
NATIVE_COMMANDS = {
    "add-strategy": ("strategies", "_add_own"),
    "repair": ("dashboard", "confirm_repair"),
    "community-shells": ("settings", "_show_shell_picker"),
    "new-profile": ("profiles", "_new_profile"),
    "record-profile": ("profiles", "_toggle_record"),
    "import-list": ("lists", "_import"),
    "export-list": ("lists", "_export_file"),
    "autopick-targets": ("autopick", "_open_user_targets"),
    "ai-diagnostics": ("diagnostics", "_open_ai"),
    "clear-discord-cache": ("diagnostics", "_clear_discord"),
    "collect-support-report": ("support", "_collect_report"),
    "open-log-folder": ("logs", "_open_folder"),
    "launch-settings": ("settings", "show_tab:launch"),
    "appearance-settings": ("settings", "show_tab:look"),
    "check-settings": ("settings", "show_tab:checks"),
    "bundle-settings": ("settings", "show_tab:bundle"),
    "file-settings": ("settings", "show_tab:files"),
    "uninstall-settings": ("settings", "show_tab:uninstall"),
    "export-backup": ("settings", "_export_settings"),
    "import-backup": ("settings", "_import_settings"),
}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class ShellActions:
    def __init__(self, window, dialog_style: dict[str, str | int] | None = None):
        self._dialog_style = dialog_style or {}
        self.window = window
        self.controller = window.controller
        self._record_apps: dict[str, appprofile.Program] = {}
        self._recorder: appprofile.Recorder | None = None
        self._record_timer: QTimer | None = None
        self._record_exe = ""
        self._record_error = ""
        self._operation_id = 0
        self._operation: dict | None = None
        self._operation_lock = Lock()
        self._closed = False
        self._catalog_entries: list[community.Entry] = []
        self._catalog_result: dict = {}
        self._catalog_job: tuple[Future, Callable[[Any], None]] | None = None

    def _confirm(self, *args, **kwargs) -> bool:
        if self._dialog_style:
            kwargs["appearance"] = self._dialog_style
        return dialogs.confirm(*args, **kwargs)

    def capabilities(self, _payload: dict) -> dict:
        return {
            "api": ui_packages.API_VERSION,
            "appVersion": ui_packages.APP_VERSION,
            "features": list(ui_packages.FEATURE_LABELS),
            "extensions": ["adaptive-autopick", "autopick-http3", "help-guide"],
            "dialogStyle": ui_packages.DIALOG_STYLE_VERSION,
            "get": sorted({"state", "strategies", "preferences", *READ_ACTIONS}),
            "post": sorted({"select-strategy", "set-bypass", "set-proxy", *WRITE_ACTIONS}),
            "nativeSections": list(NATIVE_SECTIONS),
            "nativeCommands": sorted(NATIVE_COMMANDS),
        }

    def overview(self, _payload: dict) -> dict:
        state = self.controller.status
        return {
            "coreVersion": state.core_version, "networkQuality": state.network_quality,
            "networkLabel": state.network_label, "runMode": state.run_mode,
            "serviceState": state.service_state, "winwsCount": state.winws_count,
            "proxyVersion": state.telegram_version, "proxyStuck": state.telegram_stuck,
            "activeProfiles": list(state.active_profiles), "picking": self.controller.picking,
        }

    def youtube_ws(self, _payload: dict) -> dict:
        status = self.controller.status
        return {"mode": status.youtube_ws_mode, "modes": list(status.youtube_ws_modes)}

    def set_youtube_ws(self, payload: dict) -> dict:
        mode = payload.get("mode")
        state = self.youtube_ws({})
        if not isinstance(mode, str):
            raise ApiError(400, "Укажите режим YouTube WS.")
        if not state["modes"]:
            raise ApiError(409, "Выбранная стратегия не поддерживает YouTube WS.")
        if mode not in state["modes"]:
            raise ApiError(400, "Этот режим YouTube WS недоступен.")
        if mode != state["mode"] and not self.controller.set_youtube_ws_mode(mode):
            raise ApiError(409, "Не удалось изменить режим YouTube WS.")
        return self.youtube_ws({})

    def appearance(self, _payload: dict) -> dict:
        return {key: getattr(self.controller.settings, field)
                for key, field in APPEARANCE_FIELDS.items()}

    def set_appearance(self, payload: dict) -> dict:
        values = payload.get("values")
        if not isinstance(values, dict) or not values or values.keys() - APPEARANCE_FIELDS.keys():
            raise ApiError(400, "Укажите поддерживаемые параметры оформления.")
        choices = {"theme": ("system", "dark", "light"), "cardStyle": tuple(polish.CARD_STYLES)}
        for key, value in values.items():
            valid = value in choices[key] if key in choices else type(value) is bool
            if not valid:
                raise ApiError(400, f"Недопустимое значение параметра {key}.")
        settings = self.controller.settings
        old = self.appearance({})
        for key, value in values.items():
            setattr(settings, APPEARANCE_FIELDS[key], value)
        try:
            settings.save()
        except OSError:
            for key, value in old.items():
                setattr(settings, APPEARANCE_FIELDS[key], value)
            raise ApiError(500, "Не удалось сохранить оформление.") from None
        motion.set_enabled(settings.animations)
        polish.configure(settings.card_style, settings.smooth_pages, settings.floating_toasts)
        use_theme(settings.theme)
        self.window.views["settings"]._shells.sync_motion()
        return self.appearance({})

    def profiles(self, _payload: dict) -> dict:
        active = self.controller.status.active_profiles
        return {"profiles": [
            {"name": item.name, "active": item.name in active, "autoStart": item.auto_start,
             "empty": item.is_empty, "summary": item.summary}
            for item in appprofile.load_all()
        ]}

    def gaming_profiles(self, _payload: dict) -> dict:
        return {"presets": [appprofile.STEAM_PROFILE_NAME, *appprofile.GAMING_LISTS]}

    def add_gaming_profile(self, payload: dict) -> dict:
        name = payload.get("name")
        if not isinstance(name, str) or name not in (
            appprofile.STEAM_PROFILE_NAME, *appprofile.GAMING_LISTS,
        ):
            raise ApiError(404, "Готовый игровой профиль не найден.")
        try:
            profile = appprofile.ensure_gaming_profile(name)
        except (OSError, ValueError) as error:
            raise ApiError(409, "Не удалось добавить игровой профиль.") from error
        appprofile.schedule_gaming_refresh()
        return {"name": profile.name}

    def set_profile(self, payload: dict) -> dict:
        name, enabled = payload.get("name"), payload.get("enabled")
        if not isinstance(name, str) or type(enabled) is not bool:
            raise ApiError(400, "Укажите имя профиля и состояние enabled.")
        profile = next((item for item in appprofile.load_all() if item.name == name), None)
        if profile is None:
            raise ApiError(404, "Профиль отсутствует.")
        if enabled:
            if profile.is_empty or self.controller.selected_spec() is None:
                raise ApiError(409, "Нужны заполненный профиль и выбранная стратегия.")
            self.controller.start_profile(profile)
        else:
            self.controller.stop_profile(name, by_hand=True)
        return {"accepted": True}

    def list_types(self, _payload: dict) -> dict:
        return {"lists": [{"id": item.filename, "kind": item.kind, "title": item.title}
                          for item in lists.USER_LISTS]}

    @staticmethod
    def _user_list(payload: dict) -> lists.UserList:
        wanted = payload.get("id")
        for item in lists.USER_LISTS:
            if item.filename == wanted:
                try:
                    too_large = item.path.is_file() and item.path.stat().st_size > LIST_LIMIT
                except OSError as error:
                    raise ApiError(500, "Не удалось открыть файл списка.") from error
                if too_large:
                    raise ApiError(413, "Большой список откройте в стандартном окне.")
                return item
        raise ApiError(404, "Список отсутствует.")

    def read_list(self, payload: dict) -> dict:
        item = self._user_list(payload)
        try:
            content = lists.read(item)
        except OSError as error:
            raise ApiError(500, "Не удалось прочитать список.") from error
        return {"entries": [entry for entry in content.entries if entry != item.placeholder],
                "invalidCount": len(content.invalid)}

    def save_list(self, payload: dict) -> dict:
        item = self._user_list(payload)
        entries = payload.get("entries")
        if not isinstance(entries, list) or any(
            not isinstance(entry, str) or "\n" in entry or "\r" in entry
            or not lists.validate(entry.strip(), item.kind) for entry in entries
        ):
            raise ApiError(400, "В списке есть некорректная запись.")
        try:
            content = lists.read(item)
        except OSError as error:
            raise ApiError(500, "Не удалось прочитать список.") from error
        if content.invalid:
            raise ApiError(409, "Исправьте некорректные строки в стандартном окне.")
        try:
            lists.write(item, entries, content.comments)
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить список.") from error
        return self.read_list(payload)

    def proxy_settings(self, _payload: dict) -> dict:
        return {"values": telegram.settings()}

    def set_proxy_settings(self, payload: dict) -> dict:
        requested = payload.get("values")
        allowed = {"port": telegram.DEFAULT_PORT, **telegram.SETTINGS}
        if not isinstance(requested, dict) or not requested or requested.keys() - allowed.keys():
            raise ApiError(400, "Укажите поддерживаемые параметры прокси.")
        values = dict(requested)
        for key, value in values.items():
            value_type = type(allowed[key])
            if type(value) is not value_type:
                raise ApiError(400, f"Неверный тип параметра {key}.")
            if value_type is list:
                if any(not isinstance(item, str) or any(c in item for c in "\r\n")
                       for item in value):
                    raise ApiError(400, f"Неверная запись параметра {key}.")
                parser = telegram.parse_dc_rules if key == "dc_ip" else telegram.parse_domains
                try:
                    parsed = parser("\n".join(value))
                except ValueError as error:
                    raise ApiError(400, f"Некорректная запись параметра {key}.") from error
                if len(parsed) != len(value):
                    raise ApiError(400, f"Ожидается одна запись в каждом элементе {key}.")
                values[key] = parsed
        combined = telegram.settings() | values
        for flag, key in (
            ("cfproxy_user_domain_enabled", "cfproxy_user_domain"),
            ("cfproxy_worker_enabled", "cfproxy_worker_domain"),
        ):
            if combined[flag] and not combined[key]:
                raise ApiError(400, f"Добавьте хотя бы один домен в {key}.")
        task = self.controller._telegram_task
        if task is not None and task.isRunning():
            raise ApiError(409, "Прокси ещё переключается.")
        try:
            telegram.save_settings(values)
        except ValueError as error:
            raise ApiError(400, str(error)) from error
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить настройки прокси.") from error
        self.window.views["telegram"]._apply_to_running("Настройки сохранены")
        return self.proxy_settings({})

    def autopick(self, _payload: dict) -> dict:
        view = self.window.views["autopick"]
        report = view._report
        return {
            "running": self.controller.picking,
            "preparing": not self.controller.picking and not view._start_button.isEnabled(),
            "progress": view._status.text(),
            "report": None if report is None else {
                "mode": report.mode, "cancelled": report.cancelled, "timings": report.timings,
                "best": report.best.name if report.best else None,
                "scores": [{
                    "name": score.name, "ok": score.ok, "error": score.error,
                    "blocked": score.blocked, "medianMs": score.median_ms,
                    "baseline": score.is_baseline, "started": score.started,
                    "http3": [
                        {"service": service.service, "target": check.target, "ok": check.ok,
                         "detail": check.detail, "reason": check.reason,
                         "elapsedMs": check.elapsed_ms}
                        for service in score.services if (check := service.http3) is not None
                    ],
                } for score in report.scores],
            },
        }

    def start_autopick(self, payload: dict) -> dict:
        view = self.window.views["autopick"]
        if not view._start_button.isEnabled():
            raise ApiError(409, "Подбор уже готовится.")
        mode = payload.get("mode", "services")
        selected = payload.get("services")
        adaptive = payload.get("adaptive", False)
        if type(adaptive) is not bool or (adaptive and mode != "services"):
            raise ApiError(400, "Расширенный подбор доступен только в режиме services.")
        if mode not in ("services", "dpi"):
            raise ApiError(400, "Укажите режим services или dpi.")
        if selected is not None and (
            mode != "services" or not isinstance(selected, list) or not selected
            or any(not isinstance(name, str) for name in selected)
        ):
            raise ApiError(400, "Укажите список доступных сервисов.")
        if self.controller.status.foreign_install:
            raise ApiError(409, "Чужая установка требует действий в стандартном окне.")
        if self.controller.repair.running:
            raise ApiError(409, "Дождитесь окончания починки.")
        if not self.controller.status.core_present or not strategies.load_all():
            raise ApiError(409, "Сначала установите ядро.")
        view._rebuild_chips()
        if selected is not None:
            known = {chip.value for chip in view._service_chips}
            if not set(selected) <= known:
                raise ApiError(400, "Укажите список доступных сервисов.")
            for chip in view._service_chips:
                chip.setChecked(chip.value in selected)
        view._dpi_chip.setChecked(mode == "dpi")
        view._mode_changed()
        if mode == "services" and not view._selected_services():
            raise ApiError(409, "Нет доступных сервисов для проверки.")
        view._start(shell=True, adaptive=adaptive)
        return {"accepted": True}

    def cancel_autopick(self, _payload: dict) -> dict:
        if not self.controller.picking:
            raise ApiError(409, "Подбор не запущен.")
        self.window.views["autopick"]._cancel()
        return {"accepted": True}

    def apply_autopick(self, _payload: dict) -> dict:
        view = self.window.views["autopick"]
        if view._report is None or view._report.best is None:
            raise ApiError(409, "Подбор ещё не определил лучшую стратегию.")
        if self.controller.status.foreign_install:
            raise ApiError(409, "Чужая установка требует действий в стандартном окне.")
        view._apply_best()
        return {"accepted": True}

    def diagnostics(self, _payload: dict) -> dict:
        return self.window.views["diagnostics"].shell_result()

    def run_diagnostics(self, _payload: dict) -> dict:
        view = self.window.views["diagnostics"]
        if view.shell_result()["running"]:
            raise ApiError(409, "Диагностика уже запущена.")
        view.run_checks()
        return {"accepted": True}

    def updates(self, _payload: dict) -> dict:
        service = self.controller.update_service
        return {"checking": service.checking,
                "stagedVersion": selfupdate.staged_version(), "updates": [
            {"component": item.what, "source": item.source,
             "current": item.current, "latest": item.latest}
            for item in service.available
        ]}

    def check_updates(self, _payload: dict) -> dict:
        self.controller.update_service.check_all()
        return {"accepted": True}

    def app_settings(self, _payload: dict) -> dict:
        settings = self.controller.settings
        return {key: getattr(settings, field) for key, (field, _limits) in PREFERENCES.items()}

    def set_app_settings(self, payload: dict) -> dict:
        values = payload.get("values")
        if not isinstance(values, dict) or not values or values.keys() - PREFERENCES.keys():
            raise ApiError(400, "Укажите поддерживаемые параметры приложения.")
        for key, value in values.items():
            _field, limits = PREFERENCES[key]
            if limits is None:
                valid = type(value) is bool
            else:
                valid = type(value) is int and limits[0] <= value <= limits[1]
            if not valid:
                raise ApiError(400, f"Недопустимое значение параметра {key}.")
        settings = self.controller.settings
        previous = self.app_settings({})
        for key, value in values.items():
            setattr(settings, PREFERENCES[key][0], value)
        try:
            settings.save()
        except OSError:
            for key, value in previous.items():
                setattr(settings, PREFERENCES[key][0], value)
            raise ApiError(500, "Не удалось сохранить настройки.") from None
        self.controller.restart_watch()
        return self.app_settings({})

    def font_support(self, payload: dict) -> dict:
        family = payload.get("family", "")
        if not isinstance(family, str) or len(family) > 160:
            raise ApiError(400, "Укажите название установленного шрифта.")
        found = fonts.support(family or fonts.SYSTEM)
        return {
            "family": found.family, "found": found.found, "cyrillic": found.cyrillic,
            "latin": found.latin, "usable": found.usable, "problem": found.problem,
        }

    def set_font(self, payload: dict) -> dict:
        family = payload.get("family")
        if not isinstance(family, str):
            raise ApiError(400, "Укажите название шрифта или пустую строку для системного.")
        support = self.font_support(payload)
        if family and not support["usable"]:
            raise ApiError(400, "Шрифт не подходит для интерфейса.")
        try:
            self.window.views["settings"]._set_font(support["family"] if family else "")
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить шрифт.") from error
        return support

    def apply_strategy(self, payload: dict) -> dict:
        state = self.controller.status
        if not state.core_present or state.foreign_install:
            raise ApiError(409, "Нужно установить ядро приложения.")
        item = self._strategy(payload)
        if item.is_empty:
            raise ApiError(409, "Стратегия не запускается.")
        self.controller.select_strategy(item.name)
        self.controller.stop()
        self.controller.start()
        return {"accepted": True}

    def check_strategies(self, _payload: dict) -> dict:
        self.window.views["strategies"]._check_after_start()
        return {"accepted": True}

    def quick_check(self, _payload: dict) -> dict:
        panel = self.window.views["dashboard"]._panel
        task = panel._quick
        if task is not None and task.isRunning():
            raise ApiError(409, "Проверка уже запущена.")
        panel._run_quick_check()
        return {"accepted": True}

    def network_diagnostics(self, _payload: dict) -> dict:
        return self.window.views["diagnostics"].shell_network_status()

    def run_network_diagnostics(self, payload: dict) -> dict:
        view = self.window.views["diagnostics"]
        if view.shell_network_status()["running"]:
            raise ApiError(409, "Сетевая проверка уже запущена.")
        action = payload.get("action")
        address = payload.get("host", "")
        kinds = ("flush-dns", "dns", "connection", "trace", "mtu")
        if action not in kinds or not isinstance(address, str) or len(address) > 2048:
            raise ApiError(400, "Недопустимый вид проверки или адрес.")
        host = nettools.normalize_host(address)
        if address.strip() and not host:
            raise ApiError(400, "Укажите адрес сайта.")
        view.shell_run_network(kinds.index(action), host)
        return {"accepted": True}

    def connection_check(self, _payload: dict) -> dict:
        panel = self.window.views["dashboard"]._panel
        task, check = panel._quick, self.controller.last_check
        result = {
            "running": task is not None and task.isRunning(),
            "repairing": self.controller.repair.running,
            "result": None,
        }
        if check is not None:
            result["result"] = {
                "judged": check.judged, "working": check.working, "broken": check.broken,
                "verdict": check.verdict, "notes": check.notes,
            }
        return result

    def cancel_repair(self, _payload: dict) -> dict:
        if self.controller.repair.running:
            self.controller.repair.cancel()
        return {"accepted": True}

    def merge_strategies(self, _payload: dict) -> dict:
        view = self.window.views["autopick"]
        plan = getattr(view, "_plan", None)
        if plan is None or not plan.is_useful:
            raise ApiError(409, "Нет подходящего результата подбора для объединения.")
        view._merge_best()
        return {"accepted": True}

    def strategy_details(self, payload: dict) -> dict:
        item = self._strategy(payload)
        return {
            "name": item.name,
            "favorite": item.name in self.controller.settings.favorites,
            "stability": stability.marks([item.name]).get(item.name, ""),
            "serviceRates": [
                {"service": service, "percent": rate}
                for service, rate in stability.service_rates(item.name)
            ],
            "failureWindow": stability.failure_window(item.name),
            "sections": [
                {"protocols": section.protocols, "methods": section.methods,
                 "lists": section.list_names}
                for section in item.sections
            ],
        }

    @staticmethod
    def _strategy(payload: dict):
        name = payload.get("name")
        item = next((item for item in strategies.load_all() if item.name == name), None)
        if item is None:
            raise ApiError(404, "Стратегия отсутствует.")
        return item

    def set_favorite(self, payload: dict) -> dict:
        item = self._strategy(payload)
        favorite = payload.get("enabled")
        if type(favorite) is not bool:
            raise ApiError(400, "Укажите enabled как true или false.")
        settings = self.controller.settings
        old = settings.favorites
        if favorite == (item.name in old):
            return {"favorite": favorite}
        settings.favorites = [*old, item.name] if favorite else [
            name for name in old if name != item.name
        ]
        try:
            settings.save()
        except OSError:
            settings.favorites = old
            raise ApiError(500, "Не удалось сохранить избранное.") from None
        self.window.views["strategies"].reload()
        return {"favorite": favorite}

    def duplicate_strategy(self, payload: dict) -> dict:
        item = self._strategy(payload)
        try:
            path = strategies.duplicate(item.name)
        except ValueError as error:
            raise ApiError(404, str(error)) from error
        except OSError as error:
            raise ApiError(500, "Не удалось скопировать стратегию.") from error
        self.window.views["strategies"].reload()
        self.controller.poll()
        return {"name": path.stem}

    @staticmethod
    def _profile(payload: dict) -> appprofile.Profile:
        name = payload.get("name")
        profile = next((item for item in appprofile.load_all() if item.name == name), None)
        if profile is None:
            raise ApiError(404, "Профиль отсутствует.")
        return profile

    @staticmethod
    def _profile_data(profile: appprofile.Profile) -> dict:
        return {
            "name": profile.name, "addresses": profile.addresses, "tcpPorts": profile.tcp_ports,
            "udpPorts": profile.udp_ports, "autoStart": profile.auto_start,
            "hasApplication": bool(profile.exe),
        }

    def read_profile(self, payload: dict) -> dict:
        return self._profile_data(self._profile(payload))

    def save_profile(self, payload: dict) -> dict:
        name = payload.get("name")
        if (not isinstance(name, str) or not name.strip() or len(name) > 60
                or any(ord(char) < 32 for char in name)):
            raise ApiError(400, "Укажите название профиля длиной до 60 символов.")
        name = name.strip()
        creating = payload.get("create", False)
        if type(creating) is not bool:
            raise ApiError(400, "Укажите create как true или false.")
        if creating:
            target = appprofile.profile_file(name)
            if target.exists() or any(
                item.name.casefold() == name.casefold() for item in appprofile.load_all()
            ):
                raise ApiError(409, "Профиль с таким названием уже существует.")
            profile = appprofile.Profile(name=name)
        else:
            profile = self._profile({"name": name})
        if profile.name in self.controller.status.active_profiles:
            raise ApiError(409, "Сначала остановите профиль.")
        if profile.gaming_list:
            raise ApiError(409, "Готовый игровой профиль можно изменить в редакторе профилей.")
        addresses = payload.get("addresses", profile.addresses)
        if not isinstance(addresses, list) or not addresses or any(
            not isinstance(value, str) or not lists.is_valid_ip(value) for value in addresses
        ):
            raise ApiError(400, "Укажите хотя бы один корректный IP-адрес или CIDR.")
        tcp = self._ports(payload.get("tcpPorts", profile.tcp_ports))
        udp = self._ports(payload.get("udpPorts", profile.udp_ports))
        if not (tcp or udp):
            raise ApiError(400, "Укажите хотя бы один TCP- или UDP-порт.")
        auto_start = payload.get("autoStart", profile.auto_start)
        if type(auto_start) is not bool or (auto_start and not profile.exe):
            raise ApiError(400, "Автозапуск требует привязанного приложения.")
        profile = replace(
            profile, addresses=list(dict.fromkeys(addresses)), tcp_ports=tcp, udp_ports=udp,
            auto_start=auto_start,
        )
        try:
            appprofile.save(profile)
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить профиль.") from error
        self.window.views["profiles"]._reload_profiles()
        return self._profile_data(profile)

    @staticmethod
    def _ports(values) -> list[int]:
        if not isinstance(values, list) or any(
            type(value) is not int or not 1 <= value <= 65535 for value in values
        ):
            raise ApiError(400, "Порты должны быть числами от 1 до 65535.")
        return sorted(set(values))

    def edit_profile(self, payload: dict) -> dict:
        profile = self._profile(payload)
        return self._show_native("profiles", lambda view: view._open_editor(profile))

    def remove_profile(self, payload: dict) -> dict:
        profile = self._profile(payload)
        if profile.name in self.controller.status.active_profiles:
            raise ApiError(409, "Сначала остановите профиль.")

        def remove(ensure_current, _notify):
            if not self._confirm(
                None, "Удалить профиль", f"Удалить профиль «{profile.name}»?",
                "Вернуть его можно только новой записью.", action="Удалить",
                danger=True, on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            current = self._profile({"name": profile.name})
            if current != profile or current.name in self.controller.status.active_profiles:
                raise ApiError(409, "Профиль изменился или запущен.")
            appprofile.delete(current.name)
            self.window.views["profiles"]._reload_profiles()
            return {"state": "done"}

        return self._begin_operation("remove-profile", remove)

    def parse_list(self, payload: dict) -> dict:
        item = self._user_list(payload)
        text = payload.get("text")
        if not isinstance(text, str):
            raise ApiError(400, "Укажите текст списка.")
        entries, invalid = lists.parse_import(text, item.kind)
        return {"entries": entries, "invalid": invalid}

    def catalog_status(self, _payload: dict) -> dict:
        if self._catalog_job is not None:
            future, complete = self._catalog_job
            if not future.done():
                return {"running": True}
            self._catalog_job = None
            try:
                complete(future.result())
            except Exception:  # noqa: BLE001 — внешний ответ не попадает в оболочку при сбое
                self._catalog_result = {"error": "Не удалось получить данные каталога."}
        return {**self._catalog_result, "running": False}

    def _start_catalog_job(self, run, complete) -> dict:
        if self.catalog_status({})["running"]:
            raise ApiError(409, "Предыдущая операция каталога ещё выполняется.")
        self._catalog_result = {}
        future = Future()
        self._catalog_job = (future, complete)

        def fetch():
            try:
                future.set_result(run())
            except Exception as error:  # noqa: BLE001 — результат забирает поток интерфейса
                future.set_exception(error)

        # The request has no Qt objects and may finish after the shell closes.
        Thread(target=fetch, daemon=True).start()
        return {"accepted": True}

    def refresh_catalog(self, _payload: dict) -> dict:
        def done(entries):
            self._catalog_entries = entries
            self._catalog_result = {"lists": [
                {"id": entry.id, "title": entry.title, "author": entry.author,
                 "description": entry.description, "target": entry.target.filename}
                for entry in entries
            ]}

        return self._start_catalog_job(community.catalog, done)

    def fetch_catalog_list(self, payload: dict) -> dict:
        entry = next((item for item in self._catalog_entries if item.id == payload.get("id")), None)
        if entry is None:
            raise ApiError(404, "Обновите каталог и выберите существующий список.")

        def done(result):
            entries, invalid = result
            self._catalog_result = {"id": entry.id, "target": entry.target.filename,
                                    "entries": entries, "invalidCount": len(invalid)}

        return self._start_catalog_job(lambda: community.fetch(entry), done)

    def read_logs(self, payload: dict) -> dict:
        source = payload.get("source", "app")
        count = payload.get("limit", 300)
        if type(count) is not int or not 1 <= count <= 2000:
            raise ApiError(400, "Укажите limit от 1 до 2000 строк.")
        if source == "app":
            lines = snapshot.read_log_tail(count)
        elif source == "proxy":
            lines = telegram.log_tail(count)
        elif source == "engine":
            lines = self.window.views["logs"].engine_lines(count)
            if not lines:
                lines = self.controller.status.log_tail[-count:]
        else:
            raise ApiError(400, "Доступны app, proxy и engine.")
        redacted = snapshot.sanitize([telegram.redact(line) for line in lines])
        return {"source": source, "lines": redacted}

    def start_repair(self, _payload: dict) -> dict:
        flow = self.controller.repair
        if reason := flow.refusal():
            raise ApiError(409, reason)

        def start(ensure_current, _notify):
            if not self._confirm(
                None, "Починить", "Подобрать рабочую стратегию и включить её?",
                "Во время проверки обход остановится. Если подходящей стратегии нет, "
                "ZapretXmel восстановит прежнее состояние.",
                action="Починить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            if reason := flow.refusal():
                raise ApiError(409, reason)
            flow.start()
            return {"state": "done"}

        return self._begin_operation("repair", start)

    def import_strategy(self, _payload: dict) -> dict:
        def import_file(ensure_current, _notify):
            path = self._choose_file("Добавить стратегию", "Стратегии zapret (*.bat)")
            if path is None:
                return {"state": "cancelled"}
            if path.suffix.casefold() != ".bat":
                raise ApiError(400, "Выберите файл стратегии (.bat).")
            if not self._confirm(
                None, "Добавить стратегию", "Добавить выбранный файл?",
                "Используйте собственные стратегии или файлы из проверенного источника.",
                action="Добавить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            added = strategies.add(path)
            self.window.views["strategies"].reload()
            self.controller.poll()
            return {"state": "done", "name": added.stem}

        return self._begin_operation("import-strategy", import_file)

    def transfer_list(self, payload: dict) -> dict:
        item = self._user_list(payload)
        direction = payload.get("direction")
        if direction not in ("import", "export"):
            raise ApiError(400, "Выберите import или export.")

        def transfer(ensure_current, _notify):
            saving = direction == "export"
            path = self._choose_file(
                "Сохранить список" if saving else "Открыть список",
                "Текстовые файлы (*.txt)", save_as=item.filename if saving else "",
            )
            if path is None:
                return {"state": "cancelled"}
            ensure_current()
            if saving:
                entries = self.read_list(payload)["entries"]
                path.write_text(lists.export_text(entries, item.kind), encoding="utf-8")
                return {"state": "done", "count": len(entries)}
            with path.open("rb") as stream:
                raw = stream.read(LIST_LIMIT + 1)
            if len(raw) > LIST_LIMIT:
                raise ApiError(400, "Файл списка больше 128 КиБ.")
            text = raw.decode("utf-8-sig", errors="replace")
            entries, invalid = lists.parse_import(text, item.kind)
            return {"state": "done", "entries": entries, "invalid": invalid}

        return self._begin_operation("transfer-list", transfer)

    def clear_discord(self, _payload: dict) -> dict:
        def clear(ensure_current, notify):
            if not self._confirm(
                None, "Кеш Discord", "Очистить кеш Discord?",
                "Если Discord запущен, программа закроет его перед очисткой.",
                action="Очистить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()

            def run():
                outcome = discordcache.clear()
                return {"title": outcome.title, "verdict": outcome.verdict,
                        "detail": outcome.detail, "lines": outcome.lines}

            self._run_shell_job(notify, run, "Не удалось очистить кеш Discord.")
            return None

        return self._begin_operation("clear-discord-cache", clear)

    def support_report(self, _payload: dict) -> dict:
        def collect(ensure_current, notify):
            if not self._confirm(
                None, "Отчёт о проблеме", "Передать обезличенный отчёт в оболочку?",
                action="Собрать отчёт", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            self._run_shell_job(
                notify, lambda: {"text": telegram.redact(report.build_text())},
                "Не удалось собрать отчёт.",
            )
            return None

        return self._begin_operation("support-report", collect)

    def help_content(self, _payload: dict) -> dict:
        return {
            "markdown": guide.help_markdown(),
            "guide": [
                {"title": title, "keywords": keywords, "markdown": answer}
                for title, keywords, answer in guide.feature_articles()
            ],
        }

    def release_notes(self, _payload: dict) -> dict:
        return {"releases": [asdict(entry) for entry in changelog.history(ui_packages.APP_VERSION)]}

    def open_host_item(self, payload: dict) -> dict:
        item = payload.get("item")
        if item not in ("logs-folder", "probe-targets", "shells"):
            raise ApiError(400, "Выберите logs-folder, probe-targets или shells.")

        def open_item(ensure_current, _notify):
            ensure_current()
            if item == "logs-folder":
                self.window.views["logs"]._open_folder()
            elif item == "probe-targets":
                self.window.views["autopick"]._open_user_targets()
            else:
                from app.ui.shell_picker import picker_for

                picker = picker_for(self.window)
                picker.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
                picker.show()
                picker.raise_()
                picker.activateWindow()
            return {"state": "done"}

        return self._begin_operation("open-host-item", open_item)

    def export_diagnostics(self, payload: dict) -> dict:
        problem = payload.get("problem", "")
        if not isinstance(problem, str) or len(problem) > 3000:
            raise ApiError(400, "Описание должно быть не длиннее 3000 символов.")

        def export(ensure_current, notify):
            directory = self._choose_file("Сохранить диагностический пакет", "", directory=True)
            if directory is None:
                return {"state": "cancelled"}
            ensure_current()

            def run():
                path = bundle.export(problem=telegram.redact(problem), destination=directory)
                return {"fileName": path.name}

            self._run_shell_job(notify, run, "Не удалось сохранить диагностический пакет.")
            return None

        return self._begin_operation("export-diagnostics", export)

    def maintenance(self, _payload: dict) -> dict:
        policy = self.controller.update_service.policy
        ip_list = ipset.describe_list()
        return {
            "autoUpdate": policy.auto, "testingBuilds": policy.testing,
            "ignoredUpdates": list(policy.ignored),
            "coreBackups": [
                {"id": item.path.name, "version": item.version,
                 "createdAt": item.created_at.isoformat()}
                for item in install.list_backups()
            ],
            "hosts": asdict(hosts.status()),
            "ipset": {"entries": ip_list.entries, "updated": (
                ip_list.updated.isoformat() if ip_list.updated is not None else None
            )},
        }

    def set_update_policy(self, payload: dict) -> dict:
        service = self.controller.update_service
        policy = service.policy
        auto = payload.get("autoUpdate", policy.auto)
        testing = payload.get("testingBuilds", policy.testing)
        ignored = payload.get("ignoredUpdates", list(policy.ignored))
        if (type(auto) is not bool or type(testing) is not bool or not isinstance(ignored, list)
                or any(item not in app_updates.ALL_SOURCES for item in ignored)):
            raise ApiError(400, "Недопустимые параметры обновления.")

        def change(ensure_current, _notify):
            current = service.policy
            enabling = (auto and not current.auto) or (testing and not current.testing)
            if enabling and not self._confirm(
                None, "Политика обновлений", "Применить новые параметры обновления?",
                "Автообновление может ставить релизы без вопросов. Тестовые сборки "
                "могут работать нестабильно и автоматически не устанавливаются.",
                action="Применить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            service.set_policy(UpdatePolicy(auto, testing, tuple(ignored)))
            return {"state": "done"}

        return self._begin_operation("update-policy", change)

    def rollback_core(self, payload: dict) -> dict:
        key = payload.get("id")
        backup = next((item for item in install.list_backups() if item.path.name == key), None)
        if backup is None:
            raise ApiError(404, "Резервная копия ядра отсутствует.")

        def rollback(ensure_current, _notify):
            if not self._confirm(
                None, "Откат ядра", f"Восстановить ядро «{backup.version}»?",
                "На время отката обход остановится.",
                action="Восстановить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            version = self.window.views["updates"].rollback_to(backup)
            if version is None:
                raise ApiError(500, "Не удалось восстановить ядро.")
            return {"state": "done", "version": version}

        return self._begin_operation("rollback-core", rollback)

    def ai_dns_status(self, _payload: dict) -> dict:
        readable = hosts.status().readable
        return {"readable": readable, "enabled": readable and hosts.ai_enabled()}

    def set_ai_dns(self, payload: dict) -> dict:
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ApiError(400, "Укажите enabled как true или false.")

        def change(ensure_current, notify):
            state = self.ai_dns_status({})
            if not state["readable"] or not self.controller.require_core_admin():
                raise ApiError(409, "Для изменения AI DNS нужен доступ к системному hosts.")
            if enabled and not state["enabled"] and not dialogs.confirm_ai_dns(
                None, on_top=True, appearance=self._dialog_style or None,
            ):
                return {"state": "cancelled"}
            ensure_current()

            def run():
                try:
                    count, reached = ai_dns.set_enabled(enabled)
                except (hosts.HostsLocked, ValueError) as error:
                    raise ApiError(409, str(error)) from error
                return {"enabled": enabled, "entries": count, "reached": list(reached)}

            self._run_shell_job(notify, run, "Не удалось изменить AI DNS.")
            return None

        return self._begin_operation("set-ai-dns", change)

    def set_hosts(self, payload: dict) -> dict:
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ApiError(400, "Укажите enabled как true или false.")

        def change(ensure_current, notify):
            details = ("Применится секция из сборки Flowseal." if enabled
                       else "Секция ZapretXmel удалится.")
            if not self._confirm(
                None, "Системный файл hosts", "Изменить секцию ZapretXmel в файле hosts?", details,
                action="Применить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()

            def run():
                try:
                    if enabled:
                        hosts.apply(hosts.fetch_upstream())
                    else:
                        hosts.remove()
                    return {"hosts": asdict(hosts.status())}
                except hosts.HostsLocked as error:
                    raise ApiError(409, str(error)) from error

            self._run_shell_job(notify, run, "Не удалось изменить файл hosts.")
            return None

        return self._begin_operation("set-hosts", change)

    def refresh_ipset(self, _payload: dict) -> dict:
        def refresh(_ensure_current, notify):
            self._run_shell_job(
                notify, lambda: {"entries": ipset.update_list()},
                "Не удалось скачать список IP-адресов.",
            )
            return None

        return self._begin_operation("refresh-ipset", refresh)

    def vpn_targets(self, _payload: dict) -> dict:
        return {"adapters": vpnpause.adapters(),
                "current": vpnpause.label(self.controller.settings.vpn_target)}

    def set_vpn_target(self, payload: dict) -> dict:
        kind, adapter = payload.get("kind"), payload.get("adapter")
        if kind not in ("auto", "adapter", "application"):
            raise ApiError(400, "Укажите auto, adapter или application.")
        if kind == "adapter" and adapter not in vpnpause.adapters():
            raise ApiError(400, "Выберите установленный адаптер.")

        def change(ensure_current, _notify):
            target = ""
            if kind == "adapter":
                target = vpnpause.ADAPTER + adapter
            elif kind == "application":
                path = self._choose_file("Программа VPN", "Программы (*.exe)")
                if path is None:
                    return {"state": "cancelled"}
                if path.suffix.casefold() != ".exe" or not path.is_file():
                    raise ApiError(400, "Выберите установленное приложение (.exe).")
                target = vpnpause.APP + str(path)
            ensure_current()
            settings = self.controller.settings
            old = settings.vpn_target
            settings.vpn_target = target
            try:
                settings.save()
            except OSError:
                settings.vpn_target = old
                raise ApiError(500, "Не удалось сохранить настройки VPN.") from None
            self.controller.poll()
            return {"state": "done", "target": vpnpause.label(target)}

        return self._begin_operation("vpn-target", change)

    def record_apps(self, _payload: dict) -> dict:
        entries = appprofile.running_programs()
        self._record_apps = {uuid4().hex: program for program in entries}
        return {"apps": [
            {"id": key, "title": item.title, "executable": item.file_name}
            for key, item in self._record_apps.items()
        ]}

    def start_profile_record(self, payload: dict) -> dict:
        key = payload.get("id")
        if not isinstance(key, str) or key not in self._record_apps:
            raise ApiError(400, "Выберите приложение из списка.")
        if self._recorder is not None:
            raise ApiError(409, "Запись уже идёт.")
        program = self._record_apps[key]

        def start(ensure_current, _notify):
            if not self._confirm(
                None, "Запись профиля", f"Записать соединения «{program.title}»?",
                "Точки соединений сохраняются локально. Запись можно остановить в любой момент.",
                action="Начать запись", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            active = appprofile.pids_of(program.exe)
            if not active:
                raise ApiError(409, "Приложение уже закрылось.")
            self._recorder = appprofile.Recorder(active, exe=program.exe)
            self._record_exe = program.exe
            self._record_error = ""
            self._record_timer = QTimer(self.window)
            self._record_timer.timeout.connect(self._sample_profile_record)
            self._record_timer.start(1000)
            return {"state": "done"}

        return self._begin_operation("record-profile", start)

    def _sample_profile_record(self) -> None:
        if self._recorder is None or self._record_timer is None:
            return
        try:
            self._recorder.refresh_tree()
            self._recorder.sample()
        except (OSError, psutil.Error, RuntimeError):
            self._record_timer.stop()
            self._record_error = "Не удалось получить соединения приложения."

    def profile_record(self, _payload: dict) -> dict:
        return {
            "running": self._record_timer is not None and self._record_timer.isActive(),
            "hasRecording": self._recorder is not None,
            "points": len(self._recorder.seen) if self._recorder is not None else 0,
            "error": self._record_error,
        }

    def cancel_profile_record(self, _payload: dict) -> dict:
        if self._record_timer is not None:
            self._record_timer.stop()
            self._record_timer.deleteLater()
            self._record_timer = None
        self._recorder = None
        self._record_exe = ""
        self._record_error = ""
        return {"accepted": True}

    def save_profile_record(self, payload: dict) -> dict:
        recorder = self._recorder
        if recorder is None:
            raise ApiError(409, "Нет записи для сохранения.")
        name = self._new_profile_name(payload.get("name"))
        min_hits = payload.get("minHits", 2)
        if type(min_hits) is not int or not 1 <= min_hits <= 20:
            raise ApiError(400, "Укажите minHits от 1 до 20.")
        profile = appprofile.build_profile(
            name, recorder.endpoints, exe=self._record_exe, min_hits=min_hits, counts=recorder.seen,
        )
        if profile.is_empty:
            raise ApiError(409, "Недостаточно соединений. Попробуйте снизить minHits.")
        try:
            appprofile.save(profile)
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить профиль.") from error
        self.cancel_profile_record({})
        self.window.views["profiles"]._reload_profiles()
        return self._profile_data(profile)

    @staticmethod
    def _new_profile_name(value) -> str:
        if (not isinstance(value, str) or not value.strip() or len(value) > 60
                or any(ord(char) < 32 for char in value)):
            raise ApiError(400, "Укажите название профиля длиной до 60 символов.")
        name = value.strip()
        if appprofile.profile_file(name).exists() or any(
            item.name.casefold() == name.casefold() for item in appprofile.load_all()
        ):
            raise ApiError(409, "Профиль с таким названием уже существует.")
        return name

    def close(self) -> None:
        self._closed = True
        self.cancel_profile_record({})

    def ai_providers(self, _payload: dict) -> dict:
        return {"providers": [
            {"id": provider.id, "title": provider.label, "models": provider.models,
             "hasKey": ai.has_key(provider.id)}
            for provider in ai.PROVIDERS
        ]}

    @staticmethod
    def _ai_provider(payload: dict) -> ai.Provider:
        identifier = payload.get("provider")
        if not isinstance(identifier, str) or (provider := ai.provider_by_id(identifier)) is None:
            raise ApiError(400, "Выберите поставщика диагностики.")
        return provider

    def configure_ai_key(self, payload: dict) -> dict:
        provider = self._ai_provider(payload)

        def configure(ensure_current, _notify):
            dialog = dialogs.Dialog(
                None, "Ключ диагностики", f"Введите ключ для {provider.label}.",
                "Ключ хранится в защищённом хранилище Windows.",
                appearance=self._dialog_style,
            )
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            dialog.insert_widget(field)
            dialog.add_action("Отмена")
            dialog.add_action("Сохранить", primary=True)
            if dialog.ask() != "Сохранить":
                return {"state": "cancelled"}
            ensure_current()
            value = field.text().strip()
            if not value or len(value) > 2048:
                raise ApiError(400, "Введите действительный ключ.")
            diagnostic_secrets.save(ai.key_name(provider.id), value)
            field.clear()
            return {"state": "done"}

        return self._begin_operation("configure-ai-key", configure)

    def ai_models(self, payload: dict) -> dict:
        provider = self._ai_provider(payload)

        def load(_ensure_current, notify):
            key = diagnostic_secrets.load(ai.key_name(provider.id))
            self._run_shell_job(
                notify, lambda: {"models": ai.list_models(provider, key)},
                "Не удалось получить список моделей.",
            )
            return None

        return self._begin_operation("ai-models", load)

    def run_ai_diagnostics(self, payload: dict) -> dict:
        provider = self._ai_provider(payload)
        problem, model = payload.get("problem", ""), payload.get("model", "")
        if (not isinstance(problem, str) or len(problem) > 3000
                or not isinstance(model, str) or len(model) > 200
                or model and (
                    not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]*", model)
                    or ".." in model or "//" in model
                )):
            raise ApiError(400, "Укажите описание до 3000 символов и название модели.")
        if not ai.has_key(provider.id):
            raise ApiError(409, "Для поставщика ещё не сохранён ключ.")
        problem = telegram.redact(problem)

        def analyze(ensure_current, notify):
            if not self._confirm(
                None, "Диагностика с ИИ", f"Отправить диагностический снимок в {provider.label}?",
                "Будут отправлены обезличенные данные диагностики и ваше описание. "
                "Запрос может учитываться в тарифе поставщика.",
                action="Отправить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()

            def request():
                data = snapshot.build()
                if isinstance(data.get("лог"), list):
                    data["лог"] = [telegram.redact(line) for line in data["лог"]]
                result = ai.analyze(data, problem, provider.id, model)
                aihistory.remember(result, problem)
                answer = snapshot.sanitize(asdict(result))
                return {"analysis": answer}

            self._run_shell_job(notify, request, "Не удалось получить разбор от поставщика.")
            return None

        return self._begin_operation("ai-diagnostics", analyze)

    def ai_history(self, payload: dict) -> dict:
        clear = payload.get("clear", False)
        if type(clear) is not bool:
            raise ApiError(400, "Укажите clear как true или false.")

        def history(ensure_current, _notify):
            action = "Очистить" if clear else "Показать"
            if not self._confirm(
                None, "История диагностики", f"{action} историю разборов?",
                action=action, danger=clear, on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            if clear:
                aihistory.clear()
                return {"state": "done"}
            entries = snapshot.sanitize([asdict(entry) for entry in aihistory.load()])
            return {"state": "done", "entries": entries}

        return self._begin_operation("ai-history", history)

    @staticmethod
    def _run_shell_job(notify, function, error: str) -> None:
        notify(state="running")

        def run():
            try:
                notify(state="done", **function())
            except ApiError as api_error:
                notify(state="failed", error=str(api_error))
            except Exception as exc:  # noqa: BLE001 — исключение провайдера может содержать личные данные
                log.warning("Фоновая операция оболочки завершилась ошибкой: %s", type(exc).__name__)
                notify(state="failed", error=error)

        Thread(target=run, daemon=True).start()

    def system_settings(self, _payload: dict) -> dict:
        settings = self.controller.settings
        game = gamefilter.load()
        return {
            "runMode": settings.run_mode, "windowsAutostart": settings.autostart_with_windows,
            "trayStyle": settings.tray_style, "trayStyles": list(TRAY_STYLES.values()),
            "scale": settings.ui_scale, "scales": list(SCALES.values()),
            "shortcuts": {kind: shortcut.exists(kind) for kind in shortcut.TITLES},
            "gameFilter": {
                "mode": game.mode, "tcpRange": game.tcp_range, "udpRange": game.udp_range,
            },
            "ipsetMode": ipset.status(),
        }

    def set_run_mode(self, payload: dict) -> dict:
        mode = payload.get("mode")
        if mode not in ("service", "process"):
            raise ApiError(400, "Выберите service или process.")
        try:
            self.window.views["settings"].set_run_mode(mode)
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить режим запуска.") from error
        return {"runMode": mode}

    def set_tray_style(self, payload: dict) -> dict:
        style = payload.get("style")
        if style not in TRAY_STYLES.values():
            raise ApiError(400, "Неизвестный вид значка.")
        try:
            self.window.views["settings"].set_tray_style(style)
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить вид значка.") from error
        return {"trayStyle": style}

    def set_windows_autostart(self, payload: dict) -> dict:
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ApiError(400, "Укажите enabled как true или false.")

        def change(ensure_current, _notify):
            if enabled and not self._confirm(
                None, "Автозапуск Windows", "Запускать ZapretXmel вместе с Windows?",
                action="Включить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            if not self.window.views["settings"].set_windows_autostart(enabled):
                raise ApiError(500, "Не удалось изменить автозапуск.")
            return {"state": "done", "enabled": enabled}

        return self._begin_operation("windows-autostart", change)

    def set_shortcut(self, payload: dict) -> dict:
        kind, enabled = payload.get("kind"), payload.get("enabled")
        if not isinstance(kind, str) or kind not in shortcut.TITLES or type(enabled) is not bool:
            raise ApiError(400, "Укажите desktop или start_menu и enabled.")
        if enabled and not shortcut.exists(kind) and not shortcut.create(where=kind):
            raise ApiError(500, "Не удалось создать ярлык.")
        if not enabled and shortcut.exists(kind) and not shortcut.remove(where=kind):
            raise ApiError(500, "Не удалось удалить ярлык.")
        return {"enabled": shortcut.exists(kind)}

    def set_game_filter(self, payload: dict) -> dict:
        current = gamefilter.load()
        mode = payload.get("mode", current.mode)
        tcp, udp = payload.get("tcpRange", current.tcp_range), payload.get(
            "udpRange", current.udp_range,
        )
        if (mode not in ("disabled", "all", "tcp", "udp")
                or not isinstance(tcp, str) or not isinstance(udp, str)
                or not (tcp := gamefilter.validate_range(tcp))
                or not (udp := gamefilter.validate_range(udp))):
            raise ApiError(400, "Укажите режим и допустимые диапазоны портов.")
        if not self.controller.status.core_present:
            raise ApiError(409, "Сначала установите ядро.")
        try:
            gamefilter.save(gamefilter.GameFilter(mode=mode, tcp_range=tcp, udp_range=udp))
        except OSError as error:
            raise ApiError(500, "Не удалось сохранить игровой фильтр.") from error
        return {"mode": mode, "tcpRange": tcp, "udpRange": udp}

    def set_ipset_mode(self, payload: dict) -> dict:
        mode = payload.get("mode")
        if not isinstance(mode, str) or mode not in ipset.LABELS:
            raise ApiError(400, "Выберите any, none или loaded.")
        try:
            ipset.set_mode(mode)
        except FileNotFoundError as error:
            raise ApiError(409, "Список IP-адресов не скачан.") from error
        except OSError as error:
            raise ApiError(500, "Не удалось изменить режим IP-набора.") from error
        return {"mode": ipset.status()}

    def fake_packets(self, _payload: dict) -> dict:
        return {"sources": [path.stem for path in fakes.available()],
                "slots": [asdict(slot) for slot in fakes.slots()]}

    def set_fake_packet(self, payload: dict) -> dict:
        slot, source = payload.get("slot"), payload.get("source")
        if (not isinstance(slot, str) or slot not in fakes.ACTIVE_SLOTS
                or not isinstance(source, str)
                or source not in {path.stem for path in fakes.available()}):
            raise ApiError(400, "Укажите слот и файл из списка.")
        try:
            fakes.replace(slot, source)
        except (FileNotFoundError, ValueError) as error:
            raise ApiError(400, str(error)) from error
        except OSError as error:
            raise ApiError(500, "Не удалось заменить фейковый пакет.") from error
        return self.fake_packets({})

    def relocate_installation(self, _payload: dict) -> dict:
        if not selfupdate.is_frozen() or paths.is_scoop():
            raise ApiError(409, "Эту сборку нельзя перенести из программы.")

        def relocate(ensure_current, notify):
            folder = self._choose_file("Куда перенести ZapretXmel", "", directory=True)
            if folder is None:
                return {"state": "cancelled"}
            status: dict = {}
            view = self.window.views["settings"]

            def report(**change):
                status.update(change)
                notify(**change)

            def begin():
                ensure_current()
                notify(state="running")

            if not view.relocate_to(folder, guard=begin, notify=report):
                return status or {"state": "cancelled"}
            return None

        return self._begin_operation("relocate-installation", relocate)

    def remove_component(self, payload: dict) -> dict:
        component = payload.get("component")
        if component not in ("core", "proxy", "all"):
            raise ApiError(400, "Выберите core, proxy или all.")

        def remove(ensure_current, notify):
            status: dict = {}

            def report(**change):
                status.update(change)
                notify(**change)

            def begin():
                ensure_current()
                notify(state="running")

            if not self.window.views["settings"].remove_component(
                component, guard=begin, notify=report,
            ):
                return status or {"state": "cancelled"}
            return None

        return self._begin_operation("remove-component", remove)

    def set_ui_scale(self, payload: dict) -> dict:
        scale = payload.get("scale")
        if type(scale) not in (int, float) or scale not in SCALES.values():
            raise ApiError(400, "Выберите масштаб из списка.")

        def change(ensure_current, _notify):
            if self.controller.settings.ui_scale == scale:
                return {"state": "done"}
            if not self._confirm(
                None, "Масштаб интерфейса", "Применить масштаб и перезапустить ZapretXmel?",
                action="Перезапустить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            if not self.window.views["settings"].restart_with_setting("ui_scale", scale):
                raise ApiError(500, "Не удалось перезапустить программу.")
            return {"state": "done"}

        return self._begin_operation("ui-scale", change)

    def operation_status(self, _payload: dict) -> dict:
        with self._operation_lock:
            return {"operation": self._operation.copy() if self._operation is not None else None}

    @property
    def operation_busy(self) -> bool:
        with self._operation_lock:
            return (
                self._operation is not None
                and self._operation["state"] in {"waiting", "running"}
            )

    def _begin_operation(self, kind: str, action) -> dict:
        if self.operation_busy:
            raise ApiError(409, "Дождитесь окончания операции оболочки.")
        self._operation_id += 1
        operation = {"id": self._operation_id, "kind": kind, "state": "waiting"}
        with self._operation_lock:
            self._operation = operation
        session = getattr(self.window, "_web_ui_session", None)

        def notify(**change):
            with self._operation_lock:
                operation.update(change)

        def ensure_current():
            if self._closed or getattr(self.window, "_web_ui_session", None) is not session:
                raise ApiError(409, "Сеанс оболочки завершён.")
            if not self.window._program_idle() or self.controller.picking:
                raise ApiError(409, "Программа занята другой операцией.")

        def run():
            try:
                ensure_current()
                result = action(ensure_current, notify)
                if result is not None:
                    notify(**result)
            except ApiError as error:
                notify(state="failed", error=str(error))
            except (OSError, backup.BackupError):
                notify(state="failed", error="Не удалось выполнить операцию с выбранным файлом.")
            except Exception:  # noqa: BLE001 — ошибка таймера не должна выйти в цикл Qt
                log.exception("Ошибка фоновой операции оболочки %s", kind)
                notify(state="failed", error="Не удалось выполнить операцию.")

        QTimer.singleShot(100, run)
        return {"accepted": True, "operationId": operation["id"]}

    @staticmethod
    def _choose_file(
        title: str, pattern: str, *, save_as: str = "", directory: bool = False,
    ) -> Path | None:
        dialog = QFileDialog(None, title, "", pattern)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        if directory:
            dialog.setFileMode(QFileDialog.FileMode.Directory)
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        else:
            dialog.setFileMode(
                QFileDialog.FileMode.AnyFile if save_as else QFileDialog.FileMode.ExistingFile,
            )
        if save_as:
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setDefaultSuffix(Path(save_as).suffix.lstrip("."))
            dialog.selectFile(save_as)
        return Path(dialog.selectedFiles()[0]) if dialog.exec() else None

    def choose_profile_application(self, payload: dict) -> dict:
        original = self._profile(payload)
        if original.name in self.controller.status.active_profiles:
            raise ApiError(409, "Сначала остановите профиль.")

        def bind(ensure_current, _notify):
            path = self._choose_file("Приложение для профиля", "Программы (*.exe)")
            if path is None:
                return {"state": "cancelled"}
            if path.suffix.casefold() != ".exe" or not path.is_file():
                raise ApiError(400, "Выберите установленное приложение (.exe).")
            ensure_current()
            profile = self._profile({"name": original.name})
            if profile.name in self.controller.status.active_profiles:
                raise ApiError(409, "Сначала остановите профиль.")
            profile = replace(profile, exe=str(path))
            appprofile.save(profile)
            self.window.views["profiles"]._reload_profiles()
            return {"state": "done", "profile": self._profile_data(profile)}

        return self._begin_operation("choose-profile-application", bind)

    def transfer_backup(self, payload: dict) -> dict:
        direction = payload.get("direction")
        if direction not in ("import", "export"):
            raise ApiError(400, "Укажите import или export.")

        def transfer(ensure_current, notify):
            settings = self.window.views["settings"]
            if direction == "export":
                path = self._choose_file("Выгрузить настройки", "Архив (*.zip)",
                                         save_as="ZapretXmel-настройки.zip")
                if path is None:
                    return {"state": "cancelled"}
                ensure_current()
                notify(state="running")
                return {"state": "done", "fileCount": settings.export_backup(path)}
            path = self._choose_file("Загрузить настройки", "Архив (*.zip)")
            if path is None or not self._confirm(
                None, "Загрузить настройки", "Загружайте только свой архив.",
                "Настройки и одноимённые файлы будут заменены. Стратегии из архива "
                "могут запускаться с правами администратора.",
                action="Загрузить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            notify(state="running")
            result = settings.restore_backup(path)
            return {"state": "done", "fileCount": len(result.restored),
                    "skippedCount": len(result.skipped)}

        return self._begin_operation(f"{direction}-backup", transfer)

    def start_update(self, payload: dict) -> dict:
        component = payload.get("component")
        if component not in app_updates.ALL_SOURCES:
            raise ApiError(400, "Доступны app, core и proxy.")
        if component == app_updates.SOURCE_APP and (
            not selfupdate.is_frozen() or paths.is_scoop()
        ):
            raise ApiError(409, "Эта сборка обновляется вне программы.")
        available = next((
            item for item in self.controller.update_service.available
            if item.source == component and item.release is not None
        ), None)
        if available is None:
            status = self.controller.status
            missing = (
                component == app_updates.SOURCE_CORE and not status.core_present
                or component == app_updates.SOURCE_PROXY and not status.telegram_installed
            )
            if not missing:
                raise ApiError(409, "Сначала проверьте наличие новой версии.")

        def install(ensure_current, notify):
            title = {"app": "программу", "core": "ядро", "proxy": "прокси"}[component]
            if not self._confirm(
                None, "Установка обновления", f"Обновить {title}?",
                "Во время установки возможен краткий перерыв в работе.",
                action="Обновить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            def observe(state: UpdateState):
                if state.phase in ("starting", "running"):
                    notify(state="running", percent=state.percent)
                elif state.phase == "done":
                    notify(
                        state="done", percent=state.percent, version=state.version,
                        restartRequired=component == app_updates.SOURCE_APP,
                    )
                else:
                    notify(
                        state="failed",
                        error="Не удалось установить обновление. Подробности в журнале.",
                    )

            release = available.release if available is not None else None
            if not self.controller.update_service.start(
                component, release, origin="shell", observe=observe,
            ):
                raise ApiError(409, "Обновление сейчас недоступно.")
            return None

        return self._begin_operation("update-component", install)

    def restart_for_update(self, _payload: dict) -> dict:
        version = selfupdate.staged_version()
        if not version:
            raise ApiError(409, "Нет подготовленного обновления.")

        def restart(ensure_current, _notify):
            if not self._confirm(
                None, "Перезапуск ZapretXmel", f"Запустить версию {version}?",
                action="Перезапустить", on_top=True,
            ):
                return {"state": "cancelled"}
            ensure_current()
            if selfupdate.staged_version() != version:
                raise ApiError(409, "Подготовленная версия изменилась.")
            if not self.window._restart_after_update(version):
                raise ApiError(500, "Не удалось перезапустить программу.")
            return {"state": "done", "version": version}

        return self._begin_operation("restart-for-update", restart)

    def install_component(self, payload: dict) -> dict:
        from app.core.updater import selfupdate

        component = payload.get("component")
        if component not in ("app", "core", "proxy"):
            raise ApiError(400, "Доступны app, core и proxy.")
        section = "telegram" if component == "proxy" else "updates"

        def confirm_install(view):
            if component == "app" and (
                getattr(view, "_new_app", None) is None and not selfupdate.staged_version()
            ):
                view._check_app()
                return
            titles = {"app": "программу", "core": "ядро", "proxy": "прокси"}
            if not dialogs.confirm(
                view, "Установка обновления", f"Обновить {titles[component]}?",
                "Во время установки возможен краткий перерыв в работе.", action="Обновить",
            ):
                return
            if component == "app":
                view._update_app()
            elif component == "core":
                view.install_core()
            elif telegram.is_installed():
                self.window.navigate("updates")
                self.window.views["updates"]._update_proxy()
            else:
                view.install_proxy()

        return self._show_native(section, confirm_install)

    def rotate_proxy_key(self, _payload: dict) -> dict:
        return self._show_native("telegram", lambda view: view._new_key())

    def open_proxy_link(self, _payload: dict) -> dict:
        return self._show_native("telegram", lambda view: view._open_link())

    def native_command(self, payload: dict) -> dict:
        command = payload.get("command")
        if not isinstance(command, str) or command not in NATIVE_COMMANDS:
            raise ApiError(400, "Неизвестная штатная команда.")
        section, method = NATIVE_COMMANDS[command]
        method, _, argument = method.partition(":")
        return self._show_native(
            section, lambda view: getattr(view, method)(*([argument] if argument else [])),
        )

    def open_native(self, payload: dict) -> dict:
        section = payload.get("section")
        if section not in NATIVE_SECTIONS:
            raise ApiError(400, "Неизвестный штатный раздел.")
        return self._show_native(section)

    def _show_native(self, section: str, action=None) -> dict:
        session = getattr(self.window, "_web_ui_session", None)

        def open_section():
            if self._closed or getattr(self.window, "_web_ui_session", None) is not session:
                return
            self.window.present()
            if section == "help":
                self.window._open_help()
            else:
                self.window.navigate(section)
                if action is not None and self.window._program_idle():
                    action(self.window.views[section])

        QTimer.singleShot(100, open_section)
        return {"accepted": True}


READ_ACTIONS = {
    "capabilities": ShellActions.capabilities, "overview": ShellActions.overview,
    "appearance": ShellActions.appearance, "profiles": ShellActions.profiles,
    "list-types": ShellActions.list_types, "proxy-settings": ShellActions.proxy_settings,
    "autopick": ShellActions.autopick, "diagnostics": ShellActions.diagnostics,
    "updates": ShellActions.updates, "list-catalog": ShellActions.catalog_status,
    "app-settings": ShellActions.app_settings, "connection-check": ShellActions.connection_check,
    "network-diagnostics": ShellActions.network_diagnostics,
    "operation-status": ShellActions.operation_status,
    "record-apps": ShellActions.record_apps, "profile-record": ShellActions.profile_record,
    "ai-providers": ShellActions.ai_providers, "system-settings": ShellActions.system_settings,
    "fake-packets": ShellActions.fake_packets,
    "maintenance": ShellActions.maintenance, "vpn-targets": ShellActions.vpn_targets,
    "help-content": ShellActions.help_content, "release-notes": ShellActions.release_notes,
    "ai-dns": ShellActions.ai_dns_status, "youtube-ws": ShellActions.youtube_ws,
    "gaming-profiles": ShellActions.gaming_profiles,
}
WRITE_ACTIONS = {
    "open-native": ShellActions.open_native, "native-command": ShellActions.native_command,
    "strategy-details": ShellActions.strategy_details, "set-favorite": ShellActions.set_favorite,
    "apply-strategy": ShellActions.apply_strategy,
    "check-strategies": ShellActions.check_strategies,
    "merge-strategies": ShellActions.merge_strategies, "quick-check": ShellActions.quick_check,
    "cancel-repair": ShellActions.cancel_repair,
    "run-network-diagnostics": ShellActions.run_network_diagnostics,
    "font-support": ShellActions.font_support, "set-font": ShellActions.set_font,
    "duplicate-strategy": ShellActions.duplicate_strategy,
    "read-profile": ShellActions.read_profile, "save-profile": ShellActions.save_profile,
    "remove-profile": ShellActions.remove_profile, "edit-profile": ShellActions.edit_profile,
    "set-app-settings": ShellActions.set_app_settings,
    "parse-list": ShellActions.parse_list, "refresh-list-catalog": ShellActions.refresh_catalog,
    "fetch-catalog-list": ShellActions.fetch_catalog_list, "read-logs": ShellActions.read_logs,
    "install-component": ShellActions.install_component,
    "start-update": ShellActions.start_update,
    "restart-for-update": ShellActions.restart_for_update,
    "transfer-backup": ShellActions.transfer_backup,
    "choose-profile-application": ShellActions.choose_profile_application,
    "start-profile-record": ShellActions.start_profile_record,
    "save-profile-record": ShellActions.save_profile_record,
    "cancel-profile-record": ShellActions.cancel_profile_record,
    "configure-ai-key": ShellActions.configure_ai_key, "ai-models": ShellActions.ai_models,
    "run-ai-diagnostics": ShellActions.run_ai_diagnostics, "ai-history": ShellActions.ai_history,
    "set-run-mode": ShellActions.set_run_mode, "set-tray-style": ShellActions.set_tray_style,
    "set-windows-autostart": ShellActions.set_windows_autostart,
    "set-shortcut": ShellActions.set_shortcut, "set-game-filter": ShellActions.set_game_filter,
    "set-ipset-mode": ShellActions.set_ipset_mode, "set-fake-packet": ShellActions.set_fake_packet,
    "set-ui-scale": ShellActions.set_ui_scale,
    "relocate-installation": ShellActions.relocate_installation,
    "start-repair": ShellActions.start_repair, "import-strategy": ShellActions.import_strategy,
    "transfer-list": ShellActions.transfer_list, "clear-discord-cache": ShellActions.clear_discord,
    "support-report": ShellActions.support_report,
    "open-host-item": ShellActions.open_host_item,
    "export-diagnostics": ShellActions.export_diagnostics,
    "set-update-policy": ShellActions.set_update_policy,
    "rollback-core": ShellActions.rollback_core, "set-hosts": ShellActions.set_hosts,
    "refresh-ipset": ShellActions.refresh_ipset,
    "set-vpn-target": ShellActions.set_vpn_target,
    "remove-component": ShellActions.remove_component,
    "rotate-proxy-key": ShellActions.rotate_proxy_key,
    "open-proxy-link": ShellActions.open_proxy_link,
    "read-list": ShellActions.read_list, "save-list": ShellActions.save_list,
    "set-appearance": ShellActions.set_appearance, "set-profile": ShellActions.set_profile,
    "set-proxy-settings": ShellActions.set_proxy_settings,
    "start-autopick": ShellActions.start_autopick, "cancel-autopick": ShellActions.cancel_autopick,
    "apply-autopick": ShellActions.apply_autopick, "run-diagnostics": ShellActions.run_diagnostics,
    "check-updates": ShellActions.check_updates,
    "set-ai-dns": ShellActions.set_ai_dns, "set-youtube-ws": ShellActions.set_youtube_ws,
    "add-gaming-profile": ShellActions.add_gaming_profile,
}
UNGUARDED_ACTIONS = {
    "open-native", "read-list", "strategy-details", "read-profile", "parse-list", "read-logs",
    "cancel-autopick", "cancel-repair", "font-support", "cancel-profile-record",
}

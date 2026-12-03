"""Проверки расширения API оболочек."""

from types import SimpleNamespace

import pytest

from app.ui import shell_api
from app.ui.shell_api import ApiError, ShellActions


def test_native_handoff_preserves_selection_and_does_not_open_stale_session(monkeypatch):
    callbacks, visible = [], []
    monkeypatch.setattr(shell_api, "QTimer", SimpleNamespace(
        singleShot=lambda delay, callback: callbacks.append(callback),
    ))
    settings = SimpleNamespace(desktop_shell="github:paper")
    window = SimpleNamespace(
        controller=SimpleNamespace(settings=settings), _web_ui_session=object(),
        present=lambda: visible.append("window"), navigate=visible.append,
    )
    actions = ShellActions(window)
    assert actions.open_native({"section": "updates"})["accepted"]
    callbacks.pop()()
    assert visible == ["window", "updates"] and settings.desktop_shell == "github:paper"
    actions.open_native({"section": "profiles"})
    window._web_ui_session = object()
    callbacks.pop()()
    assert visible == ["window", "updates"]


@pytest.mark.parametrize("section", ["unknown", "../settings", {"section": "logs"}])
def test_native_handoff_only_accepts_public_sections(section):
    actions = ShellActions(SimpleNamespace(controller=object()))
    with pytest.raises(ApiError) as failure:
        actions.open_native({"section": section})
    assert failure.value.status == 400


def test_capabilities_keeps_the_old_methods():
    actions = ShellActions(SimpleNamespace(controller=object()))
    result = actions.capabilities({})
    assert {"state", "strategies", "preferences"} <= set(result["get"])
    assert {"set-bypass", "set-proxy", "select-strategy", "open-native"} <= set(result["post"])


def test_settings_api_cannot_write_private_preferences():
    actions = ShellActions(SimpleNamespace(controller=object()))
    with pytest.raises(ApiError) as failure:
        actions.set_appearance({"values": {"desktop_shell": "github:paper"}})
    assert failure.value.status == 400


@pytest.mark.parametrize("command", ["../settings", "_remove", "export-backup:extra", []])
def test_native_command_rejects_unregistered_targets(command):
    actions = ShellActions(SimpleNamespace(controller=object()))
    with pytest.raises(ApiError) as failure:
        actions.native_command({"command": command})
    assert failure.value.status == 400


def test_shell_profile_create_edit_and_name_collision(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_api.appprofile, "profiles_dir", lambda: tmp_path)
    controller = SimpleNamespace(status=SimpleNamespace(active_profiles=[]))
    actions = ShellActions(SimpleNamespace(
        controller=controller, views={"profiles": SimpleNamespace(_reload_profiles=lambda: None)},
    ))
    result = actions.save_profile({
        "name": "Игра", "create": True, "addresses": ["203.0.113.1", "203.0.113.1"],
        "tcpPorts": [443, 443],
    })
    assert result["addresses"] == ["203.0.113.1"]
    assert result["tcpPorts"] == [443]
    assert actions.save_profile({"name": "Игра", "udpPorts": [80]})["udpPorts"] == [80]
    with pytest.raises(ApiError) as duplicate:
        actions.save_profile({"name": "игра", "create": True})
    assert duplicate.value.status == 409
    controller.status.active_profiles.append("Игра")
    with pytest.raises(ApiError) as active:
        actions.save_profile({"name": "Игра", "udpPorts": [90]})
    assert active.value.status == 409


def test_proxy_settings_validates_lists_and_preserves_private_config(monkeypatch):
    proxy = shell_api.telegram
    config = {"secret": "private-value", "host": "127.0.0.1"}
    monkeypatch.setattr(proxy, "read_config", lambda: dict(config))
    monkeypatch.setattr(proxy, "write_config", config.update)
    actions = ShellActions(SimpleNamespace(
        controller=SimpleNamespace(_telegram_task=None),
        views={"telegram": SimpleNamespace(_apply_to_running=lambda _: None)},
    ))
    result = actions.set_proxy_settings({"values": {
        "dc_ip": ["2:149.154.167.220", "4:149.154.167.220"],
        "cfproxy_worker_enabled": True, "cfproxy_worker_domain": ["test.example"],
    }})
    assert config["secret"] == "private-value"
    assert "secret" not in result["values"]
    assert result["values"]["cfproxy_worker_domain"] == ["test.example"]
    assert len(result["values"]["dc_ip"]) == 2
    for changes in ({"secret": "overwrite"}, {"dc_ip": ["2:127.0.0.1\n4:127.0.0.1"]},
                    {"cfproxy_worker_domain": []}):
        with pytest.raises(ApiError) as failure:
            actions.set_proxy_settings({"values": changes})
        assert failure.value.status == 400


def test_catalog_background_fetch_and_target(monkeypatch):
    from time import monotonic, sleep

    entry = shell_api.community.Entry("list", "Title", "Description", "Author", "domain", "lists/a")
    monkeypatch.setattr(shell_api.community, "catalog", lambda: [entry])
    monkeypatch.setattr(shell_api.community, "fetch", lambda selected: (["example.test"], ["?"]))
    actions = ShellActions(SimpleNamespace(controller=object()))

    def wait_result():
        deadline = monotonic() + 2
        while monotonic() < deadline:
            result = actions.catalog_status({})
            if not result["running"] and len(result) > 1:
                return result
            sleep(0.01)
        pytest.fail("Catalog worker did not report a result")

    assert actions.refresh_catalog({}) == {"accepted": True}
    assert wait_result()["lists"][0]["id"] == "list"
    assert actions.fetch_catalog_list({"id": "list"}) == {"accepted": True}
    assert wait_result()["entries"] == ["example.test"]


def test_app_settings_validates_batch_before_saving(monkeypatch):
    from app.core.config import Settings

    settings = Settings()
    saved = []
    monkeypatch.setattr(Settings, "save", lambda self: saved.append(self.probe_timeout))
    actions = ShellActions(SimpleNamespace(controller=SimpleNamespace(
        settings=settings, restart_watch=lambda: saved.append("watch"),
    )))
    with pytest.raises(ApiError):
        actions.set_app_settings({"values": {"probeTimeout": 8, "probeParallel": True}})
    assert not saved
    assert actions.set_app_settings({"values": {"probeTimeout": 8}})["probeTimeout"] == 8
    assert saved == [8, "watch"]


def _interactive_actions(monkeypatch, controller=None, views=None):
    callbacks = []
    monkeypatch.setattr(shell_api, "QTimer", SimpleNamespace(
        singleShot=lambda _delay, callback: callbacks.append(callback),
    ))
    window = SimpleNamespace(
        _web_ui_session=object(), _program_idle=lambda: True, _found_updates=[],
        controller=controller or SimpleNamespace(picking=False), views=views or {},
    )
    return ShellActions(window), callbacks


def test_update_reports_progress_without_native_handoff(monkeypatch):
    updates = []
    monkeypatch.setattr(shell_api.dialogs, "confirm", lambda *args, **kwargs: True)
    def start(source, _release, *, origin, observe):
        assert origin == "shell"
        updates.append((source, observe))
        return True

    controller = SimpleNamespace(
        picking=False, status=SimpleNamespace(telegram_installed=False),
        update_service=SimpleNamespace(start=start, available=[]),
    )
    actions, callbacks = _interactive_actions(monkeypatch, controller)
    started = actions.start_update({"component": "proxy"})
    assert actions.operation_status({})["operation"]["state"] == "waiting"
    callbacks.pop()()
    assert updates[0][0] == "proxy"
    updates[0][1](shell_api.UpdateState("proxy", "shell", "running", 32))
    assert actions.operation_status({})["operation"]["percent"] == 32
    updates[0][1](shell_api.UpdateState("proxy", "shell", "done", 100, version="1.2.3"))
    result = actions.operation_status({})["operation"]
    assert result["id"] == started["operationId"] and result["state"] == "done"


def test_shell_backup_cancels_when_session_changes_in_confirmation(monkeypatch, tmp_path):
    actions, callbacks = _interactive_actions(monkeypatch, views={"settings": object()})
    monkeypatch.setattr(actions, "_choose_file", lambda *args, **kwargs: tmp_path / "test.zip")

    def confirm(*_args, **_kwargs):
        actions.window._web_ui_session = object()
        return True

    monkeypatch.setattr(shell_api.dialogs, "confirm", confirm)
    actions.transfer_backup({"direction": "import"})
    callbacks.pop()()
    result = actions.operation_status({})["operation"]
    assert result["state"] == "failed"
    assert "Сеанс" in result["error"]


def test_shell_binds_selected_exe_without_returning_path(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_api.appprofile, "profiles_dir", lambda: tmp_path)
    shell_api.appprofile.save(shell_api.appprofile.Profile("Test"))
    executable = tmp_path / "chosen.exe"
    executable.touch()

    controller = SimpleNamespace(picking=False, status=SimpleNamespace(active_profiles=[]))
    actions, callbacks = _interactive_actions(
        monkeypatch, controller,
        {"profiles": SimpleNamespace(_reload_profiles=lambda: None)},
    )
    monkeypatch.setattr(actions, "_choose_file", lambda *args, **kwargs: executable)
    actions.choose_profile_application({"name": "Test"})
    callbacks.pop()()
    assert shell_api.appprofile.load_all()[0].exe == str(executable)
    profile = actions.operation_status({})["operation"]["profile"]
    assert profile["hasApplication"]
    assert "exe" not in profile and str(executable) not in repr(profile)


def test_record_profile_uses_selected_exe_and_discards_on_close(monkeypatch, tmp_path):
    program = shell_api.appprofile.Program(str(tmp_path / "chosen.exe"), "Example", (123,))
    monkeypatch.setattr(shell_api.appprofile, "running_programs", lambda: [program])
    monkeypatch.setattr(shell_api.appprofile, "pids_of", lambda _exe: {456})
    monkeypatch.setattr(shell_api.dialogs, "confirm", lambda *args, **kwargs: True)
    calls = []

    def make_recorder(pids, *, exe):
        calls.append((pids, exe))
        return SimpleNamespace(seen={})

    monkeypatch.setattr(shell_api.appprofile, "Recorder", make_recorder)
    actions, callbacks = _interactive_actions(monkeypatch)

    class Timer:
        singleShot = staticmethod(lambda _delay, callback: callbacks.append(callback))

        def __init__(self, _parent):
            self.timeout = SimpleNamespace(connect=lambda _slot: None)
            self.active = False

        def start(self, _interval):
            self.active = True

        def stop(self):
            self.active = False

        def deleteLater(self):  # noqa: N802 - Qt method
            pass

        def isActive(self):  # noqa: N802 - Qt method
            return self.active

    monkeypatch.setattr(shell_api, "QTimer", Timer)
    choices = actions.record_apps({})["apps"]
    assert str(tmp_path) not in repr(choices)
    actions.start_profile_record({"id": choices[0]["id"]})
    callbacks.pop()()
    assert actions.profile_record({})["running"]
    assert calls == [({456}, program.exe)]
    actions.close()
    assert not actions.profile_record({})["hasRecording"]


def test_ai_declining_confirmation_does_not_send_snapshot(monkeypatch):
    actions, callbacks = _interactive_actions(monkeypatch)
    monkeypatch.setattr(shell_api.ai, "has_key", lambda _provider: True)
    monkeypatch.setattr(shell_api.dialogs, "confirm", lambda *args, **kwargs: False)
    monkeypatch.setattr(shell_api.snapshot, "build", lambda: pytest.fail("snapshot accessed"))
    provider = shell_api.ai.PROVIDERS[0].id
    actions.run_ai_diagnostics({"provider": provider, "problem": "A test issue"})
    callbacks.pop()()
    assert actions.operation_status({})["operation"]["state"] == "cancelled"


def test_api_rejects_non_catalog_fake_packet_path():
    actions = ShellActions(SimpleNamespace(controller=object()))
    slot = next(iter(shell_api.fakes.ACTIVE_SLOTS))
    with pytest.raises(ApiError) as failure:
        actions.set_fake_packet({"slot": slot, "source": "../outside"})
    assert failure.value.status == 400



@pytest.mark.parametrize("appearance", [{}, {"background": "#101827", "width": 520}])
def test_shell_confirmation_uses_only_the_current_session_style(monkeypatch, appearance):
    callbacks, confirmations = [], []
    monkeypatch.setattr(shell_api, "QTimer", SimpleNamespace(
        singleShot=lambda _delay, callback: callbacks.append(callback),
    ))

    def decline(*args, **kwargs):
        confirmations.append((args, kwargs))
        return False

    monkeypatch.setattr(shell_api.dialogs, "confirm", decline)
    window = SimpleNamespace(controller=SimpleNamespace(picking=False), _program_idle=lambda: True)
    actions = ShellActions(window, appearance)
    accepted = actions.clear_discord({})
    assert actions.capabilities({})["dialogStyle"] == 1
    callbacks.pop()()
    operation = actions.operation_status({})["operation"]
    assert operation["id"] == accepted["operationId"] and operation["state"] == "cancelled"
    args, kwargs = confirmations[0]
    assert args[1] == "Кеш Discord"
    assert kwargs["action"] == "Очистить"
    assert kwargs.get("appearance", {}) == appearance

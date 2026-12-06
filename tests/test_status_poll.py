"""Запрос состояния выполняется без запуска sc в обычном сценарии."""

from contextlib import nullcontext
from ctypes import POINTER, cast
from types import SimpleNamespace

import pytest

from app.core import processes, service, status_client


def test_native_status_closes_both_handles(monkeypatch):
    closed = []

    def query(handle, result):
        assert handle == 22
        cast(result, POINTER(service._ServiceStatus)).contents.state = 4
        return True

    api = SimpleNamespace(
        OpenSCManagerW=lambda *args: 11,
        OpenServiceW=lambda *args: 22,
        QueryServiceStatus=query,
        CloseServiceHandle=closed.append,
    )
    monkeypatch.setattr(service, "_scm_api", lambda: api)
    assert service.query_state() == "running"
    assert closed == [22, 11]


@pytest.mark.parametrize(("state", "pid"), [(4, 321), (2, None), (1, None)])
def test_running_pid_ignores_nonrunning_service(monkeypatch, state, pid):
    closed = []

    def query(handle, level, result, size, needed):
        assert (handle, level, size) == (22, 0, 36)
        status = cast(result, POINTER(service._ServiceStatusProcess)).contents
        status.state = state
        status.pid = 321
        return True

    api = SimpleNamespace(
        OpenSCManagerW=lambda *args: 11,
        OpenServiceW=lambda *args: 22,
        QueryServiceStatusEx=query,
        CloseServiceHandle=closed.append,
    )
    monkeypatch.setattr(service, "_scm_api", lambda: api)
    assert service.running_pid("sample") == pid
    assert closed == [22, 11]


@pytest.mark.parametrize(
    ("pid", "reply", "expected"),
    [
        (123, b"\x02", ("running", True)),
        (123, b"\x04", ("start_pending", False)),
        (123, TimeoutError(), ("start_pending", False)),
        (None, None, ("start_pending", False)),
    ],
)
def test_core_status_prefers_definite_helper_reply(monkeypatch, pid, reply, expected):
    def exchange(expected_pid, command):
        assert expected_pid == pid == 123
        assert command == b"\x01"
        if isinstance(reply, OSError):
            raise reply
        return reply

    monkeypatch.setattr(service, "running_pid", lambda name: pid)
    monkeypatch.setattr(service, "query_state", lambda: "start_pending")
    monkeypatch.setattr(status_client, "_exchange", exchange)

    assert status_client.core_status() == expected


def test_core_control_uses_fixed_bytes_and_refuses_denial(monkeypatch):
    commands = []

    def request(command):
        commands.append(command)
        return b"\x07" if command == b"\x03" else b"\x06"

    monkeypatch.setattr(status_client, "_request", request)
    assert status_client.can_control_core()
    status_client.control_core(enable=True)
    with pytest.raises(service.ServiceError):
        status_client.control_core(enable=False)
    assert commands == [b"\x04", b"\x02", b"\x03"]


def test_standard_interface_requires_setup_permission_and_writable_data(monkeypatch, tmp_path):
    monkeypatch.setattr(status_client.paths, "is_installed", lambda: False)
    monkeypatch.setattr(status_client.paths, "uses_protected_core", lambda: False)
    monkeypatch.setattr(status_client, "can_control_core", lambda: True)
    monkeypatch.setattr(status_client.paths, "data_dir", lambda: tmp_path / "missing")
    monkeypatch.setattr(status_client.paths, "config_file", lambda: tmp_path / "config.json")
    assert not status_client.ready_for_user_interface()

    monkeypatch.setattr(status_client.paths, "is_installed", lambda: True)
    assert not status_client.ready_for_user_interface()
    monkeypatch.setattr(status_client.paths, "data_dir", lambda: tmp_path)
    assert status_client.ready_for_user_interface()
    monkeypatch.setattr(status_client, "can_control_core", lambda: False)
    assert not status_client.ready_for_user_interface()


def test_protected_setup_can_show_gui_before_core_is_installed(monkeypatch):
    monkeypatch.setattr(status_client.paths, "is_installed", lambda: True)
    monkeypatch.setattr(status_client.paths, "uses_protected_core", lambda: True)
    monkeypatch.setattr(status_client, "_request", lambda name: b"\x01")
    assert status_client.ready_for_user_interface()

    monkeypatch.setattr(status_client, "_request", lambda name: None)
    assert not status_client.ready_for_user_interface()


def test_protected_setup_separates_user_config_from_core(monkeypatch, tmp_path):
    paths = status_client.paths
    machine = tmp_path / "machine"
    local = tmp_path / "local"
    old_data = machine / "data"
    old_data.mkdir(parents=True)
    (old_data / "config.json").write_text('{"saved": true}', encoding="utf-8")
    (machine / "protected-core.ini").touch()

    monkeypatch.setattr(paths, "app_root", lambda: machine)
    monkeypatch.setattr(paths, "install_root", lambda: machine)
    monkeypatch.setattr(paths, "is_installed", lambda: True)
    monkeypatch.setattr(paths, "_user_data", None)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    paths.data_dir.cache_clear()
    paths.core_dir.cache_clear()
    try:
        assert paths.uses_protected_core()
        paths.use_user_data()
        paths.ensure_dirs()
        assert paths.config_file().read_text(encoding="utf-8") == '{"saved": true}'
        paths.config_file().write_text("new settings", encoding="utf-8")
        paths.use_user_data()
        assert paths.config_file().read_text(encoding="utf-8") == "new settings"
        assert (old_data / "config.json").read_text(encoding="utf-8") == '{"saved": true}'
        assert paths.core_dir() == machine / "core"
        assert paths.core_downloads_dir() == old_data / "downloads"
        assert not (old_data / "backups").exists()
    finally:
        paths.data_dir.cache_clear()
        paths.core_dir.cache_clear()
        paths.assets_dir.cache_clear()


def test_user_data_migration_keeps_new_data_and_does_not_restore_deleted_profiles(tmp_path):
    paths = status_client.paths
    legacy, local = tmp_path / "legacy", tmp_path / "local"
    profile = local / "profiles" / "Game.json"
    files = (
        "profiles/Game.json", "profiles/Other.json", "history/autopick-old.json",
        "autopick-progress-winws2.json", "stability-winws2.json", "strategy-check.json",
        "ai-history.json", "secrets.json", "logs/app.log.1", "bundles/report.zip",
        "downloads/kernel.zip", "backups/kernel.zip", "updates/Setup.exe",
    )
    for name in files:
        entry = legacy / name
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(name, encoding="utf-8")
    profile.parent.mkdir(parents=True)
    profile.write_text("updated profile", encoding="utf-8")

    paths._migrate_user_data(legacy, local)

    assert profile.read_text(encoding="utf-8") == "updated profile"
    for name in files[1:-3]:
        assert (local / name).read_text(encoding="utf-8") == name
    assert all(not (local / name).exists() for name in files[-3:])
    deleted = local / "profiles" / "Other.json"
    deleted.unlink()
    paths._migrate_user_data(legacy, local)
    assert not deleted.exists()
    assert (legacy / "profiles" / "Other.json").is_file()


def test_user_data_migration_retries_failed_copy_without_partial_file(monkeypatch, tmp_path):
    paths = status_client.paths
    legacy, local = tmp_path / "legacy", tmp_path / "local"
    legacy.mkdir()
    local.mkdir()
    history = legacy / "history"
    history.mkdir()
    (legacy / "config.json").write_text("settings", encoding="utf-8")
    (history / "autopick-old.json").write_text("history", encoding="utf-8")
    copyfile = paths.shutil.copyfile

    def fail_copy(source, target):
        if source.parent == history:
            target.write_bytes(b"partial")
            raise PermissionError("locked")
        return copyfile(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(paths.shutil, "copyfile", fail_copy)
        paths._migrate_user_data(legacy, local)
    assert (local / "config.json").read_text(encoding="utf-8") == "settings"
    assert not list((local / "history").iterdir())
    assert not (local / paths._USER_DATA_MIGRATED).exists()

    paths._migrate_user_data(legacy, local)
    assert (local / "history" / "autopick-old.json").read_text(encoding="utf-8") == "history"
    assert (local / paths._USER_DATA_MIGRATED).is_file()


def test_native_error_falls_back_to_sc(monkeypatch):
    monkeypatch.setattr(service, "_query_native", lambda name: None)
    monkeypatch.setattr(service, "_run", lambda args: service.CommandResult(0, "STOPPED"))
    assert service.query_state("sample") == "stopped"


def test_service_path_uses_registry_when_available(monkeypatch):
    monkeypatch.setattr(service.winreg, "OpenKey", lambda *args: nullcontext())
    value = r'"%SystemRoot%\System32\sample.exe" --argument'
    monkeypatch.setattr(
        service.winreg, "QueryValueEx", lambda *args: (value, service.winreg.REG_EXPAND_SZ),
    )
    monkeypatch.setattr(
        service.winreg, "ExpandEnvironmentStrings",
        lambda raw: raw.replace("%SystemRoot%", r"C:\Windows"),
    )
    assert service.installed_binpath() == r'"C:\Windows\System32\sample.exe" --argument'


def test_empty_snapshot_never_enumerates_processes_again(monkeypatch):
    def unexpected():
        raise AssertionError("snapshot was already taken")

    monkeypatch.setattr(processes, "all_names", unexpected)
    assert processes.pids_named("winws.exe", snapshot=[]) == []
    assert processes.pids_named("winws.exe", snapshot=[(7, "WINWS.EXE"), (9, "test.exe")]) == [7]

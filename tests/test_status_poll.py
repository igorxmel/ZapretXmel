"""Запрос состояния выполняется без запуска sc в обычном сценарии."""

from contextlib import nullcontext
from ctypes import POINTER, cast
from types import SimpleNamespace

from app.core import processes, service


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

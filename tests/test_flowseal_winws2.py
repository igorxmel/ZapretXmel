from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest

from app.core import batfile, coreinfo, paths, strategies
from app.core.updater import install


def _archive(directory: Path, version: str, *, missing_lua: bool = False) -> Path:
    archive = directory / f"{version}.zip"
    winws2 = version.startswith("2.")
    engine = "winws2.exe" if winws2 else "winws.exe"
    launch = (
        'set "BIN=%~dp0bin\\"\r\n'
        f'start "zapret" "%BIN%{engine}" --filter-tcp=443 ^\r\n'
    )
    if winws2:
        launch += (
            '\r\n'
            '%YoutubeWSOptions% ^\r\n'
            '--lua-init=@"..\\lua\\example.lua" ^\r\n'
            '%YoutubeWSProfile% ^\r\n'
            '--name="Profile Example" --lua-desync=example\r\n'
        )
    else:
        launch += '--dpi-desync=fake\r\n'

    with ZipFile(archive, "w") as bundle:
        bundle.writestr("version.txt", f"ver: {version}")
        bundle.writestr("general.bat", launch)
        bundle.writestr("lists/list-general.txt", "example.org\n")
        for filename in (engine, "WinDivert.dll", "WinDivert64.sys", "cygwin1.dll"):
            bundle.writestr(f"bin/{filename}", b"")
        if winws2:
            bundle.writestr(
                "service.bat",
                'if not exist "%YoutubeWSFile%" set "YoutubeWSRequestedMode=default"\r\n'
                'call :youtube_ws_mode disabled\r\n'
                'call :youtube_ws_mode default "--lua-desync=example"\r\n'
                'set "YoutubeWSOptions=--ipcache-hostname=1"\r\n'
                'set "YoutubeWSProfile=--name=GooglevideoWS %YoutubeWSActions% --new"\r\n',
            )
            if not missing_lua:
                bundle.writestr("lua/example.lua", "-- fixture\n")
    return archive


@pytest.fixture
def isolated_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    core = tmp_path / "core"
    monkeypatch.setattr(paths, "core_dir", lambda: core)
    monkeypatch.setattr(paths, "downloads_dir", lambda: tmp_path / "downloads")
    monkeypatch.setattr(paths, "backups_dir", lambda: tmp_path / "backups")
    return core


def test_v2_continuation_and_youtube_mode(tmp_path: Path) -> None:
    root = install.extract(_archive(tmp_path, "2.0.0"), tmp_path / "stage")
    path = root / "general.bat"
    spec = batfile.parse_bat(path)
    assert spec.engine == "winws2.exe"
    assert "--name=GooglevideoWS" in spec.argv
    assert "--ipcache-hostname=1" in spec.argv
    lua = next(arg for arg in spec.argv if arg.startswith("--lua-init=@"))
    assert Path(lua.removeprefix("--lua-init=@")).resolve() == root / "lua" / "example.lua"
    assert "--name=Profile Example" in spec.argv
    assert spec.sections[-1].methods == ["example"]

    assert batfile.youtube_ws_settings(path) == ("default", ("disabled", "default"))
    batfile.save_youtube_ws_mode(path, "disabled")
    settings = root / "utils" / "youtube_ws.enabled"
    assert settings.read_bytes() == b"mode=disabled\r\n"
    assert batfile.youtube_ws_settings(path)[0] == "disabled"
    with pytest.raises(ValueError, match="недоступен"):
        batfile.save_youtube_ws_mode(path, "unknown")
    assert settings.read_bytes() == b"mode=disabled\r\n"
    disabled = batfile.parse_bat(path)
    assert "--name=GooglevideoWS" not in disabled.argv
    assert "--ipcache-hostname=1" not in disabled.argv
    assert "--lua-desync=example" in disabled.argv


def test_youtube_ws_requires_a_compatible_launch_command(tmp_path: Path) -> None:
    path = tmp_path / "general.bat"
    path.write_text('rem %YoutubeWSProfile%\nstart "" "winws2.exe" --filter-tcp=443')
    assert batfile.youtube_ws_settings(path) == ("", ())
    path.write_text('start "" "winws.exe" %YoutubeWSProfile%')
    assert batfile.youtube_ws_settings(path) == ("", ())


def test_upgrade_and_rollback_preserve_lists_and_matching_strategies(
    tmp_path: Path, isolated_core: Path,
) -> None:
    core = isolated_core
    assert install.install_core(_archive(tmp_path, "1.10.4")) == "1.10.4"
    own = core / "general-own.bat"
    own.write_bytes((core / "general.bat").read_bytes())
    user_file = core / "lists" / "list-general-user.txt"
    user_file.write_text("custom.example\n", encoding="utf-8")

    assert install.install_core(_archive(tmp_path, "2.0.0")) == "2.0.0"
    assert coreinfo.is_present()
    assert paths.winws_exe(core).name == "winws2.exe"
    assert not own.exists()
    assert user_file.read_text(encoding="utf-8") == "custom.example\n"
    assert [spec.engine for spec in strategies.load_all(core)] == ["winws2.exe"]

    user_file.write_text("after-upgrade.example\n", encoding="utf-8")
    assert install.rollback() == "1.10.4"
    assert paths.winws_exe(core).name == "winws.exe"
    assert own.exists()
    assert user_file.read_text(encoding="utf-8") == "after-upgrade.example\n"


def test_rejected_archive_leaves_current_core_in_place(tmp_path: Path, isolated_core: Path) -> None:
    install.install_core(_archive(tmp_path, "1.10.4"))
    invalid = _archive(tmp_path, "2.0.0", missing_lua=True)
    with pytest.raises(install.InstallError, match="Lua"):
        install.install_core(invalid)
    assert coreinfo.read_version(isolated_core) == "1.10.4"
    assert install.list_backups() == []


def test_failed_swap_restores_previous_core(
    tmp_path: Path, isolated_core: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    install.install_core(_archive(tmp_path, "1.10.4"))
    staged = install.prepare_core(_archive(tmp_path, "2.0.0"))
    rename = Path.rename

    def fail_swap(path: Path, target: Path) -> Path:
        if path == staged:
            raise OSError("file locked")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_swap)
    with pytest.raises(OSError, match="file locked"):
        install.install_prepared_core(staged)
    assert coreinfo.read_version(isolated_core) == "1.10.4"
    assert paths.winws_exe(isolated_core).is_file()



@pytest.mark.parametrize("invalid", [False, True])
def test_updater_stops_only_after_archive_validation(
    tmp_path: Path, isolated_core: Path, monkeypatch: pytest.MonkeyPatch, invalid: bool,
) -> None:
    import shutil
    from types import SimpleNamespace

    from PyQt6.QtCore import QEventLoop, QObject, QThread, QTimer
    from PyQt6.QtWidgets import QApplication

    from app.core import updates
    from app.core.updater import github
    from app.ui import update_service

    app = QApplication.instance() or QApplication([])
    assert app is not None
    install.install_core(_archive(tmp_path, "1.10.4"))
    archive = _archive(tmp_path, "2.0.0", missing_lua=invalid)
    events = []
    prepare = install.prepare_core

    def prepare_and_record(path, progress):
        result = prepare(path, progress)
        events.append("validated")
        return result

    class Controller(QObject):
        def stop(self):
            events.append("stopped")

    controller = Controller()
    updater = update_service.UpdateService(controller)
    release = SimpleNamespace(zip_asset=lambda: SimpleNamespace(name=archive.name))
    monkeypatch.setattr(paths, "ensure_dirs", lambda: None)
    def download(_asset, destination, **_kwargs):
        shutil.copyfile(archive, destination)

    monkeypatch.setattr(github, "download", download)
    monkeypatch.setattr(install, "prepare_core", prepare_and_record)
    monkeypatch.setattr(update_service.foreign, "detect", lambda: None)
    outcome = []
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def complete(state):
        if state.phase in ("done", "failed"):
            outcome.append(state.phase)
            loop.quit()

    updater.changed.connect(complete)
    assert updater.start(updates.SOURCE_CORE, release)
    timeout.start(5000)
    loop.exec()
    timeout.stop()
    for worker in updater.findChildren(QThread):
        assert worker.wait(5000)

    assert events == ([] if invalid else ["validated", "stopped"])
    assert outcome == (["failed"] if invalid else ["done"])
    assert coreinfo.read_version(isolated_core) == ("1.10.4" if invalid else "2.0.0")



def _winws2_spec(name: str, *argv: str) -> batfile.StrategySpec:
    return batfile.StrategySpec(name, Path(f"{name}.bat"), list(argv),
                               batfile.split_sections(list(argv)), engine="winws2.exe")


def test_winws2_app_profile_keeps_distinct_tcp_and_udp_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import appprofile

    addresses = tmp_path / "ipset-app.txt"
    monkeypatch.setattr(appprofile, "ipset_file", lambda _profile: addresses)
    profile = appprofile.Profile("Game", tcp_ports=[32000], udp_ports=[32001],
                                 addresses=["192.0.2.254"])
    spec = _winws2_spec(
        "general", "--lua-init=@example.lua", "--wf-tcp-out=443", "--wf-udp-out=443",
        "--template=i", "--ipset-exclude=excluded.txt", "--new",
        "--import=i", "--name=GameFilter TCP", "--filter-tcp=12",
        "--payload=tls_client_hello", "--lua-desync=tcp_action", "--new",
        "--import=i", "--name=GameFilter UDP", "--filter-udp=12",
        "--payload=all", "--lua-desync=udp_action",
    )
    built = appprofile.as_spec(profile, spec)
    assert built.engine == "winws2.exe"
    assert built.argv[:3] == ["--lua-init=@example.lua", "--wf-tcp-out=32000", "--wf-udp-out=32001"]
    tcp, udp = built.sections
    assert "--filter-tcp=32000" in tcp.args and tcp.methods == ["tcp_action"]
    assert "--filter-udp=32001" in udp.args and udp.methods == ["udp_action"]
    assert all(f"--ipset={addresses}" in section.args for section in built.sections)
    assert addresses.read_text(encoding="utf-8") == "192.0.2.254\n"


def _winws2_merge_spec(
    name: str, second_action: str, lua: str = "example.lua",
) -> batfile.StrategySpec:
    return _winws2_spec(
        name, "--wf-tcp-out=443", f"--lua-init=@{lua}", "--template=h",
        "--hostlist-exclude-domains=excluded.example", "--new",
        "--name=A", "--filter-tcp=443", "--hostlist-domains=a.example",
        "--import=h", f"--lua-desync=a_action_{name}", "--new",
        "--name=B", "--filter-tcp=443", "--hostlist-domains=b.example",
        "--import=h", "--out-range=<n8", f"--lua-desync={second_action}",
    )


def test_winws2_merge_keeps_templates_and_replaces_the_target_rule(tmp_path: Path) -> None:
    from app.core import merge

    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "winws2.exe").touch()
    specs = [_winws2_merge_spec("A", "first"), _winws2_merge_spec("B", "second")]
    plan = merge.plan_from_winners({"A": "A", "B": "B"})
    result = merge.compose(plan, specs, {"A": ["a.example"], "B": ["b.example"]})
    assert result.swapped
    assert result.argv.count("--lua-init=@example.lua") == 1
    assert "--template=h" in result.argv and "--lua-desync=second" in result.argv
    assert "--lua-desync=first" not in result.argv
    generated = merge.save(result.argv, plan, tmp_path)
    spec = batfile.parse_bat(generated)
    assert spec.engine == "winws2.exe"
    assert spec.argv == result.argv
    assert '--out-range="<n8"' in generated.read_text(encoding="utf-8")


def test_winws2_merge_rejects_different_lua_initialization() -> None:
    from app.core import merge

    plan = merge.plan_from_winners({"A": "A", "B": "B"})
    specs = [_winws2_merge_spec("A", "first"), _winws2_merge_spec("B", "second", "other.lua")]
    result = merge.compose(plan, specs, {"A": ["a.example"], "B": ["b.example"]})
    assert not result.argv and result.issue


def test_stability_history_and_resume_stay_with_their_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import stability
    from app.core.probe import autopick

    active = tmp_path / "bin" / "winws.exe"
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(paths, "history_dir", lambda: tmp_path / "history")
    monkeypatch.setattr(paths, "core_dir", lambda: tmp_path / "core")
    monkeypatch.setattr(paths, "winws_exe", lambda: active)

    stability.record("general", True)
    first = autopick.Report("services", "", "", [])
    autopick.save_report(first)
    old_progress = autopick.progress_file()
    autopick.save_progress(first, ["general", "general (ALT)"])
    assert old_progress.exists()

    active = active.with_name("winws2.exe")
    assert stability.load() == {} and autopick.load_history() == []
    assert not autopick.progress_file().exists()
    stability.record("general", False)
    second = autopick.Report("services", "", "", [], engine="winws2.exe")
    autopick.save_report(second)
    assert autopick.load_history()[0]["engine"] == "winws2.exe"

    active = active.with_name("winws.exe")
    assert stability.load()["general"].history[-1][1] is True
    assert autopick.load_history()[0]["engine"] == "winws.exe"
    assert autopick.progress_file() == old_progress

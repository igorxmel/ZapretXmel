"""Запуск отдельного процесса оболочки с обычными правами Windows."""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

from app.core import elevation, paths, process

# ShellExecute вызывается через объект рабочего стола Explorer, чтобы дочерний
# процесс получил токен пользователя Explorer, а не повышенный токен ZapretXmel.
HOST_FILENAME = "ZapretXmel-WebView.exe"

EXPLORER_LAUNCH = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject Shell.Application
$desktop = $shell.Windows().FindWindowSW([ref]0, [ref]0, 8, [ref]0, 1)
if ($null -eq $desktop) { throw 'Рабочий стол Explorer недоступен' }
$desktop.Document.Application.ShellExecute(
    $env:ZX_WEBVIEW_EXE, $env:ZX_WEBVIEW_ARGS, $env:ZX_WEBVIEW_CWD, 'open', 1
)
"""


def launch(port: int, ticket: str) -> bool:
    """Просит открыть WebView2. Готовность подтверждает сам сеанс по HTTP."""
    if sys.platform != "win32":
        return False
    root = paths.app_root()
    arguments = ["--session", str(port), ticket]
    if paths.is_frozen():
        executable = paths.assets_dir() / HOST_FILENAME
    else:
        if find_spec("webview") is None:
            return False
        executable = Path(sys.executable).with_name("pythonw.exe")
        arguments.insert(0, str(root / "tools" / "webview_demo.py"))
    if not executable.is_file():
        return False
    try:
        if elevation.is_admin():
            directory = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0"
            powershell = directory / "powershell.exe"
            environment = process.child_environment()
            environment.update(
                ZX_WEBVIEW_EXE=str(executable),
                ZX_WEBVIEW_ARGS=subprocess.list2cmdline(arguments),
                ZX_WEBVIEW_CWD=str(root),
            )
            subprocess.Popen(  # noqa: S603 — штатный PowerShell, фиксированный сценарий
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command", EXPLORER_LAUNCH],
                env=environment,
                creationflags=process.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(  # noqa: S603 — собственный запускатель WebView2
                [str(executable), *arguments],
                cwd=root,
                env=process.child_environment(),
            )
    except (OSError, KeyError):
        return False
    return True


def smoke_embedded_host() -> int:
    """Проверяет ровно тот exe, который оказался в дистрибутиве."""
    bundle = getattr(sys, "_MEIPASS", "")
    if not bundle:
        return 1
    host = Path(bundle) / "assets" / HOST_FILENAME
    try:
        result = subprocess.run(  # noqa: S603 — бинарник из распакованной сборки
            [str(host), "--smoke-webview"],
            env=process.child_environment(),
            check=False,
            timeout=50,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1
    return result.returncode

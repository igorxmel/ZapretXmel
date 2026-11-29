"""Открывает демонстрационную оболочку в отдельном окне WebView2."""

from __future__ import annotations

import ctypes
import json
import re
import sys
from getpass import getpass
from http.client import HTTPConnection, HTTPException
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

_SESSION_KEY = re.compile(r"[A-Za-z0-9_-]{43}")


def valid_session_url(value: str) -> bool:
    """Допускает только точный адрес сеанса, который выдаёт ZapretXmel."""
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    return (
        url.scheme == "http"
        and port is not None
        and port > 0
        and url.netloc == f"127.0.0.1:{port}"
        and url.path == "/"
        and not url.query
        and bool(_SESSION_KEY.fullmatch(url.fragment))
    )


def claim(port: str, ticket: str) -> str:
    if not port.isascii() or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError
    if not _SESSION_KEY.fullmatch(ticket):
        raise ValueError
    origin = f"http://127.0.0.1:{int(port)}"
    connection = HTTPConnection("127.0.0.1", int(port), timeout=4)
    try:
        connection.request(
            "POST", "/api/v1/claim-session",
            headers={"Authorization": f"Bearer {ticket}", "Origin": origin},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError
        value = json.loads(response.read(512))
    finally:
        connection.close()
    url = value["url"]
    if not isinstance(url, str) or not valid_session_url(url):
        raise ValueError
    if urlsplit(url).netloc != f"127.0.0.1:{int(port)}":
        raise ValueError
    return url


def smoke() -> int:
    """Без сети и UI API: проверяем движок на статической странице."""
    import webview

    preview = webview.create_window(
        "Проверка WebView2", html='<p id="test">ZapretXmel</p>', hidden=True
    )
    passed = []

    def check():
        try:
            if preview.events.loaded.wait(15) and webview.renderer == "edgechromium":
                passed.append(
                    preview.evaluate_js("document.getElementById('test')?.textContent")
                    == "ZapretXmel"
                )
        finally:
            preview.destroy()

    webview.start(check, gui="edgechromium", private_mode=True)
    return 0 if passed == [True] else 1


def host_status(port: int, ticket: str, event: str) -> bool:
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request(
            "POST", f"/api/v1/host-{event}",
            headers={"Authorization": f"Bearer {ticket}", "Origin": f"http://127.0.0.1:{port}"},
        )
        response = connection.getresponse()
        response.read(512)
        return response.status == 200
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def install_return_bar(form, surface, on_return) -> None:
    """Нативная панель остаётся вне области, которую рисует оболочка."""
    import System.Windows.Forms as forms
    from System.Drawing import Color, Size, SystemColors

    if forms.SystemInformation.HighContrast:
        background, foreground = SystemColors.Window, SystemColors.WindowText
        button_color, border = SystemColors.ButtonFace, SystemColors.WindowText
        button_text = SystemColors.ButtonText
    elif form.is_dark_theme():
        background, foreground = Color.FromArgb(23, 28, 36), Color.FromArgb(235, 240, 245)
        button_color, border = Color.FromArgb(35, 43, 54), Color.FromArgb(83, 100, 119)
        button_text = foreground
    else:
        background, foreground = Color.FromArgb(245, 247, 250), Color.FromArgb(27, 37, 50)
        button_color, border = Color.White, Color.FromArgb(138, 153, 171)
        button_text = foreground

    scale = form.DeviceDpi / 96

    def pixels(value):
        return round(value * scale)

    panel = forms.FlowLayoutPanel()
    panel.Name = "shell-return-bar"
    panel.Dock = forms.DockStyle.Top
    panel.WrapContents = False
    panel.BackColor = background
    panel.ForeColor = foreground

    action = forms.Button()
    action.Name = "shell-return"
    action.AccessibleName = "Вернуться к стандартному интерфейсу"
    toggle = forms.Button()
    toggle.Name = "shell-return-toggle"
    for button in (action, toggle):
        button.UseVisualStyleBackColor = False
        button.FlatStyle = forms.FlatStyle.Flat
        button.FlatAppearance.BorderColor = border
        button.BackColor = button_color
        button.ForeColor = button_text
        button.Margin = forms.Padding(0, 0, pixels(4), 0)
        panel.Controls.Add(button)

    tips = forms.ToolTip()
    tips.SetToolTip(action, action.AccessibleName)
    panel.Disposed += lambda *_: tips.Dispose()
    compact = False

    def update():
        panel.SuspendLayout()
        try:
            button_height = pixels(24 if compact else 28)
            top = pixels(2 if compact else 4)
            panel.Padding = forms.Padding(pixels(6), top, 0, 0)
            panel.Height = button_height + 2 * top
            action.Text = "↩" if compact else "↩  Стандартный вид"
            action_width = pixels(30) if compact else action.GetPreferredSize(Size.Empty).Width
            action.Size = Size(action_width, button_height)
            toggle.Text = "›" if compact else "‹"
            toggle.Size = Size(pixels(30), button_height)
            toggle.AccessibleName = "Раскрыть панель" if compact else "Свернуть панель"
            tips.SetToolTip(toggle, toggle.AccessibleName)
        finally:
            panel.ResumeLayout()

    def flip(*_):
        nonlocal compact
        compact = not compact
        update()

    return_lock = Lock()

    def perform_return():
        try:
            on_return()
        finally:
            return_lock.release()

    def request_return(*_):
        if return_lock.acquire(blocking=False):
            Thread(target=perform_return, daemon=True).start()

    toggle.Click += flip
    action.Click += request_return
    update()
    form.Controls.Add(panel)
    surface.BringToFront()


def isolate_webview(url: str, ready: Event, failed: Event, on_return) -> None:
    """Устанавливает ограничения до первой навигации, даже при ошибке хоста."""
    from webview.guilib import initialize

    if initialize("edgechromium").renderer != "edgechromium":
        raise RuntimeError("Нужен WebView2 Runtime.")
    from Microsoft.Web.WebView2.Core import (
        CoreWebView2PermissionState,
        CoreWebView2WebErrorStatus,
        CoreWebView2WebResourceContext,
    )
    from webview.platforms.edgechromium import EdgeChrome

    origin = urlsplit(url)._replace(path="", fragment="").geturl()

    def allowed(target: str) -> bool:
        try:
            parts = urlsplit(target)
        except ValueError:
            return False
        return f"{parts.scheme}://{parts.netloc}" == origin

    def restrict(_backend, sender, args):
        if not args.IsSuccess:
            failed.set()
            return
        core = sender.CoreWebView2

        def navigation(_, event):
            event.Cancel = not allowed(str(event.Uri))

        def resource(_, event):
            if not allowed(str(event.Request.Uri)):
                event.Response = core.Environment.CreateWebResourceResponse(
                    None, 403, "Forbidden", "Content-Type: text/plain"
                )

        def completed(_, event):
            if event.IsSuccess:
                ready.set()
            elif event.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled:
                failed.set()

        try:
            settings = core.Settings
            settings.AreHostObjectsAllowed = False
            settings.IsWebMessageEnabled = False
            settings.AreDevToolsEnabled = False
            settings.AreDefaultContextMenusEnabled = False
            settings.AreBrowserAcceleratorKeysEnabled = False
            settings.AreDefaultScriptDialogsEnabled = False
            settings.IsBuiltInErrorPageEnabled = False
            sender.AllowExternalDrop = False
            core.NavigationStarting += navigation
            core.FrameNavigationStarting += navigation
            core.NewWindowRequested += lambda _, event: setattr(event, "Handled", True)
            core.DownloadStarting += lambda _, event: setattr(event, "Cancel", True)
            core.LaunchingExternalUriScheme += lambda _, event: setattr(event, "Cancel", True)
            core.PermissionRequested += lambda _, event: setattr(
                event, "State", CoreWebView2PermissionState.Deny
            )
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
            core.WebResourceRequested += resource
            core.NavigationCompleted += completed
            core.ProcessFailed += lambda *_: failed.set()
            install_return_bar(_backend.form, sender, on_return)
            core.Navigate(url)
        except Exception:  # noqa: BLE001 — при неполной изоляции страница не запускается
            failed.set()

    # Backend pywebview по умолчанию устанавливает свой JS-мост и открывает
    # внешние ссылки. Заменяем обработчик инициализации до создания окна.
    EdgeChrome.on_webview_ready = restrict


def monitor_window(window, port: int, ticket: str, ready: Event, failed: Event) -> None:
    started = monotonic()
    while not ready.wait(0.2):
        if failed.is_set() or monotonic() - started > 15:
            window.destroy()
            return

    if window.events.closed.is_set():
        return
    window.show()
    last_seen = monotonic()
    while not window.events.closed.is_set():
        if failed.is_set() or monotonic() - last_seen > 6:
            window.destroy()
            return
        if host_status(port, ticket, "ping"):
            last_seen = monotonic()
        window.events.closed.wait(1)


def main() -> int:
    if sys.argv[1:] == ["--smoke-webview"]:
        return smoke()
    if sys.platform != "win32" or ctypes.windll.shell32.IsUserAnAdmin():
        print("Откройте запускатель в обычном PowerShell на Windows.", file=sys.stderr)
        return 1
    try:
        import webview
    except ImportError:
        print('Установите зависимость: python -m pip install "pywebview==6.2.1"', file=sys.stderr)
        return 1

    ticket = ""
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--session":
            ticket = sys.argv[3]
            url = claim(sys.argv[2], sys.argv[3])
        elif len(sys.argv) == 1:
            url = getpass("Вставьте адрес из окна ZapretXmel и нажмите Enter: ").strip()
        else:
            return 1
    except (EOFError, KeyboardInterrupt, OSError, ValueError, KeyError, TypeError):
        return 1
    if not valid_session_url(url):
        print("Нужен полный адрес сеанса из окна ZapretXmel.", file=sys.stderr)
        return 1

    port = urlsplit(url).port
    assert port is not None
    ready, failed = Event(), Event()
    try:
        def return_to_standard():
            if not ticket or host_status(port, ticket, "return"):
                window.destroy()

        isolate_webview(url, ready, failed, return_to_standard)
        window = webview.create_window(
            "ZapretXmel · Пульт", width=760, height=660, min_size=(340, 460), hidden=bool(ticket)
        )
        if ticket:
            webview.start(
                monitor_window, (window, port, ticket, ready, failed),
                gui="edgechromium", private_mode=True,
            )
        else:
            webview.start(gui="edgechromium", private_mode=True)
    except Exception:  # noqa: BLE001 — сообщение без адреса сеанса и ключа
        print("Не удалось открыть изолированное окно WebView2.", file=sys.stderr)
        return 1
    finally:
        if ticket:
            host_status(port, ticket, "closed")
    return int(failed.is_set())


if __name__ == "__main__":
    sys.exit(main())

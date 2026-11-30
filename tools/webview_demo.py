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
    from System.Drawing import Color, Pen, Point, Region, Size, SystemColors
    from System.Drawing.Drawing2D import GraphicsPath, LineCap, LineJoin, SmoothingMode

    high_contrast = forms.SystemInformation.HighContrast
    if high_contrast:
        background, foreground = SystemColors.Window, SystemColors.ButtonText
        fill = SystemColors.ButtonFace
    elif form.is_dark_theme():
        background, foreground = Color.FromArgb(20, 27, 36), Color.FromArgb(235, 240, 245)
        fill, hover, pressed = (Color.FromArgb(*rgb) for rgb in (
            (42, 53, 66), (55, 69, 85), (66, 82, 99),
        ))
    else:
        background, foreground = Color.FromArgb(247, 249, 252), Color.FromArgb(31, 42, 56)
        fill, hover, pressed = (Color.FromArgb(*rgb) for rgb in (
            (229, 235, 242), (216, 225, 235), (204, 216, 229),
        ))

    accent = Color.FromArgb(245, 160, 0)  # Фирменный оранжевый из темы ZapretXmel.
    scale = form.DeviceDpi / 96

    def pixels(value):
        return round(value * scale)

    panel = forms.FlowLayoutPanel()
    panel.Name = "shell-return-bar"
    panel.Dock = forms.DockStyle.Top
    panel.WrapContents = False
    panel.BackColor = background

    action = forms.Button()
    action.Name = "shell-return"
    action.AccessibleName = "Вернуться к стандартному интерфейсу"
    toggle = forms.Button()
    toggle.Name = "shell-return-toggle"
    options = forms.Button()
    options.Name = "shell-return-options"
    options.AccessibleName = "Настройки панели возврата"
    options.Text = "⋯"

    for button in (action, toggle, options):
        button.UseVisualStyleBackColor = False
        button.FlatStyle = forms.FlatStyle.Flat
        button.FlatAppearance.BorderSize = int(high_contrast)
        button.FlatAppearance.BorderColor = SystemColors.WindowText
        if not high_contrast:
            button.FlatAppearance.MouseOverBackColor = hover
            button.FlatAppearance.MouseDownBackColor = pressed
        button.BackColor = fill
        button.ForeColor = foreground
        button.Margin = forms.Padding(0, 0, pixels(5), 0)
        panel.Controls.Add(button)

    tips = forms.ToolTip()
    tips.SetToolTip(action, action.AccessibleName)
    tips.SetToolTip(options, options.AccessibleName)
    menu = forms.ContextMenuStrip()
    hide_action = forms.ToolStripMenuItem("Скрыть до закрытия окна…")
    menu.Items.Add(hide_action)
    for control in (action, toggle, options, panel):
        control.ContextMenuStrip = menu
    panel.Disposed += lambda *_: tips.Dispose()
    panel.Disposed += lambda *_: menu.Dispose()
    compact = False

    def pill_shape(shape, width, height, inset=0):
        diameter = height - 1 - 2 * inset
        shape.AddArc(inset, inset, diameter, diameter, 90, 180)
        shape.AddArc(width - height + inset, inset, diameter, diameter, 270, 180)
        shape.CloseFigure()

    def set_button_size(button, width, height):
        button.Size = Size(width, height)
        if high_contrast:
            return
        with GraphicsPath() as shape:
            pill_shape(shape, width, height)
            previous = button.Region
            button.Region = Region(shape)
            if previous is not None:
                previous.Dispose()

    def paint_icon(button, event):
        graphics = event.Graphics
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        is_return = button.Name == "shell-return"
        if is_return and not high_contrast:
            with GraphicsPath() as outline, Pen(accent, max(1, scale)) as border:
                pill_shape(outline, button.Width, button.Height, max(1, pixels(1)))
                graphics.DrawPath(border, outline)
        x = button.Width // 2 if compact or not is_return else pixels(16)
        y = button.Height // 2

        def line(x1, y1, x2, y2):
            graphics.DrawLine(pen, x + pixels(x1), y + pixels(y1), x + pixels(x2), y + pixels(y2))

        with Pen(button.ForeColor, 1.5 * scale) as pen:
            pen.StartCap = pen.EndCap = LineCap.Round
            pen.LineJoin = LineJoin.Round
            if is_return:
                line(-5, -1, -1, -5)
                line(-5, -1, -1, 3)
                line(-5, -1, 3, -1)
                line(3, -1, 5, 1)
                line(5, 1, 5, 5)
            else:
                direction = 1 if compact else -1
                line(-2 * direction, -4, 2 * direction, 0)
                line(2 * direction, 0, -2 * direction, 4)

    action.Paint += paint_icon
    toggle.Paint += paint_icon

    def update():
        panel.SuspendLayout()
        try:
            button_height = pixels(26 if compact else 30)
            top = pixels(3 if compact else 4)
            panel.Padding = forms.Padding(pixels(8), top, 0, 0)
            panel.Height = button_height + 2 * top
            action.Text = "" if compact else "Стандартный вид"
            action_width = button_height
            action.Padding = forms.Padding(0)
            if not compact:
                action.Padding = forms.Padding(pixels(23), 0, pixels(5), 0)
                action_width = action.GetPreferredSize(Size.Empty).Width + pixels(8)
            set_button_size(action, action_width, button_height)
            set_button_size(toggle, button_height, button_height)
            set_button_size(options, button_height, button_height)
            options.Visible = not compact
            toggle.AccessibleName = "Раскрыть панель" if compact else "Свернуть панель"
            tips.SetToolTip(toggle, toggle.AccessibleName)
            action.Invalidate()
            toggle.Invalidate()
        finally:
            panel.ResumeLayout()

    def flip(*_):
        nonlocal compact
        compact = not compact
        update()

    def confirm_hide(*_):
        answer = forms.MessageBox.Show(
            form,
            "Панель скроется до закрытия этого окна.\n\n"
            "Чтобы вернуться к стандартному виду, нажмите правой кнопкой на значок "
            "ZapretXmel в трее рядом с часами и выберите "
            "«Вернуться к стандартному интерфейсу».",
            "Скрыть панель возврата?",
            forms.MessageBoxButtons.YesNo,
            forms.MessageBoxIcon.Information,
            forms.MessageBoxDefaultButton.Button2,
        )
        if answer == forms.DialogResult.Yes:
            panel.Hide()
            surface.Focus()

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
    options.Click += lambda *_: menu.Show(options, Point(0, options.Height))
    hide_action.Click += confirm_hide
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

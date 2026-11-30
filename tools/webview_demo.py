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
    from System.Drawing import (
        Color,
        ColorTranslator,
        Font,
        FontStyle,
        GraphicsUnit,
        Pen,
        Point,
        PointF,
        Region,
        Size,
        SystemColors,
    )
    from System.Drawing.Drawing2D import GraphicsPath, LineCap, LineJoin, SmoothingMode

    high_contrast = forms.SystemInformation.HighContrast
    dark = form.is_dark_theme()
    # Хост работает без Qt. Цвета из палитры основного окна задаём в терминах WinForms.
    dark_colors = (
        "#0b0b0c", "#141416", "#1b1b1e", "#202024", "#282830",
        "#3a3a44", "#f2f2f3", "#9f9fa6", "#0e0e10",
    )
    light_colors = (
        "#e8eaee", "#ffffff", "#f0f1f5", "#ffffff", "#d2d6de",
        "#a8adb8", "#16161a", "#55555f", "#dfe2e8",
    )
    background, fill, hover, raised, edge, frame, foreground, detail, header = map(
        ColorTranslator.FromHtml, dark_colors if dark else light_colors,
    )
    if high_contrast:
        background, fill = SystemColors.Window, SystemColors.ButtonFace
        edge = SystemColors.WindowText
        foreground = SystemColors.ButtonText

    accent = Color.FromArgb(245, 160, 0)  # Фирменный оранжевый ZapretXmel.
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
    hide = forms.Button()
    hide.Name = "shell-return-hide"
    hide.AccessibleName = "Скрыть панель возврата…"

    def style_button(button):
        button.UseVisualStyleBackColor = False
        button.FlatStyle = forms.FlatStyle.Flat
        button.FlatAppearance.BorderSize = int(high_contrast)
        button.FlatAppearance.BorderColor = edge
        if not high_contrast:
            button.FlatAppearance.MouseOverBackColor = hover
            button.FlatAppearance.MouseDownBackColor = fill
        button.BackColor = raised if not high_contrast else fill
        button.ForeColor = foreground

    for button in (action, toggle, hide):
        style_button(button)
        button.Margin = forms.Padding(0, 0, pixels(5), 0)
        panel.Controls.Add(button)

    tips = forms.ToolTip()
    tips.SetToolTip(action, action.AccessibleName)
    tips.SetToolTip(hide, hide.AccessibleName)
    panel.Disposed += lambda *_: tips.Dispose()
    compact = False

    def rounded_shape(shape, width, height, radius, inset=0):
        diameter = 2 * pixels(radius)
        right, bottom = width - 1 - inset - diameter, height - 1 - inset - diameter
        shape.AddArc(inset, inset, diameter, diameter, 180, 90)
        shape.AddArc(right, inset, diameter, diameter, 270, 90)
        shape.AddArc(right, bottom, diameter, diameter, 0, 90)
        shape.AddArc(inset, bottom, diameter, diameter, 90, 90)
        shape.CloseFigure()

    def set_button_size(button, width, height):
        button.Size = Size(width, height)
        if high_contrast:
            return
        with GraphicsPath() as shape:
            rounded_shape(shape, width, height, 6)
            previous = button.Region
            button.Region = Region(shape)
            if previous is not None:
                previous.Dispose()

    def draw_outline(control, graphics, color):
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        with GraphicsPath() as outline, Pen(color, max(1, scale)) as border:
            rounded_shape(outline, control.Width, control.Height, 6, max(1, pixels(1)))
            graphics.DrawPath(border, outline)

    def paint_icon(button, event):
        graphics = event.Graphics
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        is_return = button.Name == "shell-return"
        if not high_contrast:
            draw_outline(button, graphics, accent if is_return else edge)
        x = button.Width // 2 if compact or not is_return else pixels(17)
        y = button.Height // 2

        icon_scale = 0.82 * scale

        def point(dx, dy):
            return PointF(x + dx * icon_scale, y + dy * icon_scale)

        with GraphicsPath() as icon, Pen(button.ForeColor, 1.5 * scale) as pen:
            pen.StartCap = pen.EndCap = LineCap.Round
            pen.LineJoin = LineJoin.Round
            if is_return:
                # Chevron and curved shaft use the same rounded strokes as the window icons.
                icon.AddLine(point(-1.5, -6), point(-6.5, -1))
                icon.AddLine(point(-6.5, -1), point(-1.5, 4))
                icon.StartFigure()
                icon.AddLine(point(-6, -1), point(2.5, -1))
                icon.AddBezier(point(2.5, -1), point(5.5, -1), point(6.5, 0.5), point(6.5, 4))
            elif button.Name == "shell-return-toggle":
                direction = 1 if compact else -1
                side = -3 * direction
                tip = 3 * direction
                icon.AddLine(point(side, -5.5), point(tip, 0))
                icon.AddLine(point(tip, 0), point(side, 5.5))
            else:
                icon.AddLine(point(-5, 0), point(5, 0))
            graphics.DrawPath(pen, icon)

    for button in (action, toggle, hide):
        button.Paint += paint_icon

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
                action.Padding = forms.Padding(pixels(28), 0, pixels(5), 0)
                action_width = action.GetPreferredSize(Size.Empty).Width + pixels(8)
            set_button_size(action, action_width, button_height)
            set_button_size(toggle, button_height, button_height)
            set_button_size(hide, button_height, button_height)
            hide.Visible = not compact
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
        title = "Скрыть панель возврата?"
        instructions = (
            "Панель появится снова при следующем открытии оболочки.\n\n"
            "Нажмите правой кнопкой по значку ZapretXmel в трее и выберите "
            "«Вернуться к стандартному интерфейсу»."
        )
        if high_contrast:
            answer = forms.MessageBox.Show(
                form, instructions, title, forms.MessageBoxButtons.YesNo,
                forms.MessageBoxIcon.Information, forms.MessageBoxDefaultButton.Button2,
            )
            if answer != forms.DialogResult.Yes:
                return
        else:
            with forms.Form() as dialog:
                dialog.Text = title
                dialog.AccessibleName = title
                dialog.AutoScaleMode = getattr(forms.AutoScaleMode, "None")
                dialog.ClientSize = Size(pixels(460), pixels(216))
                dialog.FormBorderStyle = getattr(forms.FormBorderStyle, "None")
                dialog.StartPosition = forms.FormStartPosition.CenterParent
                dialog.ShowInTaskbar = False
                dialog.BackColor = background
                dialog.ForeColor = foreground

                bar = forms.Panel()
                bar.BackColor = header
                bar.Location = Point(1, 1)
                bar.Size = Size(dialog.ClientSize.Width - 2, pixels(40) - 1)
                dialog.Controls.Add(bar)

                def paint_frame(_, event):
                    with Pen(frame) as border:
                        event.Graphics.DrawRectangle(
                            border, 0, 0, dialog.Width - 1, dialog.Height - 1,
                        )
                        event.Graphics.DrawLine(
                            border, 1, pixels(40), dialog.Width - 2, pixels(40),
                        )

                dialog.Paint += paint_frame
                close = forms.Button()
                close.AccessibleName = "Закрыть"
                close.DialogResult = forms.DialogResult.Cancel
                style_button(close)
                close.BackColor = header
                close.Location = Point(bar.Width - pixels(45), 0)
                close.Size = Size(pixels(45), bar.Height)

                def paint_close(_, event):
                    graphics = event.Graphics
                    graphics.SmoothingMode = SmoothingMode.AntiAlias
                    x, y = close.Width // 2, close.Height // 2
                    half = pixels(4)
                    with Pen(detail, max(1, scale)) as stroke:
                        graphics.DrawLine(stroke, x - half, y - half, x + half, y + half)
                        graphics.DrawLine(stroke, x - half, y + half, x + half, y - half)

                close.Paint += paint_close
                bar.Controls.Add(close)

                with (
                    Font("Segoe UI", pixels(14), FontStyle.Bold, GraphicsUnit.Pixel) as heading,
                    Font("Segoe UI", pixels(12), FontStyle.Regular, GraphicsUnit.Pixel) as body,
                ):
                    title_label = forms.Label()
                    title_label.Text, title_label.Font = title, heading
                    title_label.AutoSize = True
                    title_label.Location = Point(pixels(15), pixels(56))
                    description = forms.Label()
                    description.Text, description.Font = instructions, body
                    description.ForeColor = detail
                    description.Location = Point(pixels(15), pixels(84))
                    description.Size = Size(pixels(430), pixels(70))
                    dialog.Controls.Add(title_label)
                    dialog.Controls.Add(description)

                    cancel = forms.Button()
                    cancel.Text = "Отмена"
                    cancel.DialogResult = forms.DialogResult.Cancel
                    accept = forms.Button()
                    accept.Text = "Скрыть"
                    accept.DialogResult = forms.DialogResult.Yes
                    for button, x in ((cancel, 282), (accept, 365)):
                        style_button(button)
                        button.Font = body
                        button.Location = Point(pixels(x), pixels(160))
                        set_button_size(button, pixels(78), pixels(42))
                        dialog.Controls.Add(button)
                    cancel.Paint += lambda sender, event: draw_outline(sender, event.Graphics, edge)
                    accept.Paint += lambda sender, event: draw_outline(
                        sender, event.Graphics, accent,
                    )
                    dialog.AcceptButton = cancel
                    dialog.CancelButton = cancel
                    dialog.ActiveControl = cancel
                    if dialog.ShowDialog(form) != forms.DialogResult.Yes:
                        return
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
    hide.Click += confirm_hide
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

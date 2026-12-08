"""Открывает демонстрационную оболочку в отдельном окне WebView2."""

from __future__ import annotations

import ctypes
import json
import os
import re
import struct
import sys
from collections.abc import Callable
from contextlib import suppress
from getpass import getpass
from http.client import HTTPConnection, HTTPException
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

import psutil

_SESSION_KEY = re.compile(r"[A-Za-z0-9_-]{43}")
_CLAIM_BYTES = 2048
_ICON_BYTES = 32 * 1024
_ICON_SIDE = 96
_ICON_KEYS = ("minimize", "maximize", "restore", "close")
_ICON_FILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.png")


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


def claim(port: str, ticket: str) -> tuple[str, dict]:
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
        body = response.read(_CLAIM_BYTES + 1)
        if len(body) > _CLAIM_BYTES:
            raise ValueError
        value = json.loads(body)
    finally:
        connection.close()
    url = value["url"]
    if not isinstance(url, str) or not valid_session_url(url):
        raise ValueError
    if urlsplit(url).netloc != f"127.0.0.1:{int(port)}":
        raise ValueError
    style = value.get("titlebar", {})
    if not isinstance(style, dict):
        raise ValueError
    return url, style


def load_caption_icons(url: str, style: dict) -> dict[str, bytes]:
    if not valid_session_url(url):
        return {}
    declared = style.get("icons")
    if not isinstance(declared, dict):
        return {}
    result = {}
    for key in _ICON_KEYS:
        file = declared.get(key)
        if not isinstance(file, str) or not _ICON_FILE.fullmatch(file):
            continue
        connection = HTTPConnection("127.0.0.1", urlsplit(url).port, timeout=1)
        try:
            connection.request("GET", f"/{file}")
            response = connection.getresponse()
            if response.status != 200 or response.headers.get_content_type() != "image/png":
                continue
            data = response.read(_ICON_BYTES + 1)
        except (OSError, HTTPException):
            continue
        finally:
            connection.close()
        if 33 <= len(data) <= _ICON_BYTES and data.startswith(
            bytes.fromhex("89504e470d0a1a0a0000000d49484452")
        ) and all(1 <= side <= _ICON_SIDE for side in struct.unpack_from(">II", data, 16)):
            result[key] = data
    return result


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


def install_return_bar(
    form, surface, on_return, style: dict | None = None,
    icons: dict[str, bytes] | None = None,
) -> Callable[[], None]:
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
        Rectangle,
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

    style = style or {}
    chrome_bg = SystemColors.Window if high_contrast else header
    chrome_fg = foreground
    chrome_button = raised
    radius = 8
    if not high_contrast:
        if "background" in style:
            chrome_bg = ColorTranslator.FromHtml(style["background"])
        if "foreground" in style:
            chrome_fg = ColorTranslator.FromHtml(style["foreground"])
        if "button" in style:
            chrome_button = ColorTranslator.FromHtml(style["button"])
        if "accent" in style:
            accent = ColorTranslator.FromHtml(style["accent"])
        radius = style.get("radius", 8)

    def luminance(color):
        channels = (color.R / 255, color.G / 255, color.B / 255)
        return sum(
            weight * (channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4)
            for weight, channel in zip((0.2126, 0.7152, 0.0722), channels, strict=True)
        )

    def legible(preferred, base):
        darker, lighter = sorted((luminance(preferred), luminance(base)))
        if high_contrast or (lighter + 0.05) / (darker + 0.05) >= 4.5:
            return preferred
        return Color.Black if luminance(base) >= 0.18 else Color.White

    chrome = forms.Panel()
    chrome.Name = "shell-titlebar"
    chrome.Dock = forms.DockStyle.Top
    chrome.Height = pixels(38)
    chrome.BackColor = chrome_bg
    # WinForms и WebView2 могут перерисовываться отдельно при восстановлении окна.
    form.BackColor = chrome_bg
    surface.DefaultBackgroundColor = chrome_bg

    action = forms.Button()
    action.Name = "shell-return"
    action.AccessibleName = "Вернуться к стандартному интерфейсу"
    action.AccessibleDescription = (
        "Щёлкните правой кнопкой, чтобы скрыть значок до следующего открытия."
    )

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

    def rounded_shape(shape, width, height, radius, inset=0):
        diameter = 2 * pixels(radius)
        right, bottom = width - 1 - inset - diameter, height - 1 - inset - diameter
        shape.AddArc(inset, inset, diameter, diameter, 180, 90)
        shape.AddArc(right, inset, diameter, diameter, 270, 90)
        shape.AddArc(right, bottom, diameter, diameter, 0, 90)
        shape.AddArc(inset, bottom, diameter, diameter, 90, 90)
        shape.CloseFigure()

    def set_button_size(button, width, height, border_radius=6):
        button.Size = Size(width, height)
        if high_contrast or not border_radius:
            return
        with GraphicsPath() as shape:
            rounded_shape(shape, width, height, border_radius)
            previous = button.Region
            button.Region = Region(shape)
            if previous is not None:
                previous.Dispose()

    def draw_outline(control, graphics, color, border_radius=6):
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        with GraphicsPath() as outline, Pen(color, max(1, scale)) as border:
            inset = max(1, pixels(1))
            if border_radius:
                rounded_shape(outline, control.Width, control.Height, border_radius, inset)
            else:
                outline.AddRectangle(Rectangle(
                    inset, inset, control.Width - 2 * inset - 1, control.Height - 2 * inset - 1,
                ))
            graphics.DrawPath(border, outline)

    def paint_icon(button, event):
        graphics = event.Graphics
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        icon_scale = 0.9 * scale

        def point(dx, dy):
            return PointF(button.Width / 2 + dx * icon_scale, button.Height / 2 + dy * icon_scale)

        colour = foreground if high_contrast else legible(accent, button.BackColor)
        with GraphicsPath() as icon, Pen(colour, 1.4 * scale) as pen:
            pen.StartCap = pen.EndCap = LineCap.Round
            pen.LineJoin = LineJoin.Round
            icon.AddLine(point(-1.5, -6), point(-6.5, -1))
            icon.AddLine(point(-6.5, -1), point(-1.5, 4))
            icon.StartFigure()
            icon.AddLine(point(-6, -1), point(2.5, -1))
            icon.AddBezier(point(2.5, -1), point(5.5, -1), point(6.5, 0.5), point(6.5, 4))
            graphics.DrawPath(pen, icon)

    style_button(action)
    if not high_contrast:
        action.BackColor = chrome_bg
        action.FlatAppearance.MouseOverBackColor = chrome_button
        action.FlatAppearance.MouseDownBackColor = chrome_button
    button_height = pixels(30)
    action.Margin = forms.Padding(pixels(4), (chrome.Height - button_height) // 2, pixels(4), 0)
    set_button_size(action, pixels(32), button_height, radius)
    action.Paint += paint_icon
    tips = forms.ToolTip()
    tips.SetToolTip(action, action.AccessibleName)
    action.Disposed += lambda *_: tips.Dispose()

    def confirm_action(title, instructions, accept_text, cancel_text):
        if high_contrast:
            answer = forms.MessageBox.Show(
                form, instructions, title, forms.MessageBoxButtons.YesNo,
                forms.MessageBoxIcon.Information, forms.MessageBoxDefaultButton.Button2,
            )
            return answer == forms.DialogResult.Yes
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
                    cancel.Text = cancel_text
                    cancel.DialogResult = forms.DialogResult.Cancel
                    accept = forms.Button()
                    accept.Text = accept_text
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
                    return dialog.ShowDialog(form) == forms.DialogResult.Yes

    def confirm_hide():
        title = "Скрыть значок возврата?"
        instructions = (
            "Значок появится снова при следующем открытии оболочки.\n\n"
            "Нажмите правой кнопкой по значку ZapretXmel в трее и выберите "
            "«Вернуться к стандартному интерфейсу»."
        )
        if not confirm_action(title, instructions, "Скрыть", "Отмена"):
            return
        controls = action.Parent
        action.Hide()
        controls.Width -= action.Width + action.Margin.Horizontal
        surface.Focus()

    def hide_on_right_click(_, event):
        if event.Button == forms.MouseButtons.Right:
            confirm_hide()

    def hide_on_menu_key(_, event):
        if event.KeyCode == forms.Keys.Apps or (event.Shift and event.KeyCode == forms.Keys.F10):
            event.SuppressKeyPress = True
            confirm_hide()

    return_lock = Lock()

    def perform_return():
        try:
            on_return()
        finally:
            return_lock.release()

    def request_return(*_):
        if return_lock.acquire(blocking=False):
            Thread(target=perform_return, daemon=True).start()

    action.Click += request_return
    action.MouseUp += hide_on_right_click
    action.KeyDown += hide_on_menu_key
    install_caption_controls(
        form, chrome, surface, pixels, legible(chrome_fg, chrome_bg), action,
        {} if high_contrast else icons or {}, high_contrast,
    )
    form.Controls.Add(chrome)
    surface.BringToFront()

    def warn_load():
        if confirm_action(
            "Нагрузка оболочки",
            "Оболочка долго нагружает процессор. Можно вернуться к стандартному интерфейсу.",
            "Вернуться", "Остаться",
        ):
            request_return()

    return warn_load


def _caption_bitmaps(form, data: dict[str, bytes]) -> dict:
    from System import Array, Byte
    from System.Drawing import Bitmap, Image
    from System.IO import MemoryStream

    bitmaps = {}
    for key, content in data.items():
        try:
            with (
                MemoryStream(Array[Byte](content), False) as stream,
                Image.FromStream(stream, False, True) as image,
            ):
                bitmaps[key] = Bitmap(image)
        except Exception:  # noqa: BLE001 — повреждённый PNG оставляет штатный значок
            continue
    def dispose(*_):
        for bitmap in bitmaps.values():
            bitmap.Dispose()

    form.Disposed += dispose
    return bitmaps


def _tint_native_frame(hwnd: int, color) -> None:
    # Цвет не-клиентской зоны при переходе между обычным и развёрнутым окном.
    try:
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        apply = dwm.DwmSetWindowAttribute
        apply.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        apply.restype = ctypes.c_long
        colour = ctypes.c_uint32(color.R | color.G << 8 | color.B << 16)
        for attribute in (34, 35):  # DWMWA_BORDER_COLOR, DWMWA_CAPTION_COLOR
            apply(hwnd, attribute, ctypes.byref(colour), ctypes.sizeof(colour))
    except OSError:
        pass


def install_caption_controls(
    form, chrome, surface, pixels, foreground, return_button,
    icons: dict[str, bytes], high_contrast: bool,
) -> None:
    """Создаёт оконные кнопки, сохраняя системную рамку для изменения размера."""
    import System.Windows.Forms as forms
    from System.Drawing import Color, Pen, Rectangle, Size
    from System.Drawing.Drawing2D import InterpolationMode, SmoothingMode

    bitmaps = _caption_bitmaps(form, icons) if icons else {}

    controls = forms.FlowLayoutPanel()
    controls.Name = "shell-window-controls"
    controls.Dock = forms.DockStyle.Right
    controls.Width = pixels(42) * 3 + return_button.Width + return_button.Margin.Horizontal
    controls.WrapContents = False
    controls.BackColor = chrome.BackColor
    controls.Controls.Add(return_button)

    def toggle_maximize(*_):
        if form.WindowState == forms.FormWindowState.Maximized:
            form.WindowState = forms.FormWindowState.Normal
        else:
            form.WindowState = forms.FormWindowState.Maximized

    def restore_content_focus(_, event):
        if event.Button == forms.MouseButtons.Left:
            surface.Focus()

    def paint_caption(button, event):
        graphics = event.Graphics
        graphics.SmoothingMode = SmoothingMode.AntiAlias
        x, y = button.Width // 2, button.Height // 2
        role = str(button.Name).removeprefix("shell-")
        if role == "maximize" and form.WindowState == forms.FormWindowState.Maximized:
            role = "restore"
        if bitmap := bitmaps.get(role):
            scale = pixels(18) / max(bitmap.Width, bitmap.Height)
            width = max(1, round(bitmap.Width * scale))
            height = max(1, round(bitmap.Height * scale))
            graphics.InterpolationMode = InterpolationMode.HighQualityBicubic
            graphics.DrawImage(bitmap, Rectangle(x - width // 2, y - height // 2, width, height))
            return
        half = pixels(5)
        with Pen(foreground, max(1, form.DeviceDpi / 96)) as stroke:
            if button.Name == "shell-minimize":
                graphics.DrawLine(stroke, x - half, y, x + half, y)
            elif button.Name == "shell-close":
                graphics.DrawLine(stroke, x - half, y - half, x + half, y + half)
                graphics.DrawLine(stroke, x - half, y + half, x + half, y - half)
            elif form.WindowState == forms.FormWindowState.Maximized:
                offset = pixels(2)
                graphics.DrawRectangle(stroke, x - half, y - half + offset, 2 * half - offset,
                                       2 * half - offset)
                graphics.DrawLine(stroke, x - half + offset, y - half, x + half, y - half)
                graphics.DrawLine(stroke, x + half, y - half, x + half, y + half - offset)
            else:
                graphics.DrawRectangle(stroke, x - half, y - half, 2 * half, 2 * half)

    def minimize(*_):
        form.WindowState = forms.FormWindowState.Minimized

    for name, label, clicked in (
        ("minimize", "Свернуть окно", minimize),
        ("maximize", "Развернуть или восстановить окно", toggle_maximize),
        ("close", "Закрыть окно", lambda *_: form.Close()),
    ):
        button = forms.Button()
        button.Name = "shell-" + name
        button.AccessibleName = label
        button.FlatStyle = forms.FlatStyle.Flat
        button.FlatAppearance.BorderSize = 0
        button.FlatAppearance.MouseOverBackColor = Color.FromArgb(38, foreground)
        button.FlatAppearance.MouseDownBackColor = Color.FromArgb(65, foreground)
        button.UseVisualStyleBackColor = False
        button.BackColor = chrome.BackColor
        button.Margin = forms.Padding(0)
        button.Size = Size(pixels(42), chrome.Height)
        button.Paint += paint_caption
        button.Click += clicked
        if name == "maximize":
            # После мыши убираем рамку фокуса WinForms, для клавиатуры оставляем.
            button.MouseClick += restore_content_focus
        controls.Controls.Add(button)
    form.Resize += lambda *_: controls.Invalidate(True)
    chrome.Controls.Add(controls)

    user = ctypes.WinDLL("user32", use_last_error=True)
    pointer = ctypes.c_void_p
    user.GetWindowLongW.argtypes = [pointer, ctypes.c_int]
    user.SetWindowLongW.argtypes = [pointer, ctypes.c_int, ctypes.c_long]
    user.SetWindowPos.argtypes = [pointer, pointer, *([ctypes.c_int] * 4), ctypes.c_uint]
    user.SendMessageW.argtypes = [pointer, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user.SendMessageW.restype = ctypes.c_ssize_t
    hwnd = int(form.Handle.ToInt64())
    index, caption = -16, 0x00C00000  # GWL_STYLE, WS_CAPTION
    current = user.GetWindowLongW(hwnd, index)
    extend_titlebar_to_top(form, user, hwnd)
    user.SetWindowLongW(hwnd, index, current & ~caption)
    if not high_contrast:
        _tint_native_frame(hwnd, chrome.BackColor)
    user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)  # SWP_FRAMECHANGED и без перемещения

    def drag(_, event):
        if event.Button == forms.MouseButtons.Left:
            user.ReleaseCapture()
            user.SendMessageW(hwnd, 0x00A1, 2, 0)  # WM_NCLBUTTONDOWN, HTCAPTION

    chrome.MouseDown += drag
    chrome.DoubleClick += toggle_maximize


def extend_titlebar_to_top(form, user, hwnd: int) -> None:
    """Отрисовывает верхнюю панель до верхней границы системной рамки."""
    from ctypes.wintypes import RECT

    controls = ctypes.WinDLL("comctl32", use_last_error=True)
    pointer, word, long = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ssize_t
    callback_type = ctypes.WINFUNCTYPE(long, pointer, ctypes.c_uint, word, long, word, word)
    controls.SetWindowSubclass.argtypes = [pointer, callback_type, word, word]
    controls.RemoveWindowSubclass.argtypes = [pointer, callback_type, word]
    controls.DefSubclassProc.argtypes = [pointer, ctypes.c_uint, word, long]
    controls.DefSubclassProc.restype = long
    user.IsZoomed.argtypes = [pointer]
    user.GetWindowRect.argtypes = [pointer, ctypes.POINTER(RECT)]
    resize_height = 0

    @callback_type
    def adjust_top(handle, message, wparam, lparam, subclass_id, _data):
        nonlocal resize_height
        if message == 0x0082:  # WM_NCDESTROY
            controls.RemoveWindowSubclass(handle, adjust_top, subclass_id)
        if message == 0x0083 and lparam and not user.IsZoomed(handle):  # WM_NCCALCSIZE
            # RECT — начало NCCALCSIZE_PARAMS при wParam=TRUE и весь lParam иначе.
            rect = RECT.from_address(lparam)
            top = rect.top
            controls.DefSubclassProc(handle, message, wparam, lparam)
            resize_height = max(0, rect.top - top)
            rect.top = top
            return 0
        result = controls.DefSubclassProc(handle, message, wparam, lparam)
        if message == 0x0084 and resize_height and not user.IsZoomed(handle):  # WM_NCHITTEST
            bounds = RECT()
            y = ctypes.c_short(lparam >> 16).value
            if user.GetWindowRect(handle, ctypes.byref(bounds)) and (
                bounds.top <= y < bounds.top + resize_height
            ):
                x = ctypes.c_short(lparam & 0xFFFF).value
                if bounds.left <= x < bounds.left + resize_height:
                    return 13  # HTTOPLEFT
                if bounds.right - resize_height <= x < bounds.right:
                    return 14  # HTTOPRIGHT
                if bounds.left <= x < bounds.right:
                    return 12  # HTTOP
        return result

    if controls.SetWindowSubclass(hwnd, adjust_top, 1, 0):
        # Делегат удерживает ctypes callback до освобождения WinForms-окна.
        form.Disposed += lambda *_: adjust_top


def isolate_webview(
    url: str, ready: Event, failed: Event, on_return, style: dict | None = None,
    icons: dict[str, bytes] | None = None,
    browser_ids: list[int] | None = None, load: LoadGuard | None = None,
) -> None:
    """Устанавливает ограничения до первой навигации, даже при ошибке хоста."""
    from webview.guilib import initialize

    if initialize("edgechromium").renderer != "edgechromium":
        raise RuntimeError("Нужен WebView2 Runtime.")
    from Microsoft.Web.WebView2.Core import (
        CoreWebView2PermissionState,
        CoreWebView2ProcessFailedKind,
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
        if browser_ids is not None:
            browser_ids.append(int(core.BrowserProcessId))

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
            def process_failed(_, event):
                if event.ProcessFailedKind in (
                    CoreWebView2ProcessFailedKind.BrowserProcessExited,
                    CoreWebView2ProcessFailedKind.RenderProcessExited,
                    CoreWebView2ProcessFailedKind.RenderProcessUnresponsive,
                ):
                    failed.set()

            core.ProcessFailed += process_failed
            warn_load = install_return_bar(_backend.form, sender, on_return, style, icons)
            if load is not None:
                install_load_guard(_backend.form, core, load, warn_load)
            core.Navigate(url)
        except Exception:  # noqa: BLE001 — при неполной изоляции страница не запускается
            failed.set()

    # Backend pywebview по умолчанию устанавливает свой JS-мост и открывает
    # внешние ссылки. Заменяем обработчик инициализации до создания окна.
    EdgeChrome.on_webview_ready = restrict


class CpuWatch:
    """Считает CPU дерева только выделенного WebView2, в долях одного ядра."""

    def __init__(self, browser_pid: int):
        self._browser = psutil.Process(browser_pid)
        self._sampled_at = monotonic()
        self._samples: dict[tuple[int, float], float] = {}
        self._hot = 0.0

    def overloaded(self) -> bool:
        now = monotonic()
        elapsed = now - self._sampled_at
        self._sampled_at = now
        current = {}
        with_parent = [self._browser, *self._browser.children(recursive=True)]
        for process in with_parent:
            try:
                cpu = process.cpu_times()
                current[(process.pid, process.create_time())] = cpu.user + cpu.system
            except psutil.Error:
                continue
        spent = sum(max(0.0, used - self._samples.get(key, used))
                    for key, used in current.items())
        self._samples = current
        # Короткую нагрузку при запуске и смене экрана пропускаем.
        self._hot = self._hot + elapsed if spent >= 0.9 * elapsed > 0 else 0.0
        return self._hot >= 25


class LoadGuard:
    """Решение о возврате принимает нативное окно по свежим замерам."""

    def __init__(self):
        self.hot = Event()
        self.close = Event()
        self.background_since: float | None = None
        self.warned = False

    def observe(self, *, minimized: bool, media_idle: bool, now: float) -> bool:
        if not self.hot.is_set() or not minimized or not media_idle:
            self.background_since = None
            return False
        if self.background_since is None:
            self.background_since = now
        return now - self.background_since >= 15


_MEDIA_IDLE_SCRIPT = """!Array.from(document.querySelectorAll('audio, video, iframe'))
    .some(element => element.tagName === 'IFRAME' || (!element.paused && !element.ended))"""


def install_load_guard(form, core, load: LoadGuard, warn_load) -> None:
    import System.Windows.Forms as forms

    timer = forms.Timer()
    timer.Interval = 1500
    media_task = None

    def reset_background(*_):
        load.background_since = None
        load.close.clear()

    def tick(*_):
        nonlocal media_task
        minimized = form.WindowState == forms.FormWindowState.Minimized
        if not load.hot.is_set() or not minimized:
            reset_background()
            media_task = None
            if (load.hot.is_set() and form.ContainsFocus and not minimized
                    and not load.warned):
                load.warned = True
                warn_load()
            return

        try:
            if core.IsDocumentPlayingAudio:
                reset_background()
                media_task = None
                return
            if media_task is None:
                media_task = core.ExecuteScriptAsync(_MEDIA_IDLE_SCRIPT)
                return
            if not media_task.IsCompleted:
                reset_background()
                return
            idle = media_task.Status.ToString() == "RanToCompletion" and media_task.Result == "true"
            media_task = core.ExecuteScriptAsync(_MEDIA_IDLE_SCRIPT)
        except Exception:  # noqa: BLE001 — неизвестное состояние медиа допускает работу оболочки
            reset_background()
            media_task = None
            return
        if load.observe(minimized=minimized, media_idle=idle, now=monotonic()):
            load.close.set()

    def dispose(*_):
        timer.Stop()
        timer.Dispose()

    timer.Tick += tick
    form.Resize += reset_background
    form.FormClosed += dispose
    timer.Start()


def _close_faulted_window(window, port: int, ticket: str, reason: str) -> None:
    host_status(port, ticket, reason)
    Thread(target=window.destroy, daemon=True).start()
    # Нативное окно тоже может перестать принимать сообщения.
    if not window.events.closed.wait(4):
        os._exit(1)


def monitor_window(
    window, port: int, ticket: str, ready: Event, failed: Event, browser_ids: list[int],
    load: LoadGuard,
) -> None:
    started = monotonic()
    while not ready.wait(0.2):
        if failed.is_set():
            _close_faulted_window(window, port, ticket, "renderer-fault")
            return
        if monotonic() - started > 15:
            _close_faulted_window(window, port, ticket, "renderer-fault")
            return

    if window.events.closed.is_set():
        return
    window.show()
    last_seen = monotonic()
    watch = None
    if browser_ids:
        with suppress(psutil.Error):
            watch = CpuWatch(browser_ids[0])
    while not window.events.closed.is_set():
        if failed.is_set():
            _close_faulted_window(window, port, ticket, "renderer-fault")
            return
        if monotonic() - last_seen > 6:
            window.destroy()
            return
        if watch is not None:
            try:
                hot = watch.overloaded()
            except psutil.Error:
                watch = None
                load.hot.clear()
            else:
                if hot:
                    load.hot.set()
                else:
                    load.hot.clear()
        if load.hot.is_set() and load.close.is_set():
            _close_faulted_window(window, port, ticket, "high-load")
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
    style = {}
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--session":
            ticket = sys.argv[3]
            url, style = claim(sys.argv[2], sys.argv[3])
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

        icons = load_caption_icons(url, style)
        browser_ids: list[int] = []
        load = LoadGuard()
        isolate_webview(
            url, ready, failed, return_to_standard, style, icons, browser_ids,
            load if ticket else None,
        )
        window = webview.create_window(
            "ZapretXmel · Пульт", width=760, height=660, min_size=(340, 460), hidden=bool(ticket)
        )
        if ticket:
            with TemporaryDirectory(prefix="zapret-shell-", ignore_cleanup_errors=True) as storage:
                webview.start(
                    monitor_window, (window, port, ticket, ready, failed, browser_ids, load),
                    gui="edgechromium", private_mode=True, storage_path=storage,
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

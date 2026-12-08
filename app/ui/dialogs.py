"""Вопросы и предупреждения в оформлении программы.

`QMessageBox` рисует сама Windows: таблица стилей до него не доходит, и
посреди тёмного окна открывается светлый системный прямоугольник с чужими
шрифтами и кнопками «ОК». Особенно заметно это на удалении — там вопрос
серьёзный, а выглядит он так, будто его задаёт другая программа.

Поэтому окно своё: та же рамка и тот же заголовок, что у окна знакомства,
и те же кнопки, что по всей программе. Растягивать его нечего, так что
заголовок берётся в компактном виде — только закрытие.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.frameless import TitleBar
from app.ui.theme.tokens import COLORS, SPACE

DIALOG_WIDTH = 460


def _luminance(color: str) -> float:
    channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
              for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _readable(background: str, preferred: str) -> str:
    light = _luminance(background)

    def contrast(text: str) -> float:
        other = _luminance(text)
        return (max(light, other) + 0.05) / (min(light, other) + 0.05)

    return preferred if contrast(preferred) >= 4.5 else max(
        ("#000000", "#ffffff"), key=contrast,
    )


def _dialog_stylesheet(appearance: dict[str, str | int]) -> str:
    bg = str(appearance.get("background", COLORS["bg"]))
    default_header = bg if "background" in appearance else COLORS["sidebar"]
    default_surface = bg if "background" in appearance else COLORS["elevated"]
    header = str(appearance.get("header", default_header))
    surface = str(appearance.get("surface", default_surface))
    border = str(appearance.get("border", COLORS["border_strong"]))
    accent = str(appearance.get("accent", COLORS["accent"]))
    text = str(appearance.get("foreground", COLORS["text"]))
    muted = str(appearance.get("muted", COLORS["text_muted"]))
    radius = int(appearance.get("buttonRadius", SPACE["sm"]))
    danger = COLORS["danger"]
    return f"""
        QDialog#ShellDialog {{ background: {bg}; }}
        QFrame#WindowFrame {{ background: {bg}; border-color: {border}; }}
        QWidget#TitleBar {{ background: {header}; border-color: {border}; }}
        QLabel#TitleCaption, QPushButton#CaptionButton {{ color: {_readable(header, text)}; }}
        QPushButton#CaptionButton:hover {{
            background: {surface}; color: {_readable(surface, text)};
        }}
        QLabel#DialogText {{ color: {_readable(bg, text)}; }}
        QLabel#Muted {{ color: {_readable(bg, muted)}; }}
        QPushButton, QLineEdit {{
            background: {surface}; color: {_readable(surface, text)};
            border: 1px solid {border}; border-radius: {radius}px;
        }}
        QPushButton:hover, QPushButton:focus, QLineEdit:focus {{ border-color: {accent}; }}
        QPushButton#CaptionButton {{ border: none; border-radius: 0; background: transparent; }}
        QPushButton#Primary, QPushButton#Primary:hover {{
            background: {accent}; color: {_readable(accent, text)}; border-color: {accent};
        }}
        QPushButton#Primary:focus {{ border-color: {_readable(accent, text)}; }}
        QPushButton#Danger {{
            color: {_readable(surface, danger)}; border-color: {danger};
        }}
        QPushButton#Danger:hover {{
            background: {danger}; color: {_readable(danger, text)}; border-color: {danger};
        }}
    """


class Dialog(QDialog):
    """Модальное окно с вопросом и своими кнопками.

    Кнопки добавляются по одной: подписи у них должны называть действие
    («Удалить», «Перенести»), а не отвечать «да» и «нет» — из «да» не
    видно, на что соглашаешься.
    """

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        text: str,
        details: str = "",
        tone: str = "",
        *,
        appearance: dict[str, str | int] | None = None,
        caption: str = "",
    ):
        super().__init__(parent)
        appearance = appearance or {}
        self._action_alignment = appearance.get("actionAlignment", "right")
        if appearance:
            self.setObjectName("ShellDialog")
            self.setStyleSheet(_dialog_stylesheet(appearance))
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(int(appearance.get("width", DIALOG_WIDTH)))

        self._answer: str = ""

        shell = QVBoxLayout(self)
        shell.setContentsMargins(1, 1, 1, 1)
        shell.setSpacing(0)

        frame = QFrame()
        frame.setObjectName("WindowFrame")
        shell.addWidget(frame)

        inner = QVBoxLayout(frame)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        caption = caption or ("ZapretXmel" if appearance else "")
        inner.addWidget(TitleBar(self, title, compact=True, caption=caption))

        body = QVBoxLayout()
        padding = int(appearance.get("padding", SPACE["lg"]))
        body.setContentsMargins(padding, padding, padding, padding)
        body.setSpacing(SPACE["md"])
        inner.addLayout(body)

        headline = QLabel(text)
        headline.setObjectName("DialogText")
        headline.setWordWrap(True)
        if tone:
            color = COLORS[tone]
            if appearance:
                color = _readable(str(appearance.get("background", COLORS["bg"])), color)
            headline.setStyleSheet(f"color: {color};")
        body.addWidget(headline)

        if details:
            explanation = QLabel(details)
            explanation.setObjectName("Muted")
            explanation.setWordWrap(True)
            body.addWidget(explanation)

        # Место для содержимого между объяснением и кнопками: поле ввода,
        # список, что угодно.
        self._extra = QVBoxLayout()
        self._extra.setSpacing(SPACE["sm"])
        body.addLayout(self._extra)

        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(SPACE["sm"])
        if self._action_alignment != "stretch":
            self._buttons.addStretch(1)
        body.addLayout(self._buttons)

    def insert_widget(self, widget: QWidget) -> None:
        """Добавляет виджет между объяснением и кнопками."""
        self._extra.addWidget(widget)

    def insert_layout(self, layout) -> None:
        self._extra.addLayout(layout)

    def add_action(self, label: str, *, danger: bool = False, primary: bool = False) -> None:
        """Добавляет кнопку, закрывающую окно с ответом в виде её подписи."""
        button = QPushButton(label)
        if danger:
            button.setObjectName("Danger")
        elif primary:
            button.setObjectName("Primary")
        button.clicked.connect(lambda: self._answer_with(label))
        if self._action_alignment == "left":
            self._buttons.insertWidget(self._buttons.count() - 1, button)
        else:
            self._buttons.addWidget(button, int(self._action_alignment == "stretch"))

    def _answer_with(self, label: str) -> None:
        self._answer = label
        self.accept()

    def showEvent(self, event) -> None:  # noqa: N802 — имя задано Qt
        super().showEvent(event)
        if not event.spontaneous():
            from app.ui import polish

            polish.fade_window(self)

    def ask(self) -> str:
        """Показывает окно и возвращает подпись нажатой кнопки.

        Закрыли крестиком — пустая строка: это отказ, и обрабатывать его
        надо так же, как «Отмена».
        """
        self.exec()
        return self._answer


def confirm_ai_dns(parent, *, on_top: bool = False, appearance: dict | None = None) -> bool:
    return confirm(
        parent, "Включить AI DNS?",
        "Добавить в системный hosts проверенные адреса для сервисов ИИ.",
        "Для этих доменов программа использует адреса из нескольких источников. "
        "Настройку можно отключить в том же разделе.",
        action="Проверить и включить", on_top=on_top, appearance=appearance,
    )


def confirm(
    parent: QWidget | None,
    title: str,
    text: str,
    details: str = "",
    *,
    action: str = "Продолжить",
    danger: bool = False,
    on_top: bool = False,
    appearance: dict[str, str | int] | None = None,
) -> bool:
    """Спрашивает подтверждение. Кнопка согласия названа своим действием."""
    dialog = Dialog(
        parent, title, text, details, tone="danger" if danger else "", appearance=appearance,
    )
    if on_top:
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    dialog.add_action("Отмена")
    dialog.add_action(action, danger=danger, primary=not danger)
    return dialog.ask() == action


def ask_text(
    parent: QWidget | None,
    title: str,
    text: str,
    details: str = "",
    *,
    value: str = "",
    placeholder: str = "",
    action: str = "Сохранить",
) -> str:
    """Спрашивает строку. Пустая строка — отказались.

    Вместо `QInputDialog`: тот рисуется системой, выходит крошечным светлым
    окошком посреди тёмного и не даёт ни объяснить, зачем спрашиваем, ни
    назвать кнопку делом.
    """
    dialog = Dialog(parent, title, text, details)

    field = QLineEdit(value)
    field.setPlaceholderText(placeholder)
    field.selectAll()
    dialog.insert_widget(field)

    dialog.add_action("Отмена")
    dialog.add_action(action, primary=True)

    # Enter в поле — то же, что нажать кнопку: иначе приходится тянуться мышью
    # после того, как имя уже набрано.
    field.returnPressed.connect(lambda: dialog._answer_with(action))
    field.setFocus()

    return field.text().strip() if dialog.ask() == action else ""


def tell(
    parent: QWidget | None,
    title: str,
    text: str,
    details: str = "",
    *,
    tone: str = "",
    button: str = "Понятно",
    on_top: bool = False,
) -> None:
    """Сообщает что-то, на что нужно просто ответить «ладно»."""
    dialog = Dialog(parent, title, text, details, tone=tone)
    if on_top:
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    dialog.add_action(button, primary=True)
    dialog.ask()

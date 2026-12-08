"""Точка входа.

Приложение целиком работает с правами администратора: они нужны и для
управления службой, и для драйвера WinDivert при запуске winws напрямую.
Поэтому при обычном запуске процесс сразу перезапускается через UAC.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import threading
import time

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from app import logging_setup, smoke
from app.core import autostart, elevation, location, paths, singleton, status_client, ui_packages
from app.core.config import Settings
from app.core.updater import selfupdate
from app.ui import dialogs, fonts, motion, polish, theme
from app.ui.theme import build_stylesheet
from app.ui.theme.live import apply_palette
from app.ui.widgets import WheelGuard

log = logging.getLogger(__name__)

# Он же подписывает уведомления Windows, если программа не
# зарегистрирована ярлыком: в шапке всплывающего окна человек видел
# «ZapretXmel.Bypass.GUI.1». Поэтому имя, а не путь из точек.
APP_ID = "ZapretXmel"


def ensure_admin(skip: bool = False) -> bool:
    """Возвращает True, если можно продолжать работу в текущем процессе."""
    if elevation.is_admin():
        return True

    if skip:
        log.info("Запуск без прав администратора: управление обходом будет недоступно")
        return True

    if elevation.relaunch_as_admin():
        log.info("Перезапуск с правами администратора")
        return False

    app = QApplication(sys.argv)
    dialogs.tell(
        None,
        "Нужны права администратора",
        "Без прав администратора обходом управлять нельзя.",
        "ZapretXmel создаёт службу Windows и загружает драйвер WinDivert — "
        "и то, и другое требует прав администратора.\n\n"
        "Запустите программу ещё раз и подтвердите запрос системы.",
        tone="warning",
    )
    app.quit()
    return False


def set_app_identity() -> None:
    """Объявляет Windows, что это отдельное приложение.

    Без собственного AppUserModelID система считает приложением сам
    `pythonw.exe` и склеивает нас с другими программами на нём: в трее и на
    панели задач показывается чужой значок, а окна группируются вместе.
    """
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        log.debug("Не удалось задать AppUserModelID")


def apply_chosen_theme() -> None:
    """Применяет выбранное оформление до того, как собрана таблица стилей."""
    try:
        loaded = Settings.load()
        wanted = loaded.theme
        # До таблицы стилей: вид карточек — её часть.
        polish.configure(loaded.card_style, loaded.smooth_pages, loaded.floating_toasts)
        # И шрифт: таблица стилей берёт его оттуда же.
        fonts.load_bundled()
        fonts.apply(loaded.ui_font)
    except Exception:  # noqa: BLE001 — настройки битые, значит тема обычная
        wanted = "dark"

    theme.apply_theme(theme.system_theme() if wanted == "system" else wanted)


def apply_ui_scale() -> None:
    """Применяет выбранный масштаб интерфейса.

    Только до создания QApplication: Qt читает `QT_SCALE_FACTOR` один раз
    при запуске, и поменять масштаб на ходу нельзя — поэтому настройка
    просит перезапуск.

    Значение множится на системное увеличение, а не заменяет его: 0.8 при
    системных 125% даёт обычный размер, и человеку не нужно знать, сколько
    стоит в Windows.
    """
    try:
        scale = Settings.load().ui_scale
    except Exception:  # noqa: BLE001 — настройки битые, значит масштаб обычный
        return

    if scale and scale > 0:
        os.environ["QT_SCALE_FACTOR"] = str(scale)
        log.info("Масштаб интерфейса: %s", scale)


def _versions() -> str:
    """Версии программы и всего, что она принесла с собой.

    Пишется при каждом запуске отдельной строкой: по логу иначе не понять,
    на какой сборке случилась поломка, — а журнал присылают именно тогда,
    когда что-то сломалось, и чаще всего после нескольких обновлений подряд.
    """
    from app import __version__
    from app.core import coreinfo, telegram

    parts = [f"программа {__version__}"]

    try:
        core = coreinfo.describe()
        if core.present:
            parts.append(f"ядро {core.version or 'неизвестно'}")
        else:
            parts.append("ядро не установлено")
    except Exception:  # noqa: BLE001 — строка в журнале не стоит падения
        parts.append("ядро: прочитать не удалось")

    try:
        if telegram.is_installed():
            parts.append(f"прокси {telegram.installed_version() or 'неизвестно'}")
        else:
            parts.append("прокси не установлен")
    except Exception:  # noqa: BLE001
        parts.append("прокси: прочитать не удалось")

    return ", ".join(parts)


def install_crash_handler() -> None:
    """Делает падения заметными.

    Под pythonw консоли нет, поэтому необработанное исключение иначе просто
    закрывает приложение без следа — именно так выглядит «ничего не произошло».
    """

    def handle(exc_type, exc_value, traceback) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, traceback)
            return

        log.critical("Необработанная ошибка", exc_info=(exc_type, exc_value, traceback))
        with contextlib.suppress(Exception):  # на этом этапе показать может быть уже нечем
            dialogs.tell(
                None,
                "ZapretXmel: сбой",
                "Что-то сломалось так, что продолжать программа не может.",
                f"{exc_type.__name__}: {exc_value}\n\n"
                f"Подробности — в журнале {paths.logs_dir() / 'app.log'}. "
                "Его стоит приложить к issue на GitHub: по нему видно, что "
                "именно случилось.",
                tone="danger",
            )

    sys.excepthook = handle


# Сколько ждать, пока завершится предыдущий экземпляр. Пять секунд с
# запасом покрывают выход старого процесса после самообновления и при этом
# не превращаются в заметную паузу: обычный повторный запуск сюда не
# доходит — там окно находится и поднимается сразу.
PREDECESSOR_WAIT = 5.0
PREDECESSOR_STEP = 0.25

# После обновления прежний экземпляр закрывается сам, но выход у него не
# мгновенный: гасит прокси, профили, опрос. Пяти секунд не хватило — и
# человек видел «прошлый запуск завис» сразу после «Обновить и перезапустить».
# Ждём дольше, а не дождавшись, снимаем его без вопроса: он сам попросил
# заменить себя, и спрашивать здесь не о чем.
RESTARTED_WAIT = 20.0


def _wait_for_predecessor(restarted: bool = False, wait: float = PREDECESSOR_WAIT) -> bool:
    """Ждёт, пока освободится мьютекс. True — дождались и заняли его."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(PREDECESSOR_STEP)
        if singleton.acquire():
            return True
        # Окно могло появиться, пока мы ждали: значит это не умирающий
        # предшественник, а живой экземпляр — к нему и отправляем.
        # Запущенный после обновления ждёт именно умирающего, поэтому окно
        # предшественника живым экземпляром не считается.
        if not restarted and singleton.focus_existing():
            return False
    return False


def take_over() -> bool:
    """Решает, что делать, когда мьютекс занят. True — запуск продолжается."""
    restarted = singleton.RESTART_FLAG in sys.argv

    # После самообновления прежний экземпляр ещё показывает окно и успешно
    # «отвечает» на просьбу показаться — а через мгновение закрывается.
    # Если принять это за живой экземпляр и выйти, не останется ни одного.
    if not restarted and singleton.focus_existing():
        return False

    # Сразу после самообновления старый процесс ещё доживает свои
    # мгновения: окна у него уже нет, а мьютекс ещё занят. Без этого
    # ожидания новый экземпляр каждый раз объявлял прошлый запуск
    # зависшим — и человек видел вопрос после каждого обновления.
    wait = RESTARTED_WAIT if restarted else PREDECESSOR_WAIT
    if _wait_for_predecessor(restarted=restarted, wait=wait):
        log.info("Прошлый экземпляр завершился, продолжаем запуск")
        return True

    if restarted:
        log.warning("Прежний экземпляр не закрылся за %.0f с — снимаю его", wait)
        singleton.terminate_others()
        if singleton.acquire():
            return True

    # Не дождались и окна нет — экземпляр действительно завис. Просто
    # выйти здесь нельзя: человек жмёт на ярлык, и ничего не
    # происходит, причём сколько угодно раз подряд.
    return revive_stuck_instance()


def revive_stuck_instance() -> bool:
    """Предлагает снять зависший экземпляр. True — можно продолжать запуск.

    Так выглядит «программа не открывается»: процесс в памяти есть, окна нет,
    мьютекс занят. Снимаем его только с согласия — вдруг экземпляр всего лишь
    не успел показать окно, и через мгновение покажет.
    """
    stuck = singleton.other_instances()
    if not stuck:
        dialogs.tell(
            None,
            "ZapretXmel уже запущен",
            "Программа уже работает, но окно ещё не появилось.",
            "Подождите несколько секунд и попробуйте ещё раз — или откройте "
            "её из значка в трее.",
        )
        return False

    if not dialogs.confirm(
        None,
        "ZapretXmel уже запущен",
        "Похоже, прошлый запуск завис.",
        "Программа есть в памяти, но её окно не отзывается. Завершить этот "
        "процесс и открыть программу заново?",
        action="Завершить и открыть",
    ):
        return False

    singleton.terminate_others()
    if singleton.acquire():
        return True

    dialogs.tell(
        None,
        "ZapretXmel",
        "Зависший процесс не удалось завершить.",
        "Снимите ZapretXmel.exe в диспетчере задач и запустите программу "
        "ещё раз.",
        tone="warning",
    )
    return False


UNINSTALL_FLAG = "--uninstall"


def uninstall_for_setup() -> int:
    """Убирает то, что программа принесла в систему. Зовёт удаление из «Приложений».

    Установщик стирает только свои файлы. Служба zapret, драйвер WinDivert,
    задача автозапуска, прокси и ядро — дело программы: без этого служба
    продолжала бы работать с удалёнными файлами, а ядро осталось бы на диске,
    если его переносили в другую папку.
    """
    from app.core import autostart, uninstall

    log.info("Удаление программы из «Приложений»")
    autostart.set_enabled(False)
    # Итог не пишем: журнал к этому времени отпущен и стёрт вместе с данными, а
    # вывода у собранной без консоли программы нет — print её бы уронил.
    uninstall.remove_everything()
    return 0


def main() -> int:
    if sys.argv[1:] == ["--smoke-webview-host"]:
        from app.core.webview_launch import smoke_embedded_host

        return smoke_embedded_host()
    # Проверка собранной версии: никакого интерфейса, только убедиться, что
    # программа вообще запускается и все модули внутри .exe на месте. Иначе
    # сломанную сборку обнаруживает уже пользователь — окно просто не
    # открывается, а причина остаётся в диалоге, которого никто не видел.
    if "--version" in sys.argv:
        # Печатать нечего и некуда: у собранной без консоли программы
        # стандартного потока нет вовсе, и обычный print уронил бы её — ровно
        # тем диалогом, который эта проверка и должна ловить. Значение здесь
        # только в коде возврата: ноль означает, что все модули на месте.
        return 0

    preview = next(
        (arg.partition("=")[2] for arg in sys.argv[1:]
         if arg == "--preview-shell" or arg.startswith("--preview-shell=")),
        None,
    )
    if "--preview-fixtures" in sys.argv[1:]:
        from app.ui.shell_fixture import run_fixture_preview

        return run_fixture_preview(sys.argv, preview)
    checking = smoke.requested()
    uninstalling = UNINSTALL_FLAG in sys.argv
    skip_elevation = not uninstalling and (
        "--no-elevate" in sys.argv or checking or preview is not None
    )
    managed_service = (
        not uninstalling and not skip_elevation and not elevation.is_admin()
        and status_client.ready_for_user_interface()
    )
    if managed_service and paths.uses_protected_core():
        try:
            paths.use_user_data()
        except OSError:
            managed_service = False
    if not ensure_admin(skip=skip_elevation or managed_service):
        return 0
    paths.ensure_dirs()
    logging_setup.setup()
    if checking:
        smoke.install_crash_exit()
    else:
        install_crash_handler()
    log.info("Запуск ZapretXmel (admin=%s)", elevation.is_admin())
    log.info("Версии — %s", _versions())

    # Файл прошлой версии удаляется здесь: пока программа работала,
    # сделать это было нельзя. По той же причине здесь убирается и то, что
    # осталось от прошлой папки после переезда на другой диск.
    if uninstalling:
        return uninstall_for_setup()

    selfupdate.cleanup()
    location.cleanup()

    set_app_identity()

    apply_ui_scale()
    app = QApplication(sys.argv)
    app.setApplicationName("ZapretXmel")
    app.setApplicationDisplayName("ZapretXmel")
    app.setDesktopFileName("ZapretXmel")
    app.setWindowIcon(QIcon(str(paths.logo_file())))
    app.setQuitOnLastWindowClosed(False)

    # Палитра выбирается до сборки таблицы стилей: она же из неё и
    # собирается.
    apply_chosen_theme()

    # Стили вешаем на приложение, а не на окно: меню в трее создаётся без
    # родителя и оформление окна до него не доходит.
    app.setStyleSheet(build_stylesheet())
    apply_palette(app)

    # Колесо мыши не должно менять значения при прокрутке страницы.
    guard = WheelGuard(app)
    app.installEventFilter(guard)

    # Проверка повторного запуска идёт именно здесь, после решения вопроса о
    # правах: при перезапуске через UAC старый процесс ещё доживает свои
    # мгновения, и более ранняя проверка приняла бы его за чужой экземпляр.
    if not singleton.acquire():
        log.info("Программа уже запущена")
        if not take_over():
            return 0

    # Задачи автозапуска из прежних версий не стартовали от батареи. Чиним в
    # фоне: вызов планировщика медленный, а окно ждать его не должно.
    threading.Thread(target=autostart.repair, name="autostart-repair", daemon=True).start()

    settings = Settings.load()
    motion.set_enabled(settings.animations)

    from app.ui.shell import MainWindow

    window = MainWindow(settings, managed_service=managed_service)
    demo = next(
        (arg for arg in sys.argv[1:] if arg == "--web-ui-demo" or arg.startswith("--web-ui-demo=")),
        None,
    )
    window.open_saved_shell_on_present = bool(
        settings.desktop_shell and not checking and not demo and preview is None
    )
    if settings.start_minimized or singleton.TRAY_FLAG in sys.argv:
        window.hide()
    else:
        window.present()

    if checking:
        smoke.run(app, window)
    elif preview is not None:
        from pathlib import Path

        from app.ui.web_demo import start_demo

        try:
            if not preview:
                raise ui_packages.PackageError("Укажите папку через --preview-shell=ПУТЬ.")
            package = ui_packages.load_preview_package(Path(preview))
        except ui_packages.PackageError as error:
            dialogs.tell(window, "Предпросмотр оболочки", str(error))
            window.present()
        else:
            start_demo(
                app, window, routes=package.routes, open_webview=True,
                preview=True, titlebar=package.titlebar, dialog_style=package.dialogs,
            )
    elif demo:
        from app.ui.web_demo import start_demo

        _, separator, package = demo.partition("=")
        start_demo(app, window, package_name=package if separator else "console")

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

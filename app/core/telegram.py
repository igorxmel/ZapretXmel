"""Telegram через локальный MTProto-прокси.

Telegram Desktop не ходит по TLS с SNI, поэтому обычные стратегии zapret его не
чинят — отсюда и впечатление, будто «запрет так не умеет». Лечится отдельным
сайдкаром [tg-ws-proxy](https://github.com/Flowseal/tg-ws-proxy) от тех же
авторов: он поднимает локальный MTProto-прокси, читает номер дата-центра из
обфусцированного init-пакета и гонит трафик до нужного ДЦ через WebSocket
поверх TLS.

Программу не форкаем и не вкладываем внутрь — скачиваем официальный релиз и
держим его в портативном режиме рядом с собой. Благодаря этому собственная
установка tg-ws-proxy у пользователя, если она есть, остаётся нетронутой:
портативный режим включается папкой `TgWsProxy_data` рядом с исполняемым файлом
и уводит настройки туда из `%APPDATA%`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import psutil

from app.core import paths, processes
from app.core import process as managed
from app.core.process import ManagedProcess
from app.core.updater import github

log = logging.getLogger(__name__)

REPO = github.TG_PROXY_REPO
EXECUTABLE = "TgWsProxy_windows.exe"
PORTABLE_DIR = "TgWsProxy_data"
CONFIG_NAME = "config.json"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 1443
SECRET_BYTES = 16


class TelegramError(Exception):
    """Прокси не установлен или его не удалось запустить."""


@dataclass(frozen=True)
class ProxyState:
    installed: bool
    running: bool
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    secret: str = ""

    @property
    def link(self) -> str:
        """Ссылка `tg://`, по которой Telegram сам пропишет прокси в настройках."""
        if not self.secret:
            return ""
        query = urlencode({"server": self.host, "port": self.port, "secret": self.secret})
        return f"tg://proxy?{query}"

    @property
    def label(self) -> str:
        if not self.installed:
            return "не установлен"
        return "работает" if self.running else "остановлен"


def home() -> Path:
    return paths.install_root() / "tgproxy"


def executable() -> Path:
    return home() / EXECUTABLE


def data_dir() -> Path:
    """Папка портативного режима: её наличие уводит настройки из %APPDATA%."""
    return home() / PORTABLE_DIR


def config_file() -> Path:
    return data_dir() / CONFIG_NAME


def is_installed() -> bool:
    return executable().exists()


def generate_secret() -> str:
    """Секрет MTProto — 16 случайных байт в шестнадцатеричном виде."""
    return secrets.token_bytes(SECRET_BYTES).hex()


def read_config() -> dict:
    path = config_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Не удалось прочитать %s", path)
        return {}
    return data if isinstance(data, dict) else {}


def write_config(values: dict) -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    config_file().write_text(
        json.dumps(values, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def configured_port() -> int:
    """Порт из настроек прокси — его можно сменить в разделе Telegram."""
    try:
        return int(read_config().get("port", DEFAULT_PORT))
    except (TypeError, ValueError):
        return DEFAULT_PORT


def ensure_config(port: int | None = None) -> dict:
    """Готовит конфигурацию прокси, сохраняя уже выбранный секрет и порт.

    Секрет прописан в настройках Telegram у пользователя, поэтому перегенерировать
    его при каждом запуске нельзя — иначе связь отвалится после перезапуска. Порт —
    тот, что выбран в настройках; раньше здесь каждый раз ставился 1443, и смена
    порта молча откатывалась.
    """
    config = read_config()
    config.setdefault("secret", generate_secret())
    # Только этот компьютер: прокси без пароля, открытый в сеть, — чужой выход в Telegram.
    config["host"] = DEFAULT_HOST
    config["port"] = port or int(config.get("port") or DEFAULT_PORT)
    # Обновлениями занимаемся мы, второй проверяющий тут лишний.
    config["check_updates"] = False
    # Окно прокси программа не показывает и автозапуском управляет сама.
    config["autostart"] = False
    write_config(config)
    return config


# --- настройки, которые показываем в разделе Telegram ---------------------------

# Ключ — как в config.json tg-ws-proxy, значение — что подставить, если ключа нет.
# Язык, тема и автозапуск окна прокси сюда не входят: окна мы не показываем, а
# автозапуском и обновлениями управляет программа.
SETTINGS: dict[str, object] = {
    "cfproxy": True,
    "h2": True,
    "no_secure": False,
    "cfproxy_user_domain_enabled": False,
    "cfproxy_user_domain": [],
    "cfproxy_worker_enabled": False,
    "cfproxy_worker_domain": [],
    "dc_ip": ["2:149.154.167.220", "4:149.154.167.220"],
    "verbose": False,
    "buf_kb": 256,
    "pool_size": 4,
    "log_max_mb": 5,
}

LIMITS = {"port": (1024, 65535), "buf_kb": (4, 4096), "pool_size": (0, 64), "log_max_mb": (1, 100)}

_DC_RULE = re.compile(r"^\d{1,3}:(\d{1,3}\.){3}\d{1,3}$")
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$", re.IGNORECASE)


def settings() -> dict:
    """Текущие настройки прокси с подставленными значениями по умолчанию."""
    config = read_config()
    found = {key: config.get(key, default) for key, default in SETTINGS.items()}
    found["port"] = configured_port()
    return found


def parse_dc_rules(text: str) -> list[str]:
    """«номер:IP» по одному на строку. Ошибка — ValueError с той строкой, что не так."""
    rules = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        octets = line.split(":", 1)[-1].split(".")
        if not _DC_RULE.match(line) or any(int(part) > 255 for part in octets):
            raise ValueError(f"не похоже на «номер:IP»: {line}")
        rules.append(line)
    return rules


def parse_domains(text: str) -> list[str]:
    """Домены через запятую или пробел. Ошибка — ValueError с тем доменом, что не так."""
    domains = [item.strip().lower() for item in re.split(r"[,\s]+", text) if item.strip()]
    for domain in domains:
        if not _DOMAIN.match(domain):
            raise ValueError(f"не похоже на домен: {domain}")
    return domains


def save_settings(values: dict) -> dict:
    """Пишет настройки в config.json прокси. Секрет и адрес не трогает.

    Числа проверяются по `LIMITS`: прокси с нулевым буфером или портом 80 просто не
    поднимется, и человек увидел бы это только по молчащему Telegram.
    """
    config = read_config()
    for key, value in values.items():
        if key != "port" and key not in SETTINGS:
            raise ValueError(f"неизвестная настройка: {key}")
        if key in LIMITS:
            low, high = LIMITS[key]
            value = int(value)
            if not low <= value <= high:
                raise ValueError(f"{key}: нужно от {low} до {high}")
        config[key] = value
    write_config(config)
    return config


def new_secret() -> str:
    """Новый ключ. Telegram со старым ключом к прокси больше не подключится."""
    config = read_config()
    config["secret"] = generate_secret()
    write_config(config)
    return config["secret"]


# --- почему прокси не работает -----------------------------------------------

STARTED_MARK = "starting"
_STATS = re.compile(r"stats: (.+)$")
# Хвоста хватает: строка статистики пишется раз в несколько минут, а читается это на
# каждом опросе состояния.
_TAIL_BYTES = 64 * 1024


_SECRET_PARAM = re.compile(r"(secret=)[^&\s\"']+", re.IGNORECASE)
# Ключ MTProto — 32 шестнадцатеричных знака, иногда с префиксом dd/ee и доменом за ним.
_SECRET_HEX = re.compile(r"\b(?:dd|ee)?[0-9a-f]{32}[0-9a-f]*\b", re.IGNORECASE)
HIDDEN = "••••"


def redact(line: str) -> str:
    """Строка журнала прокси без ключа.

    В журнале tg-ws-proxy есть ссылка подключения с ключом. Экран логов умеет
    «Скопировать», и строка с ключом уехала бы в чат вместе с вопросом о помощи —
    а по ключу к прокси может подключиться кто угодно.
    """
    line = _SECRET_PARAM.sub(lambda match: match.group(1) + HIDDEN, line)
    return _SECRET_HEX.sub(HIDDEN, line)


def log_tail(limit: int = 2000) -> list[str]:
    """Последние строки журнала прокси, уже без ключа. Нет журнала — пусто."""
    try:
        with log_file().open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 512 * 1024))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [redact(line) for line in text.splitlines()[-limit:]]


def log_file() -> Path:
    return data_dir() / "proxy.log"


def last_stats() -> dict[str, str]:
    """Последняя строка статистики прокси с этого запуска: «total=172 ws=0 cf=0 …».

    Прокси пишет её в свой журнал раз в несколько минут. Берём только строки после
    последнего запуска: старая статистика говорила бы о прошлом разе.
    """
    try:
        with log_file().open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - _TAIL_BYTES))
            tail = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return {}

    found: dict[str, str] = {}
    for line in tail:
        if STARTED_MARK in line and "TG WS Proxy" in line:
            found = {}
        elif match := _STATS.search(line):
            found = dict(
                pair.split("=", 1) for pair in match.group(1).split() if "=" in pair
            )
    return found


def _number(stats: dict[str, str], key: str) -> int:
    try:
        return int(stats.get(key, "0"))
    except ValueError:
        return 0


def is_stuck(stats: dict[str, str]) -> bool:
    """Telegram стучится, а до серверов не доходит ничего — ни напрямую, ни через Cloudflare.

    Так выглядел журнал, с которого всё началось: total=172, ws=0, cf=0, err=436,
    up=0.0B down=0.0B. Человек видит только «Telegram не грузится».
    """
    nothing_passed = stats.get("up", "") in ("0B", "0.0B") and stats.get("down", "") in (
        "0B",
        "0.0B",
    )
    return (
        _number(stats, "total") > 0
        and _number(stats, "err") > 0
        and _number(stats, "ws") == 0
        and _number(stats, "cf") == 0
        and nothing_passed
    )


def port_is_free(host: str = DEFAULT_HOST, port: int | None = None) -> bool:
    """Проверяет, не занят ли порт — чаще всего это уже запущенный экземпляр."""
    port = port or configured_port()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.3)
        return probe.connect_ex((host, port)) != 0
    finally:
        probe.close()


def version_file() -> Path:
    """Версия установленного прокси.

    Храним рядом с ним самим, а не в настройках: папка переезжает вместе с
    программой, и версия должна ехать за своим файлом. Сам tg-ws-proxy
    номер версии нигде не оставляет.
    """
    return home() / "version.txt"


def installed_version() -> str:
    try:
        return version_file().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def has_clients(port: int | None = None) -> bool:
    """Подключился ли к прокси хоть кто-нибудь.

    Прямо спросить Telegram, прописан ли у него прокси, нельзя: настройки он
    держит в своём формате, и лезть туда мы не станем. Зато видно обратное —
    установленное соединение с нашим портом. Если оно есть, значит клиент
    прокси нашёл и пользуется им; если нет — человек, скорее всего, не нажал
    «Открыть в Telegram».
    """
    port = port or configured_port()
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError, RuntimeError):
        log.debug("Список соединений недоступен")
        return False

    return any(
        connection.status == "ESTABLISHED"
        and connection.laddr
        and connection.laddr.port == port
        for connection in connections
    )


def running_instances(snapshot: list[tuple[int, str]] | None = None) -> list[int]:
    """Номера запущенных процессов прокси — по пути к нашему файлу.

    Спрашивать свой объект процесса недостаточно: tg-ws-proxy при запуске
    отпускает родительский процесс, наш дескриптор тут же становится
    мёртвым, и каждое нажатие поднимало ещё один экземпляр. В трее
    копились их значки, а порт занимал самый первый.
    """
    ours = executable()
    # Сначала по имени — это дёшево; путь спрашиваем только у совпавших.
    return [
        pid
        for pid in processes.pids_named(EXECUTABLE, snapshot=snapshot)
        if (path := processes.executable(pid)) and Path(path) == ours
    ]


def is_running_anywhere(snapshot: list[tuple[int, str]] | None = None) -> bool:
    return bool(running_instances(snapshot))


def kill_running(timeout: float = 5.0) -> int:
    """Снимает запущенные экземпляры прокси. Возвращает число снятых.

    Нужно перед заменой файла: Windows не даёт перезаписать работающий
    `.exe`, и обновление падало с «отказано в доступе» на переименовании
    скачанного `.part` — двадцать мегабайт скачивались впустую.

    Ищем по пути, а не по имени: чужую установку tg-ws-proxy, живущую
    где-то ещё, мы не трогаем.
    """
    victims: list[psutil.Process] = []
    for pid in running_instances():
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            victims.append(psutil.Process(pid))

    # Сначала по-хорошему: прокси держит свой значок в трее Windows и
    # убирает его сам при закрытии. Убитый насмерть, он оставляет фантом.
    for victim in victims:
        managed.ask_to_close(victim.pid)
    if victims:
        _, still_here = psutil.wait_procs(victims, timeout=managed.CLOSE_TIMEOUT)
        victims = still_here

    for process in victims:
        try:
            process.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    _, alive = psutil.wait_procs(victims, timeout=timeout)
    for process in alive:
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    return len(victims)


def latest_release(timeout: int = 20) -> github.Release:
    return github.latest_release(REPO, timeout=timeout)


def install(release: github.Release | None = None, progress=None, on_bytes=None) -> str:
    """Скачивает официальный релиз прокси рядом с приложением.

    `on_bytes` получает пару «скачано, всего»: файл весит два десятка
    мегабайт, и без счётчика установка выглядит зависшей.
    """
    release = release or latest_release()
    asset = next((a for a in release.assets if a.name == EXECUTABLE), None)
    if asset is None:
        raise TelegramError(f"в релизе {release.tag} нет файла {EXECUTABLE}")

    home().mkdir(parents=True, exist_ok=True)

    # Работающий прокси держит свой файл, и переименование скачанного на
    # его место падает с «отказано в доступе». Снимаем до загрузки, а не
    # после: иначе двадцать мегабайт качаются впустую.
    if kill_running():
        log.info("Прокси остановлен на время обновления")

    if progress:
        progress(f"Скачиваю {asset.name}{asset.size_note}…")

    try:
        github.download(asset, executable(), progress=on_bytes)
    except Exception as error:
        # Файл лежит на GitHub, а его у части провайдеров и режут — о чём
        # стоит сказать прямо, иначе человек будет искать причину в программе.
        raise TelegramError(
            f"не удалось скачать прокси: {error}. "
            "Если обход сейчас выключен, включите его и попробуйте снова — "
            "файл качается с GitHub, а он доступен не у всех провайдеров."
        ) from error
    ensure_config()
    try:
        version_file().write_text(release.version, encoding="utf-8")
    except OSError:
        log.warning("Не удалось запомнить версию прокси")

    log.info("tg-ws-proxy %s установлен", release.version)
    return release.version


class TelegramProxy:
    """Управляемый экземпляр tg-ws-proxy."""

    def __init__(self):
        # Вывод прокси не перехватываем. Раньше он шёл к нам по каналу, и
        # прокси жил на поводке у программы: стоило ей подвиснуть и перестать
        # читать канал, как тот переполнялся, прокси замирал на записи
        # очередной строки — и Telegram вставал вместе с ним. Читать там
        # нечего: прокси сам пишет журнал в `TgWsProxy_data/proxy.log`, а у
        # нас его строки только засоряли вывод winws.
        self._process = ManagedProcess(capture=False)

    def is_running(self) -> bool:
        return self._process.is_alive()

    def start(self) -> ProxyState:
        if not is_installed():
            raise TelegramError("прокси не установлен")
        if self.is_running():
            return self.state()

        config = ensure_config()
        # Флаг портативного режима передаём явно: папку рядом с exe прокси
        # создаёт сам, но полагаться на её наличие до первого запуска нельзя.
        self._process.start([str(executable()), "--portable"], cwd=home())
        log.info("tg-ws-proxy запущен на %s:%s", config["host"], config["port"])
        return ProxyState(
            installed=True,
            running=True,
            host=config["host"],
            port=int(config["port"]),
            secret=config.get("secret", ""),
        )

    def restart(self) -> ProxyState:
        """Перезапуск, чтобы прокси перечитал настройки: он читает их только при старте."""
        self.stop()
        return self.start()

    def stop(self) -> None:
        """Гасит прокси, давая ему убрать за собой значок в трее."""
        # Своего дескриптора мало: собранный одним файлом tg-ws-proxy
        # запускает второй процесс, и значок принадлежит ему, а не тому,
        # кого вернул Popen. Поэтому сперва просим закрыться всё, что
        # нашлось по нашему пути, и только потом отпускаем Job Object.
        kill_running()
        self._process.stop()

    def state(self) -> ProxyState:
        config = read_config()
        return ProxyState(
            installed=is_installed(),
            running=self.is_running(),
            host=config.get("host", DEFAULT_HOST),
            port=int(config.get("port", DEFAULT_PORT)),
            secret=config.get("secret", ""),
        )

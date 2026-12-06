"""Профили приложений: пропустить через обход конкретную программу.

Сразу о главном ограничении, потому что от него зависит всё остальное.
**Фильтровать по процессу winws не умеет и не сможет.** WinDivert отдаёт
идентификатор процесса только на слоях FLOW, SOCKET и REFLECT, а winws работает
на слое NETWORK, где этого поля нет. Отбирать трафик он умеет по портам,
адресам и содержимому пакета.

Поэтому «выбрать игру» здесь означает другое: программа смотрит, **куда именно
ходит** выбранное приложение, и собирает из этого фильтр по портам и адресам.
Следствия честные и показываются в интерфейсе:

* другое приложение, которое пойдёт на те же адреса и порты, попадёт под те же
  правила — фильтр не знает, кто отправитель;
* игры с меняющимся пулом серверов потребуют повторной записи;
* списки адресов в winws живут в пользовательской памяти, поэтому размер стоит
  держать разумным.

Профиль поднимается **отдельным процессом winws** на узком фильтре. К WinDivert
можно прицепить несколько экземпляров, и так основная стратегия остаётся
нетронутой: сломанный профиль выключается одной кнопкой и ни на что больше не
влияет.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import re
import socket
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from ipaddress import IPv4Network, ip_network
from pathlib import Path
from threading import Lock, Thread
from time import time

import psutil
import requests

from app.core import gamefilter, lists, paths, zapret2
from app.core.batfile import Section, StrategySpec

log = logging.getLogger(__name__)

# Служебные адреса, которые есть у всех и ничего не говорят о приложении.
_IGNORED_PREFIXES = ("127.", "0.", "169.254.", "224.", "239.", "255.")

# Признак секции, рассчитанной на произвольный трафик: именно её настройки
# подходят профилю приложения, потому что протокол заранее неизвестен.
ANY_PROTOCOL_FLAG = "--dpi-desync-any-protocol"

PROFILE_SUFFIX = ".json"
STEAM_PROFILE_NAME = "Steam · игровые подключения"
GAMING_LISTS = {
    "Epic Games и Fortnite": "EpicGames_Fortnite.txt",
    "Riot Games и Valorant": "RiotGames_Valorant.txt",
    "Battle.net": "BattleNet.txt",
    "Roblox": "Roblox.txt",
}
_SAFE_NAME_RE = re.compile(r"[^\w .()\-]+", re.UNICODE)


@dataclass(frozen=True)
class AppInfo:
    """Запущенная программа, которую можно выбрать для записи."""

    pid: int
    name: str
    exe: str

    @property
    def label(self) -> str:
        return f"{self.name} (pid {self.pid})"


@dataclass(frozen=True)
class Endpoint:
    """Куда ходило приложение."""

    address: str
    port: int
    protocol: str

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.address, self.port, self.protocol)


@dataclass
class Profile:
    """Собранный фильтр для одного приложения."""

    name: str
    exe: str = ""
    created_at: str = ""
    tcp_ports: list[int] = field(default_factory=list)
    udp_ports: list[int] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    source_strategy: str = ""
    # Поднимать профиль, когда приложение запустилось, и гасить, когда оно
    # закрылось. По умолчанию выключено: профиль — это ещё один экземпляр
    # winws, и включаться он должен осознанно.
    auto_start: bool = False
    gaming_list: bool = False
    domains: list[str] = field(default_factory=list)
    gaming_baseline: dict[str, list[str]] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        if self.gaming_list:
            return not (self.addresses or self.domains)
        return not (self.addresses and (self.tcp_ports or self.udp_ports))

    @property
    def summary(self) -> str:
        parts = [f"адресов {len(self.addresses)}"]
        if self.domains:
            parts.append(f"доменов {len(self.domains)}")
        if self.tcp_ports:
            parts.append(f"TCP-портов {len(self.tcp_ports)}")
        if self.udp_ports:
            parts.append(f"UDP-портов {len(self.udp_ports)}")
        return ", ".join(parts)


@dataclass(frozen=True)
class Program:
    """Программа, которая ходит в сеть, — со всеми своими процессами.

    Список по процессам выглядел как семь строк «Discord.exe (pid …)» подряд, и было
    непонятно, какую выбирать. Записывать при этом нужно их все: у браузеров и
    клиентов на Electron сеть держит не главный процесс, а соседний.
    """

    exe: str
    title: str
    pids: tuple[int, ...]

    @property
    def file_name(self) -> str:
        return Path(self.exe).name if self.exe else self.title


# Не то, что человек хочет пропустить через обход: службы Windows, сама программа,
# winws. Их видно в списке среди прочего, и они только мешают найти нужное.
_HIDDEN_NAMES = frozenset({*paths.WINWS_NAMES, "zapretxmel.exe", "python.exe", "pythonw.exe"})


def _is_hidden(exe: str, name: str) -> bool:
    if name.lower() in _HIDDEN_NAMES or not exe:
        return True
    windows = os.environ.get("SYSTEMROOT", r"C:\Windows").lower()
    return exe.lower().startswith(windows + "\\")


def display_name(exe: str) -> str:
    """Название из свойств файла («Google Chrome»), а без него — имя файла без .exe."""
    described = _file_description(exe) if exe else ""
    return described or Path(exe).stem or exe


@functools.lru_cache(maxsize=256)
def _file_description(exe: str) -> str:
    """FileDescription из ресурсов версии — то, что Windows пишет в диспетчере задач."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        version = ctypes.WinDLL("version")
        size = version.GetFileVersionInfoSizeW(exe, None)
        if not size:
            return ""
        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(exe, 0, size, buffer):
            return ""
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(
            buffer, "\\VarFileInfo\\Translation", ctypes.byref(pointer), ctypes.byref(length)
        ) or length.value < 4:
            return ""
        codes = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint16))
        block = f"\\StringFileInfo\\{codes[0]:04x}{codes[1]:04x}\\FileDescription"
        if not version.VerQueryValueW(buffer, block, ctypes.byref(pointer), ctypes.byref(length)):
            return ""
        # Длина бывает с запасом: за нулём лежит соседняя запись ресурса.
        return ctypes.wstring_at(pointer, length.value).split("\x00", 1)[0].strip()
    except (OSError, AttributeError, ValueError):
        return ""


def running_programs() -> list[Program]:
    """Программы с сетевыми соединениями, по одной строке на программу."""
    pids_by_exe: dict[str, set[int]] = {}
    for app in running_apps():
        if _is_hidden(app.exe, app.name):
            continue
        pids_by_exe.setdefault(app.exe, set()).add(app.pid)

    programs = [
        Program(exe=exe, title=display_name(exe), pids=tuple(sorted(pids)))
        for exe, pids in pids_by_exe.items()
    ]
    return sorted(programs, key=lambda program: program.title.lower())


def pids_of(exe: str) -> set[int]:
    """Все процессы, запущенные из этого файла, — и те, что появились позже."""
    found: set[int] = set()
    wanted = os.path.normcase(exe)
    for process in psutil.process_iter(["exe"]):
        path = process.info.get("exe") or ""
        if path and os.path.normcase(path) == wanted:
            found.add(process.pid)
    return found


def running_apps() -> list[AppInfo]:
    """Программы, у которых сейчас есть сетевые соединения.

    Показывать весь список процессов бессмысленно: выбирать нужно из того,
    что реально ходит в сеть.
    """
    active: dict[int, AppInfo] = {}

    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError, RuntimeError):
        log.debug("Список сетевых соединений недоступен")
        return []

    for connection in connections:
        if connection.pid is None or connection.pid in active:
            continue
        try:
            process = psutil.Process(connection.pid)
            active[connection.pid] = AppInfo(
                pid=connection.pid, name=process.name(), exe=process.exe() or ""
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    return sorted(active.values(), key=lambda app: app.name.lower())


def process_tree(pid: int) -> set[int]:
    """Сам процесс и его потомки: лаунчеры часто запускают игру отдельно."""
    try:
        process = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return set()

    found = {pid}
    with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
        found.update(child.pid for child in process.children(recursive=True))
    return found


def is_useful(address: str) -> bool:
    """Отсеивает служебные и несетевые адреса."""
    if not address or ":" in address:  # IPv6 в ipset сборки не используется
        return False
    return not address.startswith(_IGNORED_PREFIXES)


class Recorder:
    """Накопитель соединений выбранного приложения.

    Соединения опрашиваются периодически, а не перехватываются: короткие
    обращения так можно пропустить, зато не нужен ни драйвер, ни права сверх
    тех, что уже есть. Для сбора портов и адресов этого достаточно.
    """

    def __init__(self, pid: int | Iterable[int], exe: str = ""):
        """`pid` — процесс или все процессы программы. С `exe` в запись попадают и
        процессы, которые программа запустит уже во время записи."""
        roots = {pid} if isinstance(pid, int) else set(pid)
        self.pid = min(roots) if roots else 0
        self._roots = roots
        self._exe = exe
        self.seen: Counter[tuple[str, int, str]] = Counter()
        self._pids: set[int] = set()
        for root in roots:
            self._pids |= process_tree(root)

    @property
    def endpoints(self) -> list[Endpoint]:
        return [
            Endpoint(address=address, port=port, protocol=protocol)
            for (address, port, protocol) in self.seen
        ]

    def refresh_tree(self) -> None:
        if self._exe:
            self._roots |= pids_of(self._exe)
        for root in self._roots:
            self._pids |= process_tree(root)

    def sample(self) -> int:
        """Один опрос. Возвращает, сколько новых точек прибавилось."""
        before = len(self.seen)

        try:
            connections = psutil.net_connections(kind="inet")
        except (psutil.Error, OSError, RuntimeError):
            log.debug("Список сетевых соединений недоступен")
            return 0

        for connection in connections:
            if connection.pid not in self._pids or not connection.raddr:
                continue
            address, port = connection.raddr[0], connection.raddr[1]
            if not is_useful(address):
                continue
            protocol = "tcp" if connection.type == socket.SOCK_STREAM else "udp"
            self.seen[(address, port, protocol)] += 1

        return len(self.seen) - before


def build_profile(
    name: str,
    endpoints: list[Endpoint],
    exe: str = "",
    min_hits: int = 1,
    counts: Counter | None = None,
) -> Profile:
    """Сворачивает наблюдения в фильтр.

    Одиночные обращения можно отсечь через `min_hits`: в записи обычно оседает
    телеметрия и проверки обновлений, которые к работе приложения отношения
    не имеют.
    """
    chosen = [
        endpoint
        for endpoint in endpoints
        if counts is None or counts.get(endpoint.key, 0) >= min_hits
    ]

    return Profile(
        name=name,
        exe=exe,
        created_at=datetime.now().isoformat(timespec="seconds"),
        tcp_ports=sorted({e.port for e in chosen if e.protocol == "tcp"}),
        udp_ports=sorted({e.port for e in chosen if e.protocol == "udp"}),
        addresses=sorted({e.address for e in chosen}),
    )


# --- хранение -----------------------------------------------------------


def profiles_dir() -> Path:
    return paths.data_dir() / "profiles"


def safe_name(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", name).strip() or "профиль"
    return cleaned[:60]


def profile_file(name: str) -> Path:
    return profiles_dir() / f"{safe_name(name)}{PROFILE_SUFFIX}"


def save(profile: Profile, *, exclusive: bool = False) -> Path:
    profiles_dir().mkdir(parents=True, exist_ok=True)
    path = profile_file(profile.name)
    content = json.dumps(asdict(profile), indent=2, ensure_ascii=False)
    with path.open("x" if exclusive else "w", encoding="utf-8") as handle:
        handle.write(content)
    log.info("Профиль приложения сохранён: %s", path.name)
    return path


def load_all() -> list[Profile]:
    directory = profiles_dir()
    if not directory.is_dir():
        return []

    found: list[Profile] = []
    known = set(Profile.__dataclass_fields__)
    gaming_cache = _game_cache()
    for path in sorted(directory.glob(f"*{PROFILE_SUFFIX}")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            profile = Profile(**{k: v for k, v in data.items() if k in known})
            _resolve_gaming_profile(profile, gaming_cache)
            found.append(profile)
    return found


def ensure_steam_profile() -> Profile:
    """Создаёт профиль игровых подключений Valve или открывает уже сохранённый."""
    for profile in load_all():
        if profile.name.casefold() == STEAM_PROFILE_NAME.casefold():
            return profile

    snapshot = paths.assets_dir() / "steam-ipv4.txt"
    addresses = [line for line in snapshot.read_text(encoding="utf-8").splitlines()
                 if line and not line.startswith("#")]
    if not addresses or any(not IPv4Network(address).is_global for address in addresses):
        raise ValueError("В профиле Steam отсутствует корректный список адресов Valve.")

    # Удалённые порты клиента и Steamworks из справки Valve.
    # https://help.steampowered.com/en/faqs/view/2EA8-4D75-DA21-31EB
    profile = Profile(
        name=STEAM_PROFILE_NAME,
        created_at=datetime.now().isoformat(timespec="seconds"),
        tcp_ports=list(range(27015, 27051)),
        udp_ports=[3478, 4379, 4380, *range(27000, 27251)],
        addresses=addresses,
    )
    save(profile, exclusive=True)
    return profile


def parse_gaming_list(text: str) -> tuple[list[str], list[str]]:
    """В файлах из games/ домены и IP могут идти вперемешку."""
    addresses, _ = lists.parse_import(text, "ip")
    domains, _ = lists.parse_import(text, "domain")
    networks = [ip_network(address, strict=False) for address in addresses]
    public = [
        str(network) for network in networks
        if network.prefixlen and network.network_address.is_global and not network.is_multicast
    ]
    hosts = [domain for domain in domains if "." in domain and not lists.is_valid_ip(domain)]
    return list(dict.fromkeys(public)), hosts


_GAME_FEED = "https://raw.githubusercontent.com/medvedeff-true/ru-gaming-blocklist/main/games/"
_GAME_REFRESH_SECONDS = 24 * 60 * 60
_GAME_MAX_FILE = 512 * 1024
_game_refresh_lock = Lock()
_game_attempted_at = 0.0


def _game_cache_path() -> Path:
    return paths.data_dir() / "gaming-lists.json"


def _game_cache() -> dict:
    try:
        data = json.loads(_game_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _game_entries(text: str) -> dict[str, list[str]]:
    addresses, domains = parse_gaming_list(text)
    if not addresses and not domains:
        raise ValueError("В игровом списке нет корректных доменов или адресов.")
    return {"addresses": addresses, "domains": domains}


def _cached_game(cache: dict, filename: str) -> dict[str, list[str]] | None:
    records = cache.get("games")
    entries = records.get(filename) if isinstance(records, dict) else None
    if isinstance(entries, str):
        try:
            return _game_entries(entries)
        except ValueError:
            pass
    return None


def _bundled_game(filename: str) -> dict[str, list[str]]:
    path = paths.assets_dir() / "gaming" / filename
    return _game_entries(path.read_text(encoding="utf-8-sig"))


def _resolve_gaming_profile(profile: Profile, cache: dict) -> None:
    if not profile.gaming_list:
        return
    filename = next((filename for name, filename in GAMING_LISTS.items()
                     if profile.name.casefold() == f"{name} · игровой список".casefold()
                     or profile.gaming_baseline.get("source") == [filename]), None)
    if filename is None or (latest := _cached_game(cache, filename)) is None:
        return
    try:
        baseline = profile.gaming_baseline or _bundled_game(filename)
    except (OSError, ValueError):
        return
    # Сохраняем добавления и исключения из редактора поверх свежего списка.
    for field_name in ("addresses", "domains"):
        previous = set(baseline.get(field_name, []))
        current = getattr(profile, field_name)
        removed = previous.difference(current)
        added = (value for value in current if value not in previous)
        updated = (value for value in latest[field_name] if value not in removed)
        setattr(profile, field_name, list(dict.fromkeys([*updated, *added])))
    profile.gaming_baseline = {**latest, "source": [filename]}


def refresh_gaming_lists() -> None:
    """Обновляет всю копию списка, только когда получены все корректные файлы."""
    with _game_refresh_lock:
        current = _game_cache()
        stamp = current.get("checked_at")
        if isinstance(stamp, (int, float)) and 0 <= time() - stamp < _GAME_REFRESH_SECONDS:
            return
        records = {}
        for filename in GAMING_LISTS.values():
            with requests.get(_GAME_FEED + filename, stream=True, timeout=(3, 5),
                              allow_redirects=False) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Сервер не вернул игровой список.")
                data = bytearray()
                for chunk in response.iter_content(chunk_size=16 * 1024):
                    data.extend(chunk)
                    if len(data) > _GAME_MAX_FILE:
                        raise ValueError("Игровой список слишком большой.")
            text = data.decode("utf-8-sig")
            entries = _game_entries(text)
            records[filename] = "\n".join([*entries["addresses"], *entries["domains"]])
        cache = _game_cache_path()
        cache.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"checked_at": time(), "games": records}).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as handle:
            pending = Path(handle.name)
        try:
            pending.write_bytes(payload)
            pending.replace(cache)
        finally:
            pending.unlink(missing_ok=True)


def schedule_gaming_refresh() -> None:
    global _game_attempted_at
    if time() - _game_attempted_at < _GAME_REFRESH_SECONDS:
        return
    _game_attempted_at = time()

    def refresh() -> None:
        try:
            refresh_gaming_lists()
        except (OSError, ValueError, requests.RequestException) as error:
            log.info("Игровые списки пока не обновились: %s", error)

    Thread(target=refresh, name="gaming-lists", daemon=True).start()


def ensure_gaming_profile(name: str) -> Profile:
    if name == STEAM_PROFILE_NAME:
        return ensure_steam_profile()
    if name not in GAMING_LISTS:
        raise ValueError("Готовый игровой профиль не найден.")
    profile_name = f"{name} · игровой список"
    for profile in load_all():
        if profile.name.casefold() == profile_name.casefold():
            return profile

    filename = GAMING_LISTS[name]
    entries = _cached_game(_game_cache(), filename) or _bundled_game(filename)
    profile = Profile(
        name=profile_name, created_at=datetime.now().isoformat(timespec="seconds"),
        addresses=list(entries["addresses"]), gaming_list=True, domains=list(entries["domains"]),
        gaming_baseline={**entries, "source": [filename]},
    )
    save(profile, exclusive=True)
    return profile


def delete(name: str) -> None:
    profile_file(name).unlink(missing_ok=True)


# --- превращение в команду winws ----------------------------------------


def ipset_file(profile: Profile) -> Path:
    return paths.core_lists() / f"ipset-{safe_name(profile.name)}-app.txt"


def write_ipset(profile: Profile) -> Path:
    """Складывает адреса профиля в отдельный файл ipset."""
    path = ipset_file(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(profile.addresses) + "\n", encoding="utf-8")
    return path


def pick_template(spec: StrategySpec) -> Section | None:
    """Выбирает из стратегии секцию, подходящую профилю.

    Нужна та, что рассчитана на произвольный протокол: какой именно трафик у
    приложения, заранее неизвестно. В сборках Flowseal это секции игрового
    фильтра — они помечены `--dpi-desync-any-protocol`. Если такой нет,
    берётся последняя: в этих файлах она самая общая.
    """
    for section in spec.sections:
        if any(arg.startswith(ANY_PROTOCOL_FLAG) for arg in section.args):
            return section
    return spec.sections[-1] if spec.sections else None


def desync_args(section: Section) -> list[str]:
    """Оставляет от секции только то, что относится к способу обхода."""
    return [
        arg
        for arg in section.args
        if not arg.startswith(("--filter-", "--hostlist", "--ipset", "--wf-"))
    ]


def _profile_rules(profile: Profile) -> list[tuple[str, str, str]]:
    """Протокол, порты и ограничение области действия каждой секции."""
    rules = []
    if profile.gaming_list and profile.domains:
        hostlist = paths.core_lists() / f"hostlist-{safe_name(profile.name)}-app.txt"
        hostlist.parent.mkdir(parents=True, exist_ok=True)
        hostlist.write_text("\n".join(profile.domains) + "\n", encoding="utf-8")
        rules.extend((proto, ports, f"--hostlist={hostlist}")
                     for proto, ports in (("tcp", "80,443"), ("udp", "443")))
    if profile.addresses:
        ipset = write_ipset(profile)
        for proto, numbers in (("tcp", profile.tcp_ports), ("udp", profile.udp_ports)):
            ports = gamefilter.DEFAULT_RANGE if profile.gaming_list else ",".join(map(str, numbers))
            if ports:
                rules.append((proto, ports, f"--ipset={ipset}"))
    return rules


def _web_template(sections: Iterable[Section], protocol: str) -> Section | None:
    """Берёт обычное веб-правило выбранной стратегии для доменного списка."""
    return next((section for section in sections
                 if any(arg.startswith(f"--filter-{protocol}=") for arg in section.args)
                 and any(arg.startswith("--hostlist=") and arg.endswith("list-general.txt")
                         for arg in section.args)), None)


def _zapret2_profile(
    profile_rules: list[tuple[str, str, str]], spec: StrategySpec,
) -> list[str]:
    sections = zapret2.resolve_sections(spec.sections)
    global_args = [arg for arg in zapret2.launch_args(spec)
                   if not arg.startswith("--wf-") or arg.startswith("--wf-tcp-empty=")]
    rules: list[list[str]] = []
    out_ports: dict[str, list[str]] = {}
    in_ports: dict[str, list[str]] = {}
    for protocol, ports, scope in profile_rules:
        name = f"--name=GameFilter {protocol.upper()}"
        candidates = [
            (original, section) for original, section in zip(spec.sections, sections, strict=True)
            if zapret2.template_name(original) is None
            and any(arg.startswith(f"--filter-{protocol}=") for arg in section.args)
            and any(arg.startswith("--lua-desync=") for arg in section.args)
        ]
        selected = None
        if scope.startswith("--hostlist="):
            selected = _web_template((section for _, section in candidates), protocol)
        if selected is None:
            selected = next(
                (section for original, section in candidates if name in original.args), None,
            )
        if selected is None:
            selected = next(
                (section for _, section in reversed(candidates)
                 if not any(arg.startswith("--hostlist=") or arg.startswith("--hostlist-domains=")
                            for arg in section.args)),
                None,
            )
        if selected is None:
            raise ValueError(f"В стратегии «{spec.name}» нет общего правила {protocol.upper()}.")

        actions = zapret2.action_args(selected)
        out_ports.setdefault(protocol, []).append(ports)
        if any(arg.startswith("--in-range=") and arg != "--in-range=x" for arg in actions):
            in_ports.setdefault(protocol, []).append(ports)
        rules.append([f"--filter-{protocol}={ports}", scope, *actions])

    for protocol, ports in out_ports.items():
        global_args.append(f"--wf-{protocol}-out={','.join(ports)}")
        if protocol in in_ports:
            global_args.append(f"--wf-{protocol}-in={','.join(in_ports[protocol])}")
    return _join_profile_rules(global_args, rules)


def _join_profile_rules(global_args: list[str], rules: list[list[str]]) -> list[str]:
    for index, rule in enumerate(rules):
        if index:
            global_args.append("--new")
        global_args.extend(rule)
    return global_args


def to_argv(profile: Profile, spec: StrategySpec) -> list[str]:
    """Собирает командную строку для отдельного экземпляра winws."""
    if profile.is_empty:
        raise ValueError("Укажите область действия и порты профиля приложения.")
    profile_rules = _profile_rules(profile)
    if spec.engine == "winws2.exe":
        return _zapret2_profile(profile_rules, spec)
    template = pick_template(spec)
    if template is None:
        raise ValueError(f"в стратегии «{spec.name}» нет ни одной секции")

    rules = []
    out_ports: dict[str, list[str]] = {}
    for protocol, ports, scope in profile_rules:
        selected = template
        if scope.startswith("--hostlist="):
            selected = _web_template(spec.sections, protocol) or template
        out_ports.setdefault(protocol, []).append(ports)
        rules.append([f"--filter-{protocol}={ports}", scope, *desync_args(selected)])
    argv = [f"--wf-{protocol}={','.join(ports)}" for protocol, ports in out_ports.items()]
    return _join_profile_rules(argv, rules)


def as_spec(profile: Profile, spec: StrategySpec) -> StrategySpec:
    """Оформляет профиль как стратегию — её умеет запускать обычный WinwsProcess."""
    argv = to_argv(profile, spec)
    return StrategySpec(
        name=f"профиль: {profile.name}",
        path=profile_file(profile.name),
        argv=argv,
        sections=[Section(part) for part in _split_sections(argv)],
        engine=spec.engine,
    )


def _split_sections(argv: list[str]) -> list[list[str]]:
    sections: list[list[str]] = [[]]
    for arg in argv:
        if arg == "--new":
            sections.append([])
            continue
        sections[-1].append(arg)
    return [section for section in sections if section]

"""Настройки запуска и шаблоны профилей Flowseal для winws2."""

from __future__ import annotations

from app.core.batfile import Section, StrategySpec

PORT_FLAGS = frozenset(f"--wf-{protocol}-{direction}"
                       for protocol in ("tcp", "udp") for direction in ("in", "out"))
_ACTION_FLAGS = ("--in-range=", "--out-range=", "--payload=", "--lua-desync=")
_GLOBAL_PREFIXES = ("--wf-", "--lua-init=", "--blob=", "--ipcache-")


def is_global(arg: str) -> bool:
    return arg.startswith(_GLOBAL_PREFIXES)


def launch_args(spec: StrategySpec) -> list[str]:
    return [arg for arg in spec.argv if is_global(arg)]


def action_args(section: Section) -> list[str]:
    return [arg for arg in section.args if arg.startswith(_ACTION_FLAGS)]


def template_name(section: Section) -> str | None:
    for arg in section.args:
        if arg.startswith("--template="):
            return arg.partition("=")[2]
        if arg == "--template":
            return next((a.partition("=")[2] for a in section.args if a.startswith("--name=")), "")
    return None


def resolve_sections(sections: list[Section]) -> list[Section]:
    """Дополняет секции настройками объявленных ранее шаблонов.

    Порядок фильтров важен движку, поэтому в командной строке для запуска
    остаются оригинальные шаблоны и импорты. Здесь нужны их эффективные
    фильтры для сравнения секций и отбора методов для профиля приложения.
    """
    templates: dict[str, Section] = {}
    resolved = []
    for section in sections:
        expanded: list[str] = []
        for arg in section.args:
            if arg.startswith("--import="):
                name = arg.partition("=")[2]
                if name not in templates:
                    raise ValueError(f"В стратегии отсутствует шаблон «{name}».")
                expanded.extend(templates[name].args)
            elif not is_global(arg) and not arg.startswith(("--template", "--name=")):
                expanded.append(arg)
        effective = Section(expanded)
        if (name := template_name(section)) is not None:
            templates[name] = effective
        resolved.append(effective)
    return resolved

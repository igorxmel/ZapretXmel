"""Варианты настроек активного движка на базе стратегий Flowseal."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from app.core.batfile import StrategySpec

_REPEATS = re.compile(r"(?:(?<=:)repeats=|^--dpi-desync-repeats=)([0-9]+)(?=:|$)")
_MAX_VARIANTS = 8


def variants(
    bases: list[StrategySpec], used: list[StrategySpec], root: Path,
) -> Iterator[StrategySpec]:
    existing = {tuple(spec.argv) for spec in used}
    names = {path.stem.casefold() for path in root.glob("*.bat")}
    number = 1
    count = 0
    for base in bases:
        for mode, factor in (({"tcp"}, 0.5), ({"udp"}, 0.5), ({"tcp", "udp"}, 1.5),
                             ({"tcp"}, 1.5), ({"udp"}, 1.5)):
            argv = _vary(base.argv, mode, factor)
            if tuple(argv) in existing:
                continue
            existing.add(tuple(argv))
            while f"general (подбор {number})" in names:
                number += 1
            name = f"general (Подбор {number})"
            number += 1
            yield StrategySpec(name, root / f"{name}.bat", argv, engine=base.engine)
            count += 1
            if count == _MAX_VARIANTS:
                return


def _vary(argv: list[str], protocols: set[str], factor: float) -> list[str]:
    result = []
    protocol = ""
    for arg in argv:
        if arg == "--new":
            protocol = ""
        elif arg.startswith("--filter-tcp="):
            protocol = "tcp"
        elif arg.startswith("--filter-udp="):
            protocol = "udp"
        if protocol in protocols and arg.startswith(("--lua-desync=", "--dpi-desync-repeats=")):
            def scale(match: re.Match[str]) -> str:
                repeats = int(match[1])
                if not 1 <= repeats <= 12:
                    return match[0]
                bounded = max(1, min(12, round(repeats * factor)))
                return f'{match[0].partition("=")[0]}={bounded}'

            arg = _REPEATS.sub(scale, arg)
        result.append(arg)
    return result

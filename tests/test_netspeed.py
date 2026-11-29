"""Потери и скачки пинга не приписываются сети по одному узлу."""

import pytest

from app.core import netspeed


@pytest.mark.parametrize(
    ("samples", "quality"),
    [
        ([[20, 22, 21], [28, 35, 30], [None, None, None]], "responding"),
        ([[20, None, 21], [None, 35, 30], [18, 19, 20]], "unstable"),
        ([[20, 190, 21], [25, 29, 230], [18, 19, 20]], "unstable"),
        ([[20, None, 21], [28, 35, 30], [None, None, None]], "responding"),
        ([[20, None, 21], [None, None, None], [None, None, None]], "unknown"),
        ([[None, None, None]] * 3, "no_reply"),
    ],
)
def test_quality_requires_consistent_evidence(samples, quality) -> None:
    assert netspeed.assess(samples) == quality

"""Подбор с остановкой на первой стратегии, где работает всё.

Полный прогон 22 стратегий — около минуты. Если нужна просто рабочая, быстрее
начать с тех, что работали раньше, и остановиться на первой подошедшей.
"""

from __future__ import annotations

import json
from itertools import count
from types import SimpleNamespace

import pytest

from app.core import repair, stability
from app.core.probe import autopick
from app.core.probe.services import CheckResult, Service, ServiceResult
from app.core.probe.targets import Target


def _score(name: str, *working: bool) -> autopick.StrategyScore:
    services = [
        ServiceResult(service=f"s{i}", checks=[CheckResult(f"s{i}", ok, "", target=f"s{i}")])
        for i, ok in enumerate(working)
    ]
    return autopick.StrategyScore(name=name, ok=sum(working), services=services)


@pytest.fixture
def picker(monkeypatch: pytest.MonkeyPatch):
    """Подбор без winws и сети: исход каждой стратегии задаёт тест."""
    outcomes: dict[str, autopick.StrategyScore] = {}
    tried: list[str] = []
    monkeypatch.setattr(autopick.winws, "find_instances", lambda: [])
    monkeypatch.setattr(autopick.winws, "kill_all", lambda *a, **k: 0)
    monkeypatch.setattr(autopick.ipset, "status", lambda: "any")

    made = autopick.AutoPicker()
    baseline = _score(autopick.BASELINE_NAME, False, False)
    baseline.is_baseline = True
    monkeypatch.setattr(made, "_measure", lambda *a, **k: baseline)

    def run_one(spec, *_args):
        tried.append(spec.name)
        return outcomes[spec.name]

    monkeypatch.setattr(made, "_run_one", run_one)
    made.outcomes, made.tried = outcomes, tried
    return made


def _specs(*names: str) -> list:
    return [SimpleNamespace(name=name) for name in names]


def _all_work(score: autopick.StrategyScore) -> bool:
    return repair.fully_works(score)


def test_stops_on_the_first_strategy_where_everything_works(picker) -> None:
    picker.outcomes.update(
        a=_score("a", True, False), b=_score("b", True, True), c=_score("c", True, True)
    )

    report = picker.run(_specs("a", "b", "c"), stop_when=_all_work)

    assert picker.tried == ["a", "b"]
    assert report.stopped_early
    assert report.best.name == "b"
    assert "проверено 2 из 3" in report.verdict


@pytest.mark.parametrize(
    ("fast", "results", "should_skip"),
    [
        (True, [[("a", True), ("a", True), ("b", True)]], True),
        (True, [[("a", True), ("b", False)]], False),
        (True, [[("a", True)]], False),
        (False, [[("a", True), ("b", True)]], False),
    ],
)
def test_healthy_baseline_skips_strategies_only_in_fast_mode(
    picker, monkeypatch, fast, results, should_skip,
) -> None:
    service = Service("sites", targets=[
        Target("a", "https://example.com"), Target("b", "https://example.org"),
    ])
    groups = [
        ServiceResult("sites", [CheckResult(name, ok, "", target=name) for name, ok in checks])
        for checks in results
    ]
    baseline = autopick.build_services_score(autopick.BASELINE_NAME, groups, [], is_baseline=True)
    monkeypatch.setattr(picker, "_measure", lambda *args, **kw: baseline)
    picker.outcomes["test"] = _score("test", True)

    report = picker.run(_specs("test"), [service], stop_when=_all_work if fast else None)
    assert report.ended_at_baseline is should_skip
    assert picker.tried == ([] if should_skip else ["test"])
    if should_skip:
        assert report.best is None
        assert "стратегии не запускались" in report.verdict
        assert "startup" not in report.timings


def test_ping_only_baseline_does_not_end_fast_search(picker, monkeypatch) -> None:
    service = Service("ping", targets=[Target("dns", ping_host="127.0.0.1")])
    group = ServiceResult("ping", [CheckResult("dns", True, "")], measures_bypass=False)
    baseline = autopick.build_services_score(autopick.BASELINE_NAME, [group], [], is_baseline=True)
    monkeypatch.setattr(picker, "_measure", lambda *args, **kw: baseline)
    picker.outcomes["test"] = _score("test", True)

    report = picker.run(_specs("test"), [service], stop_when=_all_work)
    assert not report.ended_at_baseline
    assert picker.tried == ["test"]


def test_without_the_tick_every_strategy_is_tried(picker) -> None:
    picker.outcomes.update(a=_score("a", True, True), b=_score("b", True, True))

    report = picker.run(_specs("a", "b"))

    # Обе прошли всё — шли вровень, и полный прогон перепроверяет таких лидеров.
    assert picker.tried[:2] == ["a", "b"]
    assert report.rechecked == ["a", "b"]
    assert not report.stopped_early


def test_nothing_fully_works_means_a_full_pass(picker) -> None:
    picker.outcomes.update(a=_score("a", True, False), b=_score("b", False, True))

    report = picker.run(_specs("a", "b"), stop_when=_all_work)

    assert picker.tried == ["a", "b"]
    assert not report.stopped_early


def test_last_strategy_succeeding_is_not_an_early_stop(picker) -> None:
    picker.outcomes.update(a=_score("a", False, False), b=_score("b", True, True))

    report = picker.run(_specs("a", "b"), stop_when=_all_work)

    assert not report.stopped_early
    assert "проверено" not in report.verdict


def test_order_puts_favorites_then_the_most_reliable_first(monkeypatch) -> None:
    reliability = {"steady": 0.9, "shaky": 0.2, "unknown": 0.5, "liked": 0.1}
    monkeypatch.setattr(
        stability,
        "rank",
        lambda names, broken=None: sorted(names, key=lambda n: -reliability.get(n, 0.5)),
    )

    names = ["shaky", "unknown", "steady", "liked"]

    assert repair.ordered(names, ["liked"]) == ["liked", "steady", "unknown", "shaky"]
    # «Починить» берёт то же начало списка.
    assert repair.shortlist(names, ["liked"], current="") == ["liked", "steady", "unknown"]


def test_timing_estimates_from_strategies_already_done() -> None:
    from app.ui.views.autopick import timing

    assert timing(5, 0, 22, False) == "Прошло 0:05"
    assert timing(10, 5, 22, False) == "Прошло 0:10 · осталось около 0:34"
    # С остановкой на первой рабочей оценка — потолок: подбор может кончиться раньше.
    assert timing(10, 5, 22, True) == "Прошло 0:10 · осталось не больше 0:34"
    assert timing(70, 22, 22, False) == "Прошло 1:10"


def test_phase_timings_keep_recheck_separate_and_persist(picker, monkeypatch, tmp_path) -> None:
    ticks = count()
    monkeypatch.setattr(autopick, "perf_counter", lambda: float(next(ticks)))
    monkeypatch.setattr(autopick.paths, "history_dir", lambda: tmp_path)

    def run_one(spec, *_args):
        for name in ("startup", "probes", "cleanup"):
            with picker._timed(name):
                pass
        return _score(spec.name, True, True)

    monkeypatch.setattr(picker, "_run_one", run_one)
    report = picker.run(_specs("a", "b"))
    assert report.rechecked == ["a", "b"]
    assert report.timings["baseline"] == 1
    assert report.timings["startup"] == report.timings["probes"] == report.timings["cleanup"] == 2
    assert report.timings["recheck"] > 0
    assert report.timings["total"] == sum(
        value for name, value in report.timings.items() if name != "total"
    )
    saved = json.loads(autopick.save_report(report).read_text(encoding="utf-8"))
    assert saved["timings_seconds"] == report.timings

    resumed = picker.run(_specs("a", "b"), stop_when=_all_work, done=report.ranked)
    assert resumed.resumed == 1
    assert "startup" not in resumed.timings and "recheck" not in resumed.timings

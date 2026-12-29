"""The figures, checked by hand and against a second, independent calculation."""
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from journal import stats
from journal.store import clean


def entry(number, status, r=None, at=None, **fields):
    at = at or f"2026-11-{number:02d}T10:00:00Z"
    return {**clean({"status": status, "r": r, "at": at, **fields}), "id": f"{number:032x}"}


def report(entries, **options):
    return stats.report(sorted(entries, key=lambda e: e["at"], reverse=True), **options)


def test_worked_example():
    # +2, -1, -1, 0, +3, -1 and one open trade
    trades = [("gewinn", 2), ("verlust", 1), ("verlust", 1), ("be", 0), ("gewinn", 3), ("verlust", 1), ("offen", None)]
    result = report([entry(i, s, r) for i, (s, r) in enumerate(trades, 1)])
    s = result["summary"]
    assert (s["closed"], s["wins"], s["losses"], s["even"], result["open"]) == (6, 2, 3, 1, 1)
    assert s["rate"] == 2 / 5
    assert s["sum"] == 2 and s["avg"] == pytest.approx(2 / 6)
    assert s["avg_win"] == 2.5 and s["avg_loss"] == -1
    assert s["profit_factor"] == pytest.approx(5 / 3, abs=1e-6)
    assert s["needed_rate"] == pytest.approx(1 / 3.5)
    assert [p["total"] for p in result["curve"]] == [2, 1, 0, 0, 3, 2]
    assert result["drawdown"] == 2
    assert result["streaks"] == {"kind": "verlust", "length": 1, "best_win": 1, "worst_loss": 2}


def test_wilson_matches_published_values():
    # Newcombe 1998, table I, method 3: 81/263, 15/148, 0/20, 1/29
    for wins, total, low, high in [(81, 263, .2553, .3662), (15, 148, .0624, .1605), (0, 20, 0, .1611), (1, 29, .0061, .1718)]:
        assert stats.wilson(wins, total) == pytest.approx((low, high), abs=1e-4)


def test_drawdown_counts_from_the_start():
    assert report([entry(1, "verlust", 1), entry(2, "verlust", 2)])["drawdown"] == 3


def test_empty_and_open_only():
    for entries in ([], [entry(1, "offen")]):
        result = report(entries)
        assert result["summary"]["rate"] is None and result["summary"]["sum"] is None
        assert result["curve"] == [] and result["days"] == {} and result["groups"]["setup"] == []


def test_trades_without_a_value_count_for_the_rate_only():
    s = report([entry(1, "gewinn"), entry(2, "verlust", 1)])["summary"]
    assert (s["rate"], s["closed"], s["valued"], s["sum"]) == (.5, 2, 1, -1)


def test_only_wins_have_no_profit_factor():
    s = report([entry(1, "gewinn", 2)])["summary"]
    assert s["profit_factor"] is None and s["needed_rate"] is None


def test_days_and_hours_follow_the_local_time_zone():
    late = entry(1, "gewinn", 1, at="2026-06-30T22:30:00Z")  # 00:30 on July 1st in Berlin
    berlin, utc = report([late], tz="Europe/Berlin"), report([late], tz="nowhere/land")
    assert list(berlin["days"]) == ["2026-07-01"] and list(utc["days"]) == ["2026-06-30"]
    assert berlin["groups"]["weekday"][0]["name"] == "Mittwoch"
    assert berlin["groups"]["hour"][0]["name"] == "00 bis 02 Uhr"


@pytest.mark.parametrize("seed", range(40))
def test_random_journals_match_an_independent_calculation(seed):
    rng = random.Random(seed)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    entries, truth = [], []
    for i in range(rng.randrange(0, 150)):
        status = rng.choice(["gewinn", "gewinn", "verlust", "verlust", "be", "offen"])
        size = None if rng.random() < .15 else rng.randrange(1, 500)
        value = None if status == "offen" or size is None else {"gewinn": size, "verlust": -size, "be": size}[status]
        tags = {"setup": rng.choice(["", "A", "B", "C"]), "mistakes": rng.sample(["x", "y", "z"], rng.randrange(3))}
        at = start + timedelta(minutes=17 * i)
        entries.append(entry(i, status, None if size is None else size / 100, at.isoformat(), **tags))
        if status != "offen":
            truth.append((status, None if value is None else Fraction(value, 100), tags))
    result = report(entries)

    def check(figures, trades):
        counts = Counter(t[0] for t in trades)
        values = [t[1] for t in trades if t[1] is not None]
        decided = counts["gewinn"] + counts["verlust"]
        assert figures["closed"] == len(trades)
        assert figures["rate"] == (counts["gewinn"] / decided if decided else None)
        near = lambda x: None if x is None else pytest.approx(float(x), abs=2e-6)
        assert figures["sum"] == near(sum(values) if values else None)
        assert figures["avg"] == near(Fraction(sum(values), len(values)) if values else None)
        up, down = sum(v for v in values if v > 0), sum(v for v in values if v < 0)
        assert figures["profit_factor"] == near(Fraction(up, -down) if down else None)
        if figures["avg_win"] and figures["avg_loss"]:
            # at the needed hit rate, gains and losses must cancel out
            p = figures["needed_rate"]
            assert p * figures["avg_win"] + (1 - p) * figures["avg_loss"] == pytest.approx(0, abs=1e-5)

    check(result["summary"], truth)
    for row in result["groups"]["setup"]:
        check(row, [t for t in truth if t[2]["setup"] == row["name"]])
    for row in result["groups"]["mistake"]:
        check(row, [t for t in truth if row["name"] in t[2]["mistakes"]])

    # drawdown as the worst of all pairs, streaks from the written-out sequence
    totals = [Fraction(0)]
    for _, value, _ in truth:
        if value is not None:
            totals.append(totals[-1] + value)
    worst = max(totals[i] - totals[j] for i in range(len(totals)) for j in range(i, len(totals)))
    assert result["drawdown"] == pytest.approx(float(worst), abs=2e-6)
    letters = "".join(t[0][0] for t in truth if t[0] != "be")
    assert result["streaks"]["worst_loss"] == max(map(len, letters.split("g")), default=0)
    assert result["streaks"]["best_win"] == max(map(len, letters.split("v")), default=0)
    assert sum(day["trades"] for day in result["days"].values()) == len(truth)

"""
Performance figures for a list of journal entries.

Definitions
  Hit rate        wins / (wins + losses); break-even and open trades do not count
  Sum, average    over closed trades that have a result in the chosen unit
  Profit factor   sum of gains / |sum of losses|
  Payoff          average win / |average loss|
  Needed rate     hit rate at which wins and losses cancel out: 1 / (1 + payoff)
  Drawdown        largest fall of the cumulative result from an earlier high (start = 0)
  Streaks         wins or losses in a row by time; break-even neither counts nor interrupts
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

UNITS = ("r", "pnl")
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
_PLAN = {"ja": "Eingehalten", "teils": "Teilweise", "nein": "Nicht eingehalten"}
_DIR = {"long": "Long", "short": "Short"}

Entry = dict[str, Any]


def _mean(values: list[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def _round(value: float | None) -> float | None:
    """Hide binary rounding noise such as 0.30000000000000004."""
    return None if value is None else round(value, 6) + 0.0


def wilson(wins: int, total: int) -> tuple[float, float] | None:
    """95 % interval for a hit rate; stays sensible for few trades."""
    if not total:
        return None
    z, p = 1.959964, wins / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


def summary(entries: Iterable[Entry], unit: str) -> dict[str, Any]:
    closed = [e for e in entries if e["status"] != "offen"]
    wins = [e for e in closed if e["status"] == "gewinn"]
    losses = [e for e in closed if e["status"] == "verlust"]
    decided = len(wins) + len(losses)
    values = [e[unit] for e in closed if e[unit] is not None]
    gains = math.fsum(v for v in values if v > 0)
    lost = -math.fsum(v for v in values if v < 0)
    avg_win = _mean([e[unit] for e in wins if e[unit] is not None])
    avg_loss = _mean([e[unit] for e in losses if e[unit] is not None])
    payoff = avg_win / -avg_loss if avg_win and avg_loss else None
    interval = wilson(len(wins), decided)
    return {
        "closed": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "even": len(closed) - decided,
        "valued": len(values),
        "rate": len(wins) / decided if decided else None,
        "rate_low": interval[0] if interval else None,
        "rate_high": interval[1] if interval else None,
        "sum": _round(math.fsum(values)) if values else None,
        "avg": _round(_mean(values)),
        "avg_win": _round(avg_win),
        "avg_loss": _round(avg_loss),
        "profit_factor": _round(gains / lost) if lost else None,
        "payoff": _round(payoff),
        "needed_rate": 1 / (1 + payoff) if payoff else None,
    }


def _curve(closed: list[Entry], unit: str) -> tuple[list[dict[str, Any]], float]:
    total = peak = drawdown = 0.0
    points = []
    for entry in closed:
        if entry[unit] is None:
            continue
        total += entry[unit]
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
        points.append({"id": entry["id"], "at": entry["at"], "setup": entry["setup"], "value": entry[unit], "total": _round(total)})
    return points, _round(drawdown) or 0.0


def _streaks(closed: list[Entry]) -> dict[str, Any]:
    best = {"gewinn": 0, "verlust": 0}
    kind, length = "", 0
    for entry in closed:
        if entry["status"] not in best:
            continue
        length = length + 1 if entry["status"] == kind else 1
        kind = entry["status"]
        best[kind] = max(best[kind], length)
    return {"kind": kind, "length": length, "best_win": best["gewinn"], "worst_loss": best["verlust"]}


def report(entries: list[Entry], unit: str = "r", tz: str = "UTC") -> dict[str, Any]:
    """All figures the page shows. Expects entries newest first, as the store returns them."""
    if unit not in UNITS:
        raise ValueError("unknown unit")
    try:
        zone: Any = ZoneInfo(tz)
    except (KeyError, ValueError, OSError):
        zone = timezone.utc

    def local(entry: Entry) -> datetime:
        return datetime.fromisoformat(entry["at"]).astimezone(zone)

    closed = [e for e in reversed(entries) if e["status"] != "offen"]
    points, drawdown = _curve(closed, unit)

    def group(keys: Callable[[Entry], list[str]], order: list[str] | None = None) -> list[dict[str, Any]]:
        buckets: dict[str, list[Entry]] = {}
        for entry in closed:
            for key in keys(entry):
                if key:
                    buckets.setdefault(key, []).append(entry)
        rows = [{"name": name, **summary(bucket, unit)} for name, bucket in buckets.items()]
        if order:
            return sorted(rows, key=lambda row: order.index(row["name"]))
        return sorted(rows, key=lambda row: (-row["closed"], row["name"].lower()))

    def hours(entry: Entry) -> list[str]:
        start = local(entry).hour // 2 * 2
        return [f"{start:02d} bis {start + 2:02d} Uhr"]

    days: dict[str, dict[str, Any]] = {}
    for entry in closed:
        day = days.setdefault(local(entry).date().isoformat(), {"trades": 0, "sum": None})
        day["trades"] += 1
        if entry[unit] is not None:
            day["sum"] = _round((day["sum"] or 0) + entry[unit])

    return {
        "unit": unit,
        "summary": summary(closed, unit),
        "open": len(entries) - len(closed),
        "curve": points,
        "drawdown": drawdown,
        "streaks": _streaks(closed),
        "days": days,
        "groups": {
            "setup": group(lambda e: [e["setup"]]),
            "mood": group(lambda e: [e["mood"]]),
            "plan": group(lambda e: [_PLAN.get(e["plan"], "")], list(_PLAN.values())),
            "mistake": group(lambda e: e["mistakes"]),
            "market": group(lambda e: [e["market"]]),
            "dir": group(lambda e: [_DIR.get(e["dir"], "")]),
            "tf": group(lambda e: [e["tf"]]),
            "weekday": group(lambda e: [WEEKDAYS[local(e).weekday()]], WEEKDAYS),
            "hour": sorted(group(hours), key=lambda row: row["name"]),
        },
    }

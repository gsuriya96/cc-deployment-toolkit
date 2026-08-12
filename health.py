"""Adoption health scoring for Cursor rollout across engineering teams.

This module owns the data model and the scoring math. It writes nothing to
stdout; see ``report.py`` for rendering. The lone output path is
``export_at_risk_csv``, which writes a machine-readable file for downstream
tools rather than formatting anything for a human to read.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# --- Scoring model -----------------------------------------------------------
# Weights sum to 1.0. Adjust here to retune the model.
WEIGHT_ACTIVATION = 0.40
WEIGHT_USAGE = 0.35
WEIGHT_RECENCY = 0.25

# A team earns full activation credit at 85% rather than 100%, since a handful of
# engineers on any team are on leave, on loan, or otherwise not writing code.
TARGET_ACTIVATION_RATE = 0.85

# Weekly agent runs per active seat that we consider fully embedded usage.
TARGET_RUNS_PER_SEAT = 25.0

# Recency earns full credit inside the grace window and decays linearly to zero.
RECENCY_FULL_CREDIT_DAYS = 2
RECENCY_ZERO_DAYS = 21

HEALTHY_THRESHOLD = 70.0
WATCH_THRESHOLD = 45.0

# Totals are rounded to this many decimals before banding, because every
# renderer displays the score at this precision. Banding the unrounded total
# would let a team display 70.0 while carrying a 'watch' status.
SCORE_PRECISION = 1

# Thresholds used only to phrase the human-readable signals, not to score.
LOW_ACTIVATION_RATE = 0.60
LOW_RUNS_PER_SEAT = 12.0
STALE_DAYS = 7
PR_CYCLE_TARGET_HOURS = 24.0
CYCLE_TREND_WEEKS = 8

REQUIRED_INT_FIELDS = ("engineers_count", "cursor_seats_active", "weekly_agent_runs")


class HealthStatus(str, Enum):
    """Adoption health band for a team."""

    HEALTHY = "healthy"
    WATCH = "watch"
    AT_RISK = "at-risk"

    @property
    def label(self) -> str:
        """Fixed-width display tag, e.g. ``[AT RISK]``."""
        return "[{}]".format(self.value.replace("-", " ").upper())


@dataclass(frozen=True)
class Team:
    """One engineering team's adoption snapshot."""

    team_name: str
    org: str
    engineers_count: int
    cursor_seats_active: int
    weekly_agent_runs: int
    avg_pr_cycle_time_hours: float
    last_active_date: date
    pr_cycle_weeks: Tuple[float, ...] = ()

    @property
    def seat_activation_rate(self) -> float:
        """Fraction of engineers on an active seat, in ``[0.0, 1.0]``."""
        if self.engineers_count <= 0:
            return 0.0
        return min(self.cursor_seats_active / self.engineers_count, 1.0)

    @property
    def runs_per_active_seat(self) -> float:
        """Weekly agent runs per active seat. Zero when nobody has activated."""
        if self.cursor_seats_active <= 0:
            return 0.0
        return self.weekly_agent_runs / self.cursor_seats_active

    def days_since_active(self, as_of: date) -> int:
        return max((as_of - self.last_active_date).days, 0)


@dataclass
class TeamHealth:
    """A scored team, with the component scores that produced the total."""

    team: Team
    activation_score: float
    usage_score: float
    recency_score: float
    score: float
    status: HealthStatus
    days_since_active: int
    signals: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "team_name": self.team.team_name,
            "org": self.team.org,
            "engineers_count": self.team.engineers_count,
            "cursor_seats_active": self.team.cursor_seats_active,
            "seat_activation_rate": round(self.team.seat_activation_rate, 4),
            "weekly_agent_runs": self.team.weekly_agent_runs,
            "runs_per_active_seat": round(self.team.runs_per_active_seat, 2),
            "avg_pr_cycle_time_hours": self.team.avg_pr_cycle_time_hours,
            "last_active_date": self.team.last_active_date.isoformat(),
            "days_since_active": self.days_since_active,
            "activation_score": round(self.activation_score, 1),
            "usage_score": round(self.usage_score, 1),
            "recency_score": round(self.recency_score, 1),
            "score": round(self.score, SCORE_PRECISION),
            "status": self.status.value,
            "signals": list(self.signals),
        }


def _clamped_ratio(value: float, target: float) -> float:
    """Progress toward ``target`` as a 0-100 score, capped at 100."""
    if target <= 0:
        return 100.0
    return min(max(value / target, 0.0), 1.0) * 100.0


def score_activation(team: Team) -> float:
    """How much of the team is actually on a seat."""
    return _clamped_ratio(team.seat_activation_rate, TARGET_ACTIVATION_RATE)


def score_usage(team: Team) -> float:
    """How deeply the activated seats use agents each week."""
    return _clamped_ratio(team.runs_per_active_seat, TARGET_RUNS_PER_SEAT)


def score_recency(team: Team, as_of: date) -> float:
    """Full credit inside the grace window, linear decay to zero at the cutoff."""
    days = team.days_since_active(as_of)
    if days <= RECENCY_FULL_CREDIT_DAYS:
        return 100.0
    if days >= RECENCY_ZERO_DAYS:
        return 0.0
    span = RECENCY_ZERO_DAYS - RECENCY_FULL_CREDIT_DAYS
    return (RECENCY_ZERO_DAYS - days) / span * 100.0


def classify(score: float) -> HealthStatus:
    if score >= HEALTHY_THRESHOLD:
        return HealthStatus.HEALTHY
    if score >= WATCH_THRESHOLD:
        return HealthStatus.WATCH
    return HealthStatus.AT_RISK


def build_signals(team: Team, as_of: date) -> List[str]:
    """Plain-language reasons a team's score is being held back."""
    signals: List[str] = []
    days = team.days_since_active(as_of)

    if team.cursor_seats_active <= 0:
        signals.append(
            "no active seats across {} engineers".format(team.engineers_count)
        )
    elif team.seat_activation_rate < LOW_ACTIVATION_RATE:
        signals.append(
            "only {:.0%} of engineers have activated a seat ({} of {})".format(
                team.seat_activation_rate,
                team.cursor_seats_active,
                team.engineers_count,
            )
        )

    if team.cursor_seats_active > 0 and team.runs_per_active_seat < LOW_RUNS_PER_SEAT:
        signals.append(
            "shallow usage at {:.1f} agent runs per active seat each week "
            "(target {:.0f})".format(team.runs_per_active_seat, TARGET_RUNS_PER_SEAT)
        )

    if days > STALE_DAYS:
        signals.append("no recorded activity in {} days".format(days))

    if team.avg_pr_cycle_time_hours > PR_CYCLE_TARGET_HOURS:
        signals.append(
            "PR cycle time of {:.1f}h is above the {:.0f}h target".format(
                team.avg_pr_cycle_time_hours, PR_CYCLE_TARGET_HOURS
            )
        )

    return signals


def score_team(team: Team, as_of: date) -> TeamHealth:
    activation = score_activation(team)
    usage = score_usage(team)
    recency = score_recency(team, as_of)
    total = round(
        activation * WEIGHT_ACTIVATION
        + usage * WEIGHT_USAGE
        + recency * WEIGHT_RECENCY,
        SCORE_PRECISION,
    )
    return TeamHealth(
        team=team,
        activation_score=activation,
        usage_score=usage,
        recency_score=recency,
        score=total,
        status=classify(total),
        days_since_active=team.days_since_active(as_of),
        signals=build_signals(team, as_of),
    )


def evaluate(teams: Sequence[Team], as_of: date) -> List[TeamHealth]:
    """Score every team against the same reference date."""
    return [score_team(team, as_of) for team in teams]


# --- Aggregation -------------------------------------------------------------
# Shared by every renderer so the text report and the dashboard can never drift
# apart on their numbers.


@dataclass(frozen=True)
class FleetSummary:
    """Roll-up across a set of scored teams."""

    team_count: int
    engineers: int
    active_seats: int
    weekly_runs: int
    seat_activation_rate: float
    mean_score: float
    status_counts: Dict[HealthStatus, int]


def mean_score(results: Sequence[TeamHealth]) -> float:
    if not results:
        return 0.0
    return sum(item.score for item in results) / len(results)


def summarize(results: Sequence[TeamHealth]) -> FleetSummary:
    engineers = sum(item.team.engineers_count for item in results)
    seats = sum(item.team.cursor_seats_active for item in results)
    counts = {status: 0 for status in HealthStatus}
    for item in results:
        counts[item.status] += 1

    return FleetSummary(
        team_count=len(results),
        engineers=engineers,
        active_seats=seats,
        weekly_runs=sum(item.team.weekly_agent_runs for item in results),
        seat_activation_rate=(seats / engineers if engineers else 0.0),
        mean_score=mean_score(results),
        status_counts=counts,
    )


def median(values: Sequence[float]) -> float:
    """Statistical median. Even-sized samples average the two central values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    if count % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def team_cycle_series(team: Team) -> Tuple[float, ...]:
    """Last up to ``CYCLE_TREND_WEEKS`` of PR cycle hours, oldest first.

    The current snapshot value is always the latest point. If ``pr_cycle_weeks``
    already ends at that value it is treated as the full series; otherwise it is
    treated as prior weeks and the current value is appended.
    """
    current = float(team.avg_pr_cycle_time_hours)
    prior = team.pr_cycle_weeks
    if not prior:
        return (current,)
    if abs(prior[-1] - current) < 1e-9:
        series = prior
    else:
        series = prior + (current,)
    return series[-CYCLE_TREND_WEEKS:]


@dataclass(frozen=True)
class PrCyclePoint:
    """One week of fleet-wide median PR cycle time."""

    week_ending: date
    median_hours: float
    sample_size: int


@dataclass(frozen=True)
class PrCycleSummary:
    """Fleet PR cycle time: current median and the trailing weekly trend."""

    median_hours: float
    target_hours: float
    team_count: int
    above_target: int
    trend: Tuple[PrCyclePoint, ...]

    @property
    def delta_hours(self) -> Optional[float]:
        """Latest median minus the oldest point in the trend, if a trend exists."""
        if len(self.trend) < 2:
            return None
        return self.trend[-1].median_hours - self.trend[0].median_hours


def summarize_pr_cycle(
    results: Sequence[TeamHealth], as_of: date
) -> PrCycleSummary:
    """Median hours from PR opened to merged, plus the last eight weeks."""
    hours = [item.team.avg_pr_cycle_time_hours for item in results]
    series_list = [team_cycle_series(item.team) for item in results]
    depth = min(
        CYCLE_TREND_WEEKS,
        max((len(series) for series in series_list), default=0),
    )

    trend: List[PrCyclePoint] = []
    for offset in range(depth, 0, -1):
        values = [
            series[-offset] for series in series_list if len(series) >= offset
        ]
        trend.append(
            PrCyclePoint(
                week_ending=as_of - timedelta(weeks=offset - 1),
                median_hours=median(values),
                sample_size=len(values),
            )
        )

    return PrCycleSummary(
        median_hours=median(hours) if hours else 0.0,
        target_hours=PR_CYCLE_TARGET_HOURS,
        team_count=len(results),
        above_target=sum(1 for value in hours if value > PR_CYCLE_TARGET_HOURS),
        trend=tuple(trend),
    )


def group_by_org(results: Sequence[TeamHealth]) -> Dict[str, List[TeamHealth]]:
    """Group results by org, orgs ordered by mean score and teams by score."""
    grouped: Dict[str, List[TeamHealth]] = {}
    for result in results:
        grouped.setdefault(result.team.org, []).append(result)

    for teams in grouped.values():
        teams.sort(key=lambda item: item.score, reverse=True)

    ordered_orgs = sorted(
        grouped, key=lambda org: mean_score(grouped[org]), reverse=True
    )
    return {org: grouped[org] for org in ordered_orgs}


def partition_by_status(
    results: Sequence[TeamHealth], status: HealthStatus
) -> List[TeamHealth]:
    """Teams in one band, worst score first."""
    return sorted(
        (item for item in results if item.status is status),
        key=lambda item: item.score,
    )


def filter_by_org(teams: Sequence[Team], org: str) -> List[Team]:
    """Case-insensitive org filter. Raises ``ValueError`` if nothing matches."""
    needle = org.strip().casefold()
    matches = [team for team in teams if team.org.casefold() == needle]
    if not matches:
        available = sorted({team.org for team in teams})
        raise ValueError(
            "no teams in org {!r}. Available orgs: {}".format(org, ", ".join(available))
        )
    return matches


# --- Loading -----------------------------------------------------------------


def _require(record: Dict[str, Any], key: str, where: str) -> Any:
    if key not in record:
        raise ValueError("{}: missing required field '{}'".format(where, key))
    return record[key]


def _parse_pr_cycle_weeks(record: Dict[str, Any], where: str) -> Tuple[float, ...]:
    """Optional trailing weekly PR cycle hours, oldest first."""
    raw = record.get("pr_cycle_weeks")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise ValueError(
            "{}: field 'pr_cycle_weeks' must be a non-empty array of numbers".format(
                where
            )
        )
    weeks: List[float] = []
    for index, item in enumerate(raw):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(
                "{}: field 'pr_cycle_weeks' entry {} must be a number, got {!r}".format(
                    where, index, item
                )
            )
        if item < 0:
            raise ValueError(
                "{}: field 'pr_cycle_weeks' entry {} must not be negative, got {}".format(
                    where, index, item
                )
            )
        weeks.append(float(item))
    return tuple(weeks)


def _parse_team(record: Dict[str, Any], where: str) -> Team:
    if not isinstance(record, dict):
        raise ValueError("{}: expected a JSON object, got {}".format(
            where, type(record).__name__
        ))

    name = _require(record, "team_name", where)
    where = "team '{}'".format(name)

    values: Dict[str, int] = {}
    for key in REQUIRED_INT_FIELDS:
        raw = _require(record, key, where)
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError(
                "{}: field '{}' must be an integer, got {!r}".format(where, key, raw)
            )
        if raw < 0:
            raise ValueError(
                "{}: field '{}' must not be negative, got {}".format(where, key, raw)
            )
        values[key] = raw

    cycle_time = _require(record, "avg_pr_cycle_time_hours", where)
    if isinstance(cycle_time, bool) or not isinstance(cycle_time, (int, float)):
        raise ValueError(
            "{}: field 'avg_pr_cycle_time_hours' must be a number, got {!r}".format(
                where, cycle_time
            )
        )

    raw_date = _require(record, "last_active_date", where)
    try:
        last_active = datetime.strptime(str(raw_date), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(
            "{}: field 'last_active_date' must be YYYY-MM-DD, got {!r}".format(
                where, raw_date
            )
        ) from None

    return Team(
        team_name=str(name),
        org=str(_require(record, "org", where)),
        engineers_count=values["engineers_count"],
        cursor_seats_active=values["cursor_seats_active"],
        weekly_agent_runs=values["weekly_agent_runs"],
        avg_pr_cycle_time_hours=float(cycle_time),
        last_active_date=last_active,
        pr_cycle_weeks=_parse_pr_cycle_weeks(record, where),
    )


def load_teams(path: Path) -> List[Team]:
    """Read and validate the team snapshot file.

    Raises ``ValueError`` with a message naming the offending team or field,
    rather than letting a bare ``KeyError`` escape.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError("{} is not valid JSON: {}".format(path, exc)) from None

    if not isinstance(payload, dict) or "teams" not in payload:
        raise ValueError("{}: expected a JSON object with a 'teams' array".format(path))

    records = payload["teams"]
    if not isinstance(records, list):
        raise ValueError("{}: 'teams' must be an array".format(path))

    return [
        _parse_team(record, "{} entry {}".format(path, index))
        for index, record in enumerate(records)
    ]


# --- Export ------------------------------------------------------------------

AT_RISK_CSV_COLUMNS = (
    "team_name",
    "org",
    "engineers_count",
    "cursor_seats_active",
    "seat_activation_rate",
    "weekly_agent_runs",
    "runs_per_active_seat",
    "avg_pr_cycle_time_hours",
    "last_active_date",
    "days_since_active",
    "activation_score",
    "usage_score",
    "recency_score",
    "score",
    "status",
    "signals",
)

SIGNAL_SEPARATOR = "; "


def export_at_risk_csv(results: Sequence[TeamHealth], path: Path) -> int:
    """Write the at-risk teams to ``path`` as CSV, worst score first.

    Returns the number of data rows written. The header is written even when no
    team is at risk, so a reader never has to special-case an empty export.
    """
    at_risk = partition_by_status(results, HealthStatus.AT_RISK)

    # newline="" is required by the csv module, which writes its own line
    # terminators; without it Windows gets a blank line between every row.
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=AT_RISK_CSV_COLUMNS)
        writer.writeheader()
        for item in at_risk:
            record = item.to_dict()
            record["signals"] = SIGNAL_SEPARATOR.join(record["signals"])
            writer.writerow({key: record[key] for key in AT_RISK_CSV_COLUMNS})

    return len(at_risk)

"""Text rendering for the adoption health report.

This module only formats already-scored results; all scoring lives in
``health.py``.
"""

from __future__ import annotations

from datetime import date
from typing import List, Sequence

from health import (
    HealthStatus,
    TeamHealth,
    group_by_org,
    mean_score,
    partition_by_status,
    summarize,
)

TITLE = "Cursor Adoption Health - Creative Cloud"

TEAM_COLUMN_WIDTH = 26

ROW_FORMAT = (
    "{rank:>3}  {team:<" + str(TEAM_COLUMN_WIDTH) + "} {engineers:>4} {seats:>6} "
    "{activation:>11} {runs:>8} {runs_per_seat:>10} {pr_hours:>7} {score:>6}  "
    "{status:<9}"
)

# Padded first so the rule spans the widest possible row, then stripped for display.
_PADDED_HEADER = ROW_FORMAT.format(
    rank="#",
    team="Team",
    engineers="Eng",
    seats="Seats",
    activation="Activation",
    runs="Runs/wk",
    runs_per_seat="Runs/seat",
    pr_hours="PR hrs",
    score="Score",
    status="Status",
)

HEADER = _PADDED_HEADER.rstrip()
RULE = "-" * len(_PADDED_HEADER)


def _format_row(rank: int, result: TeamHealth) -> str:
    team = result.team
    return ROW_FORMAT.format(
        rank=rank,
        team=_truncate(team.team_name, TEAM_COLUMN_WIDTH),
        engineers=team.engineers_count,
        seats=team.cursor_seats_active,
        activation="{:.0%}".format(team.seat_activation_rate),
        runs="{:,}".format(team.weekly_agent_runs),
        runs_per_seat="{:.1f}".format(team.runs_per_active_seat),
        pr_hours="{:.1f}".format(team.avg_pr_cycle_time_hours),
        score="{:.1f}".format(result.score),
        status=result.status.label,
    ).rstrip()


def _truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 3] + "..."


def render_summary(results: Sequence[TeamHealth], as_of: date) -> List[str]:
    fleet = summarize(results)
    return [
        TITLE,
        RULE,
        "Reference date: {}    Teams: {}    Engineers: {}".format(
            as_of.isoformat(), fleet.team_count, fleet.engineers
        ),
        "Fleet seat activation: {} of {} ({:.0%})    Weekly agent runs: {:,}".format(
            fleet.active_seats,
            fleet.engineers,
            fleet.seat_activation_rate,
            fleet.weekly_runs,
        ),
        "Status mix: {} healthy / {} watch / {} at-risk".format(
            fleet.status_counts[HealthStatus.HEALTHY],
            fleet.status_counts[HealthStatus.WATCH],
            fleet.status_counts[HealthStatus.AT_RISK],
        ),
    ]


def render_org_sections(results: Sequence[TeamHealth]) -> List[str]:
    lines: List[str] = []
    for org, teams in group_by_org(results).items():
        lines.extend(
            [
                "",
                "{}  (mean score {:.1f})".format(org, mean_score(teams)),
                HEADER,
                RULE,
            ]
        )
        for rank, result in enumerate(teams, start=1):
            lines.append(_format_row(rank, result))
    return lines


def render_attention(results: Sequence[TeamHealth]) -> List[str]:
    """Detail every at-risk team, then list watch teams for follow-up."""
    at_risk = partition_by_status(results, HealthStatus.AT_RISK)
    watch = partition_by_status(results, HealthStatus.WATCH)

    lines: List[str] = ["", "NEEDS ATTENTION", RULE]

    if not at_risk and not watch:
        lines.append("No teams below the healthy threshold. Nothing to escalate.")
        return lines

    if not at_risk:
        lines.extend(["No at-risk teams.", ""])

    for result in at_risk:
        lines.append(
            "{} - {} (score {:.1f}, last active {})".format(
                result.team.org,
                result.team.team_name,
                result.score,
                result.team.last_active_date.isoformat(),
            )
        )
        for signal in result.signals:
            lines.append("    - {}".format(signal))
        lines.append("")

    if watch:
        lines.append("Watch list:")
        for result in watch:
            lines.append(
                "    {} - {} (score {:.1f})".format(
                    result.team.org, result.team.team_name, result.score
                )
            )

    return lines


def render_report(
    results: Sequence[TeamHealth], as_of: date, at_risk_only: bool = False
) -> str:
    if not results:
        return "No teams matched the current filters."

    lines = render_summary(results, as_of)
    if not at_risk_only:
        lines.extend(render_org_sections(results))
    lines.extend(render_attention(results))
    return "\n".join(lines).rstrip() + "\n"

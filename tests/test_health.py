"""Unit tests for the adoption health scoring model.

Run from the repository root:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import health  # noqa: E402
from health import (  # noqa: E402
    HealthStatus,
    Team,
    classify,
    evaluate,
    load_teams,
    median,
    score_activation,
    score_recency,
    score_team,
    score_usage,
    summarize_pr_cycle,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DATA = REPO_ROOT / "data" / "teams.json"
AS_OF = date(2026, 7, 28)


def make_team(**overrides) -> Team:
    defaults = dict(
        team_name="Test Team",
        org="Photoshop",
        engineers_count=10,
        cursor_seats_active=9,
        weekly_agent_runs=250,
        avg_pr_cycle_time_hours=20.0,
        last_active_date=AS_OF,
    )
    defaults.update(overrides)
    return Team(**defaults)


class TestDerivedMetrics(unittest.TestCase):
    def test_zero_active_seats_does_not_divide_by_zero(self):
        team = make_team(cursor_seats_active=0, weekly_agent_runs=0)
        self.assertEqual(team.runs_per_active_seat, 0.0)
        self.assertEqual(score_usage(team), 0.0)

    def test_zero_engineers_does_not_divide_by_zero(self):
        team = make_team(engineers_count=0, cursor_seats_active=0)
        self.assertEqual(team.seat_activation_rate, 0.0)
        self.assertEqual(score_activation(team), 0.0)

    def test_activation_rate_caps_at_one(self):
        team = make_team(engineers_count=8, cursor_seats_active=10)
        self.assertEqual(team.seat_activation_rate, 1.0)

    def test_future_last_active_date_clamps_to_zero_days(self):
        team = make_team(last_active_date=date(2026, 8, 5))
        self.assertEqual(team.days_since_active(AS_OF), 0)


class TestComponentScores(unittest.TestCase):
    def test_activation_at_target_earns_full_credit(self):
        team = make_team(engineers_count=100, cursor_seats_active=85)
        self.assertAlmostEqual(score_activation(team), 100.0)

    def test_activation_above_target_is_clamped(self):
        team = make_team(engineers_count=10, cursor_seats_active=10)
        self.assertAlmostEqual(score_activation(team), 100.0)

    def test_activation_scales_below_target(self):
        team = make_team(engineers_count=100, cursor_seats_active=17)
        self.assertAlmostEqual(score_activation(team), 20.0)

    def test_usage_above_target_is_clamped(self):
        team = make_team(cursor_seats_active=10, weekly_agent_runs=1000)
        self.assertAlmostEqual(score_usage(team), 100.0)

    def test_usage_scales_below_target(self):
        team = make_team(cursor_seats_active=10, weekly_agent_runs=50)
        self.assertAlmostEqual(score_usage(team), 20.0)

    def test_recency_full_credit_inside_grace_window(self):
        for days in (0, 1, 2):
            team = make_team(last_active_date=AS_OF - timedelta(days=days))
            self.assertAlmostEqual(score_recency(team, AS_OF), 100.0)

    def test_recency_is_zero_at_and_beyond_cutoff(self):
        for days in (21, 30, 400):
            team = make_team(last_active_date=AS_OF - timedelta(days=days))
            self.assertEqual(score_recency(team, AS_OF), 0.0)

    def test_recency_decays_linearly_between_bounds(self):
        team = make_team(last_active_date=date(2026, 7, 21))
        self.assertAlmostEqual(score_recency(team, AS_OF), 14 / 19 * 100.0)


class TestClassification(unittest.TestCase):
    def test_band_boundaries(self):
        cases = [
            (100.0, HealthStatus.HEALTHY),
            (70.0, HealthStatus.HEALTHY),
            (69.9, HealthStatus.WATCH),
            (45.0, HealthStatus.WATCH),
            (44.9, HealthStatus.AT_RISK),
            (0.0, HealthStatus.AT_RISK),
        ]
        for score, expected in cases:
            self.assertIs(classify(score), expected, "score {}".format(score))

    def test_status_label_is_ascii_tag(self):
        self.assertEqual(HealthStatus.AT_RISK.label, "[AT RISK]")
        self.assertEqual(HealthStatus.HEALTHY.label, "[HEALTHY]")


class TestScoreTeam(unittest.TestCase):
    def test_weights_sum_to_one(self):
        total = (
            health.WEIGHT_ACTIVATION + health.WEIGHT_USAGE + health.WEIGHT_RECENCY
        )
        self.assertAlmostEqual(total, 1.0)

    def test_known_end_to_end_score(self):
        # Camera Raw from the sample data: 5 of 12 seats, 48 runs, 7 days stale.
        team = make_team(
            engineers_count=12,
            cursor_seats_active=5,
            weekly_agent_runs=48,
            avg_pr_cycle_time_hours=34.2,
            last_active_date=date(2026, 7, 21),
        )
        result = score_team(team, AS_OF)
        self.assertAlmostEqual(result.activation_score, 49.0196, places=3)
        self.assertAlmostEqual(result.usage_score, 38.4, places=3)
        self.assertAlmostEqual(result.recency_score, 73.6842, places=3)
        self.assertEqual(result.score, 51.5)
        self.assertIs(result.status, HealthStatus.WATCH)

    def test_status_never_contradicts_the_reported_score(self):
        for seats in range(0, 13):
            for runs in (0, 48, 200, 640):
                for stale in (0, 7, 14, 25):
                    team = make_team(
                        engineers_count=12,
                        cursor_seats_active=seats,
                        weekly_agent_runs=runs,
                        last_active_date=AS_OF - timedelta(days=stale),
                    )
                    result = score_team(team, AS_OF)
                    self.assertEqual(
                        result.score,
                        round(result.score, health.SCORE_PRECISION),
                        "score not at display precision",
                    )
                    self.assertIs(
                        classify(result.score),
                        result.status,
                        "status disagrees with score {}".format(result.score),
                    )

    def test_floor_is_zero_for_a_never_onboarded_team(self):
        team = make_team(
            cursor_seats_active=0,
            weekly_agent_runs=0,
            last_active_date=date(2026, 1, 1),
        )
        result = score_team(team, AS_OF)
        self.assertEqual(result.score, 0.0)
        self.assertIs(result.status, HealthStatus.AT_RISK)

    def test_healthy_team_reports_no_signals(self):
        team = make_team(
            engineers_count=24,
            cursor_seats_active=22,
            weekly_agent_runs=640,
            avg_pr_cycle_time_hours=18.4,
        )
        self.assertEqual(score_team(team, AS_OF).signals, [])

    def test_struggling_team_reports_every_relevant_signal(self):
        team = make_team(
            engineers_count=8,
            cursor_seats_active=1,
            weekly_agent_runs=3,
            avg_pr_cycle_time_hours=46.2,
            last_active_date=date(2026, 6, 30),
        )
        signals = score_team(team, AS_OF).signals
        self.assertEqual(len(signals), 4)
        self.assertIn("activated a seat", signals[0])
        self.assertIn("shallow usage", signals[1])
        self.assertIn("28 days", signals[2])
        self.assertIn("PR cycle time", signals[3])

    def test_no_seats_signal_replaces_low_activation_signal(self):
        team = make_team(cursor_seats_active=0, weekly_agent_runs=0)
        signals = score_team(team, AS_OF).signals
        self.assertEqual(signals, ["no active seats across 10 engineers"])

    def test_to_dict_is_json_serializable(self):
        result = score_team(make_team(), AS_OF)
        payload = json.loads(json.dumps(result.to_dict()))
        self.assertEqual(payload["team_name"], "Test Team")
        self.assertEqual(payload["status"], "healthy")


class TestLoadTeams(unittest.TestCase):
    def test_loads_sample_data(self):
        teams = load_teams(SAMPLE_DATA)
        self.assertEqual(len(teams), 12)
        self.assertEqual(
            sorted({team.org for team in teams}),
            ["Acrobat", "Illustrator", "Photoshop", "Premiere Pro"],
        )
        self.assertTrue(all(team.engineers_count > 0 for team in teams))

    def test_sample_data_covers_every_health_band(self):
        results = evaluate(load_teams(SAMPLE_DATA), AS_OF)
        self.assertEqual({item.status for item in results}, set(HealthStatus))

    def _load_payload(self, payload):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        try:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle)
            handle.close()
            return load_teams(Path(handle.name))
        finally:
            os.unlink(handle.name)

    def test_missing_field_names_the_team(self):
        record = {"team_name": "Broken", "org": "Photoshop"}
        with self.assertRaises(ValueError) as ctx:
            self._load_payload({"teams": [record]})
        self.assertIn("Broken", str(ctx.exception))
        self.assertIn("engineers_count", str(ctx.exception))

    def test_negative_count_is_rejected(self):
        record = {
            "team_name": "Broken",
            "org": "Photoshop",
            "engineers_count": -1,
            "cursor_seats_active": 0,
            "weekly_agent_runs": 0,
            "avg_pr_cycle_time_hours": 20.0,
            "last_active_date": "2026-07-28",
        }
        with self.assertRaises(ValueError) as ctx:
            self._load_payload({"teams": [record]})
        self.assertIn("must not be negative", str(ctx.exception))

    def test_malformed_date_is_rejected(self):
        record = {
            "team_name": "Broken",
            "org": "Photoshop",
            "engineers_count": 4,
            "cursor_seats_active": 2,
            "weekly_agent_runs": 10,
            "avg_pr_cycle_time_hours": 20.0,
            "last_active_date": "28-07-2026",
        }
        with self.assertRaises(ValueError) as ctx:
            self._load_payload({"teams": [record]})
        self.assertIn("YYYY-MM-DD", str(ctx.exception))

    def test_missing_teams_key_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self._load_payload({"data": []})
        self.assertIn("'teams'", str(ctx.exception))

    def test_invalid_json_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self._load_payload("{not json")
        self.assertIn("not valid JSON", str(ctx.exception))

    def test_sample_pr_cycle_weeks_end_at_the_current_average(self):
        for team in load_teams(SAMPLE_DATA):
            self.assertEqual(len(team.pr_cycle_weeks), 8, team.team_name)
            self.assertAlmostEqual(
                team.pr_cycle_weeks[-1],
                team.avg_pr_cycle_time_hours,
                msg=team.team_name,
            )

    def test_pr_cycle_weeks_must_be_numbers(self):
        record = {
            "team_name": "Broken",
            "org": "Photoshop",
            "engineers_count": 4,
            "cursor_seats_active": 2,
            "weekly_agent_runs": 10,
            "avg_pr_cycle_time_hours": 20.0,
            "pr_cycle_weeks": [20, "slow"],
            "last_active_date": "2026-07-28",
        }
        with self.assertRaises(ValueError) as ctx:
            self._load_payload({"teams": [record]})
        self.assertIn("pr_cycle_weeks", str(ctx.exception))


class TestPrCycleSummary(unittest.TestCase):
    def test_median_odd_even_and_empty(self):
        self.assertEqual(median([]), 0.0)
        self.assertEqual(median([3.0]), 3.0)
        self.assertEqual(median([1.0, 3.0, 2.0]), 2.0)
        self.assertEqual(median([1.0, 2.0, 3.0, 4.0]), 2.5)

    def test_sample_fleet_median_and_eight_week_trend(self):
        results = evaluate(load_teams(SAMPLE_DATA), AS_OF)
        summary = summarize_pr_cycle(results, AS_OF)
        self.assertAlmostEqual(summary.median_hours, 25.6)
        self.assertEqual(summary.target_hours, 24.0)
        self.assertEqual(summary.team_count, 12)
        self.assertEqual(summary.above_target, 6)
        self.assertEqual(len(summary.trend), 8)
        self.assertEqual(summary.trend[0].week_ending, date(2026, 6, 9))
        self.assertEqual(summary.trend[-1].week_ending, AS_OF)
        self.assertAlmostEqual(summary.trend[-1].median_hours, summary.median_hours)
        self.assertAlmostEqual(summary.trend[0].median_hours, 28.3)
        self.assertLess(summary.delta_hours, 0)

    def test_org_subset_uses_that_orgs_median(self):
        photoshop = [
            item
            for item in evaluate(load_teams(SAMPLE_DATA), AS_OF)
            if item.team.org == "Photoshop"
        ]
        summary = summarize_pr_cycle(photoshop, AS_OF)
        self.assertEqual(summary.team_count, 3)
        self.assertAlmostEqual(summary.median_hours, 21.5)

    def test_missing_history_is_a_single_current_point(self):
        team = make_team(avg_pr_cycle_time_hours=19.0)
        summary = summarize_pr_cycle([score_team(team, AS_OF)], AS_OF)
        self.assertAlmostEqual(summary.median_hours, 19.0)
        self.assertEqual(len(summary.trend), 1)
        self.assertIsNone(summary.delta_hours)


if __name__ == "__main__":
    unittest.main()

# Creative Cloud Deployment Toolkit

An internal tool for the platform team tracking Cursor adoption across Creative
Cloud engineering teams. It scores each team's adoption health from 0 to 100,
ranks teams within their org, and surfaces the teams that need a nudge before a
rollout stalls out. Results are available as a terminal report, a web dashboard,
or JSON.

The point is to answer two questions in one command: which teams have actually
adopted Cursor, and which teams have seats we paid for that nobody is using.

## Requirements

Python 3.8 or newer. No third-party dependencies and no install step.

## Usage

```bash
python3 main.py                          # full ranked report, grouped by org
python3 main.py --serve                  # web dashboard on http://127.0.0.1:8000
python3 main.py --org Photoshop          # one org only (case-insensitive)
python3 main.py --at-risk-only           # skip the tables, just the escalations
python3 main.py --as-of 2026-07-28       # pin the recency reference date
python3 main.py --json                   # machine-readable output
python3 main.py --data path/to/snap.json # score a different snapshot
```

The command exits with status `1` when at least one team is at-risk and `0`
otherwise, so it can be wired directly into a scheduled job or alert. Bad input
(missing file, unknown org, malformed record) exits `2` with a message on stderr.

## Dashboard

```bash
python3 main.py --serve                      # 127.0.0.1:8000
python3 main.py --serve --port 9000          # different port
python3 main.py --serve --host 0.0.0.0       # reachable from your network
python3 main.py --serve --org Acrobat        # scope the dashboard to one org
```

The dashboard shows fleet KPI cards, a PR cycle time panel (median hours from
opened to merged, with an 8-week trend), a "needs attention" panel detailing
every at-risk team and its signals, and per-org sections with a card per team
carrying the total score, a breakdown bar for each of the three components, and
the underlying metrics.

It is served by the standard library's `http.server`, and the page is a single
self-contained document: styles are inlined and there are no external scripts,
fonts, or images, so it renders identically offline. Visual elements are plain
CSS bars and an inline SVG trend line rather than a charting library.

| Route | Response |
| --- | --- |
| `/` | the dashboard page |
| `/api/teams` | the same scored results as JSON, ranked by score |
| `/healthz` | `ok`, for liveness checks |

The snapshot is re-read on every request, so editing `data/teams.json` and
refreshing the page shows the new numbers without a restart. A malformed
snapshot renders an error page naming the offending team and field rather than a
blank 500.

Binding defaults to `127.0.0.1` so the dashboard is not exposed off-box by
accident. There is no authentication, so put it behind something before serving
it on a shared interface.

## Scoring model

Each team gets three component scores from 0 to 100, which are combined into a
weighted total. All three are clamped, so a single outlier metric cannot push a
team's score past 100.

| Component | Weight | Full credit at | Notes |
| --- | --- | --- | --- |
| Seat activation rate | 40% | 85% of engineers on an active seat | Below 100% on purpose; some engineers are on leave or not writing code |
| Agent usage depth | 35% | 25 weekly agent runs per active seat | Measured per active seat, so a small team that uses Cursor hard is not penalized |
| Recency | 25% | activity within the last 2 days | Decays linearly to 0 at 21 days stale |

The total is then banded:

- **healthy** — score of 70 or above
- **watch** — score from 45 to 69
- **at-risk** — score below 45

The total is rounded to one decimal place before it is banded, which is the same
precision every renderer displays, so a team's status can never contradict the
score shown next to it.

`avg_pr_cycle_time_hours` is reported as context and can appear as a signal when
it exceeds the 24 hour target, but it is deliberately not part of the score. It
is an outcome measure that many things besides Cursor adoption influence.

Every weight and threshold is a module-level constant at the top of
[health.py](health.py), so retuning the model is a one-line change.

### Signals

Alongside the score, each team gets a list of plain-language signals explaining
what is dragging it down (low activation, shallow usage, staleness, slow PR
cycle). The report prints these under each at-risk team so the reader knows what
to actually do, rather than just seeing a low number.

## Data

[data/teams.json](data/teams.json) holds a snapshot of 12 teams across four
orgs. It is synthetic sample data, not a real export.

```json
{
  "teams": [
    {
      "team_name": "Core Imaging Pipeline",
      "org": "Photoshop",
      "engineers_count": 24,
      "cursor_seats_active": 22,
      "weekly_agent_runs": 640,
      "avg_pr_cycle_time_hours": 18.4,
      "last_active_date": "2026-07-28"
    }
  ]
}
```

All seven fields are required on every record. `last_active_date` must be
`YYYY-MM-DD`; the three count fields must be non-negative integers. A malformed
record raises an error naming the offending team and field.

`pr_cycle_weeks` is optional: an oldest-first array of weekly PR cycle hours
used by the dashboard trend. When present, the last value should match
`avg_pr_cycle_time_hours`. The current median is always taken from
`avg_pr_cycle_time_hours` across the teams in view.

Because `last_active_date` values in the sample file are fixed, the recency
component will drift as real time passes and more teams will drift into
at-risk. Pass `--as-of 2026-07-28` to reproduce the output below.

## Example output

```
Cursor Adoption Health - Creative Cloud
-----------------------------------------------------------------------------------------------------
Reference date: 2026-07-28    Teams: 12    Engineers: 186
Fleet seat activation: 127 of 186 (68%)    Weekly agent runs: 2,876
Status mix: 7 healthy / 3 watch / 2 at-risk

Photoshop  (mean score 82.2)
  #  Team                        Eng  Seats  Activation  Runs/wk  Runs/seat  PR hrs  Score  Status
-----------------------------------------------------------------------------------------------------
  1  Core Imaging Pipeline        24     22         92%      640       29.1    18.4  100.0  [HEALTHY]
  2  Neural Filters               16     13         81%      295       22.7    21.5   95.0  [HEALTHY]
  3  Camera Raw                   12      5         42%       48        9.6    34.2   51.5  [WATCH]

...

NEEDS ATTENTION
-----------------------------------------------------------------------------------------------------
Premiere Pro - Motion Graphics Templates (score 10.1, last active 2026-06-30)
    - only 12% of engineers have activated a seat (1 of 8)
    - shallow usage at 3.0 agent runs per active seat each week (target 25)
    - no recorded activity in 28 days
    - PR cycle time of 46.2h is above the 24h target
```

## Layout

| Path | Role |
| --- | --- |
| [health.py](health.py) | Data model, loading and validation, scoring math, and aggregation (grouping, ranking, fleet roll-up). No rendering. |
| [report.py](report.py) | Text rendering for the terminal. No scoring. |
| [dashboard.py](dashboard.py) | HTML rendering and the `http.server` handler. No scoring. |
| [main.py](main.py) | CLI argument parsing and wiring. |
| [data/teams.json](data/teams.json) | Sample team snapshot. |
| [tests/](tests) | Unit tests for the scoring edges and the dashboard. |

Both renderers read the same scored `TeamHealth` objects and the same
aggregation helpers in `health.py`, so the terminal report and the dashboard
cannot drift apart on their numbers.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The recency tests inject a fixed reference date rather than reading the clock,
so the suite does not rot as the sample data ages.

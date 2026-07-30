---
name: generate-report
description: Generate a written Cursor adoption report for Creative Cloud engineering teams by running the toolkit's health scoring over every team, grouping results by org, and listing the lowest-risk teams first. Use when the user asks for an adoption report, a health report, health scoring across teams, an org rollup of Cursor adoption, or a summary of which teams need attention.
---

# Generate Adoption Report

Produces a markdown adoption report at `reports/adoption-<reference-date>.md` from the
scored output of this repository's CLI.

## Core rule

All scoring, grouping, and ranking already exist in `health.py`. **Never recompute a
score, a mean, or a status band by hand, and never re-implement the scoring model in a
new script.** Run the CLI and transcribe its numbers. If a number is not in the CLI
output, it does not belong in the report.

## Workflow

```
Task Progress:
- [ ] Step 1: Pick the reference date
- [ ] Step 2: Run the text report
- [ ] Step 3: Run the JSON export
- [ ] Step 4: Write reports/adoption-<date>.md
- [ ] Step 5: Verify the report against the CLI output
```

### Step 1: Pick the reference date

Recency is scored relative to a reference date, so the same snapshot yields different
scores on different days.

- If the user names a date, use it.
- Otherwise read `snapshot_date` from the data file (`data/teams.json` by default) and
  use that. Recency should be measured from when the snapshot was taken, not from when
  the report happens to be generated.
- If the data file has no `snapshot_date`, omit `--as-of` and let it default to today.

State the reference date in the report.

### Step 2: Run the text report

```bash
python3 main.py --as-of 2026-07-28
```

This is the source of truth for ordering. It already groups by org and ranks correctly
(see "Ordering" below).

**Exit code 1 is expected and is not a failure.** The CLI exits `1` whenever at least
one team is at-risk, so a scheduled job can alert on it. Only exit code `2` means
something went wrong (missing file, unknown org, malformed record), and its message on
stderr names the offending team and field.

Pass through any scoping the user asked for:

| Flag | Use when |
| --- | --- |
| `--org NAME` | The user wants a single org, e.g. `--org Photoshop` (case-insensitive) |
| `--data PATH` | The user points at a different snapshot |
| `--at-risk-only` | The user wants only the escalations, no per-org tables |

### Step 3: Run the JSON export

```bash
python3 main.py --as-of 2026-07-28 --json
```

Use this for exact per-team values: component scores (`activation_score`,
`usage_score`, `recency_score`), `days_since_active`, and the `signals` list. The JSON
is a flat list ranked by score, so take grouping and ordering from Step 2, not from
here.

### Step 4: Write the report

Create `reports/` if it does not exist, then write
`reports/adoption-<reference-date>.md` using the template below. When the report is
scoped to one org, name the file `reports/adoption-<org>-<reference-date>.md`.

### Step 5: Verify

Re-read the file you wrote and check every number against the CLI output: fleet totals,
each team's score, each status band, and the at-risk signals. Fix any mismatch before
telling the user the report is ready.

## Ordering

The report lists low-risk items first, which is what the CLI already produces:

- **Orgs** are ordered by mean score, highest first, so the healthiest org leads.
- **Teams within an org** are ordered by score, highest first, so healthy teams appear
  before watch teams and watch teams before at-risk teams.
- **The "Needs attention" section inverts this**, listing the worst score first, because
  its purpose is to put the most urgent escalation at the top.

Preserve all three orderings exactly as the CLI emits them.

## Report template

```markdown
# Cursor Adoption Health — Creative Cloud

**Reference date:** 2026-07-28
**Teams:** 12 · **Engineers:** 186
**Seat activation:** 127 of 186 (68%)
**Weekly agent runs:** 2,876
**Status mix:** 7 healthy · 3 watch · 2 at-risk

## Summary

[Two or three sentences: where adoption stands overall, which org leads, which org
lags, and the single most urgent escalation. Written for a reader who will not scroll
past this section.]

## Photoshop — mean score 82.2

| # | Team | Eng | Seats | Activation | Runs/wk | Runs/seat | PR hrs | Score | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Core Imaging Pipeline | 24 | 22 | 92% | 640 | 29.1 | 18.4 | 100.0 | healthy |
| 2 | Neural Filters | 16 | 13 | 81% | 295 | 22.7 | 21.5 | 95.0 | healthy |
| 3 | Camera Raw | 12 | 5 | 42% | 48 | 9.6 | 34.2 | 51.5 | watch |

[Repeat one section per org, orgs ordered by mean score descending.]

## Needs attention

Worst score first.

### Motion Graphics Templates (Premiere Pro) — 10.1, at-risk

Last active 2026-06-30 (28 days ago).

- Only 12% of engineers have activated a seat (1 of 8)
- Shallow usage at 3.0 agent runs per active seat each week (target 25)
- No recorded activity in 28 days
- PR cycle time of 46.2h is above the 24h target

[Repeat per at-risk team.]

### Watch list

| Team | Org | Score |
| --- | --- | --- |
| E-Signature Platform | Acrobat | 47.8 |
| Camera Raw | Photoshop | 51.5 |
| Audio Engineering | Premiere Pro | 51.8 |

## Method

Scores come from `health.py`: seat activation (40%, full credit at 85% of engineers on
a seat), agent usage depth (35%, full credit at 25 weekly runs per active seat), and
recency (25%, full credit within 2 days, decaying to zero at 21 days). Bands: healthy
at 70 or above, watch from 45 to 69, at-risk below 45. `avg_pr_cycle_time_hours` is
reported as context and can raise a signal above the 24h target, but is deliberately
not part of the score.

Generated from `<data path>` with `python3 main.py --as-of <date>`.
```

## Writing the summary

The tables carry the numbers, so the summary should carry the judgment. Name the teams
and orgs directly rather than describing them in the abstract, and lead with the thing
the reader would act on.

**Good:** "Adoption is healthy in Photoshop and Acrobat, both averaging above 77, but
Premiere Pro trails at 50.7 on the strength of a single team. Motion Graphics Templates
has one activated seat across eight engineers and has not recorded activity in 28 days,
which is the escalation worth making this week."

**Avoid:** "Overall adoption shows a mixed picture with some teams performing well and
others needing improvement. Several teams have low activation rates."

Do not editorialize past the data. The signals in the JSON explain what is dragging a
score down; they do not explain why, and the report should not guess at causes the
snapshot cannot support.

## Edge cases

| Situation | Handling |
| --- | --- |
| No at-risk teams | Keep the "Needs attention" heading and state that no team is below the healthy threshold. Do not delete the section. |
| `--org` matches nothing | The CLI exits `2` and lists the available orgs. Show the user that list and ask which they meant rather than guessing. |
| A single-org report | Skip the org comparison in the summary; there is nothing to rank against. |
| Sample data has aged | Scores drift as `last_active_date` values fall further behind today. If the reference date is far from `snapshot_date`, say so in the summary so nobody reads decayed recency as a real regression. |

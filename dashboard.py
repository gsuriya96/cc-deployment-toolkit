"""Web dashboard for the adoption health report.

Renders the same scored results as ``report.py`` into a self-contained HTML page
and serves it from the standard library, so there is nothing to install and no
external asset to fetch at render time.
"""

from __future__ import annotations

import html
import json
from datetime import date, datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

import health
from health import (
    HealthStatus,
    TeamHealth,
    evaluate,
    filter_by_org,
    group_by_org,
    load_teams,
    mean_score,
    partition_by_status,
    summarize,
)

PAGE_TITLE = "Cursor Adoption Health"
SUBTITLE = "Creative Cloud engineering teams"

THEME_COOKIE = "theme"
THEME_DARK = "dark"
THEME_LIGHT = "light"
DEFAULT_THEME = THEME_DARK
THEME_COOKIE_MAX_AGE = 365 * 24 * 60 * 60


def parse_theme(value: Optional[str]) -> str:
    """Return ``dark`` or ``light``; unknown values fall back to the default."""
    if value is None:
        return DEFAULT_THEME
    normalized = value.strip().lower()
    if normalized in (THEME_LIGHT, "light-mode", "off", "0", "false"):
        return THEME_LIGHT
    if normalized in (THEME_DARK, "dark-mode", "on", "1", "true"):
        return THEME_DARK
    return DEFAULT_THEME


def theme_from_cookie_header(header: Optional[str]) -> str:
    """Read the theme preference out of a Cookie header."""
    if not header:
        return DEFAULT_THEME
    cookie = SimpleCookie()
    try:
        cookie.load(header)
    except (CookieError, ValueError):
        return DEFAULT_THEME
    if THEME_COOKIE not in cookie:
        return DEFAULT_THEME
    return parse_theme(cookie[THEME_COOKIE].value)


def theme_cookie_header(theme: str) -> str:
    """Build a Set-Cookie value that persists the theme for a year."""
    cookie = SimpleCookie()
    cookie[THEME_COOKIE] = parse_theme(theme)
    morsel = cookie[THEME_COOKIE]
    morsel["path"] = "/"
    morsel["max-age"] = str(THEME_COOKIE_MAX_AGE)
    morsel["samesite"] = "Lax"
    return morsel.OutputString()


def theme_from_form(fields: Mapping[str, Sequence[str]]) -> str:
    """Checkbox is present when dark mode is on; absent means light."""
    values = fields.get("dark_mode") or []
    if not values:
        return THEME_LIGHT
    return parse_theme(values[0])


# Kept out of any ``.format`` call so the CSS braces need no escaping.
CSS = """
:root,
html.theme-dark {
  --bg: #0d1117;
  --panel: #161b22;
  --panel-2: #1c2129;
  --border: #30363d;
  --text: #e6edf3;
  --muted: #8b949e;
  --accent: #58a6ff;
  --healthy: #3fb950;
  --watch: #d29922;
  --at-risk: #f85149;
  --bar-track: rgba(255, 255, 255, 0.08);
  color-scheme: dark;
}
html.theme-light {
  --bg: #ffffff;
  --panel: #f6f8fa;
  --panel-2: #ffffff;
  --border: #d0d7de;
  --text: #1f2328;
  --muted: #656d76;
  --accent: #0969da;
  --healthy: #1a7f37;
  --watch: #9a6700;
  --at-risk: #cf222e;
  --bar-track: rgba(31, 35, 40, 0.12);
  color-scheme: light;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
        Helvetica, Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.wrap { max-width: 1200px; margin: 0 auto; padding: 36px 24px 72px; }
a { color: var(--accent); }

h1 { font-size: 22px; font-weight: 600; margin: 0 0 4px; letter-spacing: -0.01em; }
.sub { color: var(--muted); font-size: 13px; }
.sub b { color: var(--text); font-weight: 600; }

.kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin: 26px 0 28px;
}
.kpi {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}
.kpi .label {
  color: var(--muted);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
}
.kpi .value {
  font-size: 25px;
  font-weight: 600;
  margin-top: 6px;
  font-variant-numeric: tabular-nums;
}
.kpi .foot { color: var(--muted); font-size: 12px; margin-top: 4px; }

header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.nav { display: flex; align-items: center; gap: 8px; padding-top: 2px; }
.nav a {
  display: inline-block;
  padding: 8px 14px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
  color: var(--text);
  text-decoration: none;
  font-size: 13px;
  font-weight: 600;
}
.nav a.nav-settings {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.nav a[aria-current="page"] {
  background: var(--panel-2);
  color: var(--text);
}

.settings-form { display: grid; gap: 14px; max-width: 420px; }
.toggle {
  display: flex;
  align-items: center;
  gap: 12px;
  font-weight: 600;
  cursor: pointer;
  width: fit-content;
}
.toggle input[type="checkbox"] {
  appearance: none;
  -webkit-appearance: none;
  width: 44px;
  height: 24px;
  margin: 0;
  border-radius: 999px;
  background: var(--border);
  position: relative;
  cursor: pointer;
  flex-shrink: 0;
}
.toggle input[type="checkbox"]::after {
  content: "";
  position: absolute;
  top: 3px;
  left: 3px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
}
.toggle input[type="checkbox"]:checked {
  background: var(--accent);
}
.toggle input[type="checkbox"]:checked::after {
  left: 23px;
}
.settings-form button {
  justify-self: start;
  background: var(--accent);
  color: #fff;
  border: 0;
  border-radius: 8px;
  padding: 8px 14px;
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
}

.bar { background: var(--bar-track); border-radius: 999px; height: 8px; overflow: hidden; }
.bar > i { display: block; height: 100%; border-radius: 999px; background: var(--accent); }
.bar.sm { height: 5px; }
.kpi .bar { margin-top: 10px; }

.mix { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 10px; }

.pill {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 999px;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  white-space: nowrap;
}
.pill.healthy { background: rgba(63, 185, 80, 0.16); color: var(--healthy); }
.pill.watch { background: rgba(210, 153, 34, 0.16); color: var(--watch); }
.pill.at-risk { background: rgba(248, 81, 73, 0.16); color: var(--at-risk); }

.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 18px 20px;
  margin-bottom: 28px;
}
.panel.alert { border-color: rgba(248, 81, 73, 0.45); }
.panel h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 0.07em;
            color: var(--muted); margin: 0 0 14px; font-weight: 600; }

.alert-row { border-top: 1px solid var(--border); padding: 14px 0 4px; }
.alert-row:first-of-type { border-top: 0; padding-top: 0; }
.alert-head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.alert-head .name { font-weight: 600; }
.alert-head .org { color: var(--muted); font-size: 12px; }
.alert-head .score { margin-left: auto; font-variant-numeric: tabular-nums;
                     font-weight: 600; color: var(--at-risk); }
ul.signals { margin: 8px 0 0; padding-left: 18px; color: var(--muted); font-size: 13px; }
ul.signals li { margin: 3px 0; }

.org { margin-bottom: 30px; }
.org-head { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
.org-head h2 { font-size: 16px; font-weight: 600; margin: 0; }
.org-head .mean { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }

.teams { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 14px; }
.card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  border-radius: 10px;
  padding: 15px 16px;
}
.card.healthy { border-left-color: var(--healthy); }
.card.watch { border-left-color: var(--watch); }
.card.at-risk { border-left-color: var(--at-risk); }
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 4px; }
.card-head .name { font-weight: 600; font-size: 15px; }
.card-head .pill { margin-left: auto; }
.score-line { display: flex; align-items: baseline; gap: 8px; margin: 10px 0 6px; }
.score-line .big { font-size: 26px; font-weight: 600; font-variant-numeric: tabular-nums; }
.score-line .of { color: var(--muted); font-size: 12px; }
.card.healthy .bar > i { background: var(--healthy); }
.card.watch .bar > i { background: var(--watch); }
.card.at-risk .bar > i { background: var(--at-risk); }

.components { margin: 14px 0 12px; display: grid; gap: 7px; }
.component { display: grid; grid-template-columns: 84px 1fr 34px; align-items: center; gap: 10px; }
.component .clabel { color: var(--muted); font-size: 12px; }
.component .cval { text-align: right; font-size: 12px; font-variant-numeric: tabular-nums;
                   color: var(--muted); }

.metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px 16px;
  border-top: 1px solid var(--border);
  padding-top: 12px;
}
.metric { display: flex; justify-content: space-between; gap: 8px; font-size: 13px; }
.metric span { color: var(--muted); }
.metric b { font-weight: 600; font-variant-numeric: tabular-nums; }
.card ul.signals { border-top: 1px solid var(--border); padding-top: 10px; margin-top: 12px;
                   padding-left: 18px; }

.empty { color: var(--muted); }
footer { color: var(--muted); font-size: 12px; border-top: 1px solid var(--border);
         padding-top: 16px; margin-top: 8px; }
footer code { color: var(--text); }
@media (max-width: 560px) {
  .teams { grid-template-columns: 1fr; }
  .wrap { padding: 24px 16px 48px; }
}
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _nav(current_path: str) -> str:
    items = (("/", "Dashboard", ""), ("/settings", "Settings", " nav-settings"))
    links = []
    for href, label, extra_class in items:
        current = ' aria-current="page"' if href == current_path else ""
        links.append(
            '<a class="nav-link{extra}" href="{href}"{current}>{label}</a>'.format(
                extra=extra_class,
                href=href,
                current=current,
                label=_esc(label),
            )
        )
    return '<nav class="nav" aria-label="Main">{}</nav>'.format("".join(links))


def _header(heading: str, subtitle_html: str, current_path: str) -> str:
    sub = '<div class="sub">{}</div>'.format(subtitle_html) if subtitle_html else ""
    return (
        "<header><div><h1>{}</h1>{}</div>{}</header>".format(
            _esc(heading), sub, _nav(current_path)
        )
    )


def _document(
    title: str,
    body_inner: str,
    theme: str = DEFAULT_THEME,
    current_path: str = "/",
    heading: Optional[str] = None,
    subtitle_html: str = "",
) -> str:
    theme = parse_theme(theme)
    if heading is None:
        heading = PAGE_TITLE
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en" class="theme-{}">'.format(theme),
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>{}</title>".format(_esc(title)),
            "<style>",
            CSS,
            "</style>",
            "</head>",
            "<body>",
            '<div class="wrap">',
            _header(heading, subtitle_html, current_path),
            body_inner,
            "</div>",
            "</body>",
            "</html>",
            "",
        ]
    )


def _status_class(status: HealthStatus) -> str:
    return status.value


def _bar(percent: float, small: bool = False) -> str:
    width = max(0.0, min(percent, 100.0))
    return '<div class="bar{}"><i style="width: {:.1f}%"></i></div>'.format(
        " sm" if small else "", width
    )


def _kpi(label: str, value: str, foot: str = "", extra: str = "") -> str:
    parts = [
        '<div class="kpi">',
        '<div class="label">{}</div>'.format(_esc(label)),
        '<div class="value">{}</div>'.format(value),
    ]
    if extra:
        parts.append(extra)
    if foot:
        parts.append('<div class="foot">{}</div>'.format(foot))
    parts.append("</div>")
    return "".join(parts)


def _status_pill(status: HealthStatus) -> str:
    return '<span class="pill {}">{}</span>'.format(
        _status_class(status), _esc(status.value)
    )


def _render_kpis(results: Sequence[TeamHealth]) -> str:
    fleet = summarize(results)
    counts = fleet.status_counts
    mix = '<div class="mix">{}</div>'.format(
        "".join(
            '<span class="pill {}">{} {}</span>'.format(
                _status_class(status), counts[status], _esc(status.value)
            )
            for status in HealthStatus
        )
    )
    return '<section class="kpis">{}</section>'.format(
        "".join(
            [
                _kpi("Teams", str(fleet.team_count), "across {} orgs".format(
                    len(group_by_org(results))
                )),
                _kpi("Engineers", "{:,}".format(fleet.engineers)),
                _kpi(
                    "Fleet activation",
                    "{:.0%}".format(fleet.seat_activation_rate),
                    "{:,} of {:,} on an active seat".format(
                        fleet.active_seats, fleet.engineers
                    ),
                    extra=_bar(fleet.seat_activation_rate * 100),
                ),
                _kpi(
                    "Weekly agent runs",
                    "{:,}".format(fleet.weekly_runs),
                    "{:.1f} per active seat".format(
                        fleet.weekly_runs / fleet.active_seats
                        if fleet.active_seats
                        else 0.0
                    ),
                ),
                _kpi("Mean score", "{:.1f}".format(fleet.mean_score), extra=mix),
            ]
        )
    )


def _render_signals(signals: Sequence[str]) -> str:
    if not signals:
        return ""
    return '<ul class="signals">{}</ul>'.format(
        "".join("<li>{}</li>".format(_esc(signal)) for signal in signals)
    )


def _render_attention(results: Sequence[TeamHealth]) -> str:
    at_risk = partition_by_status(results, HealthStatus.AT_RISK)
    watch = partition_by_status(results, HealthStatus.WATCH)

    if not at_risk and not watch:
        return (
            '<section class="panel"><h2>Needs attention</h2>'
            '<p class="empty">No teams below the healthy threshold. '
            "Nothing to escalate.</p></section>"
        )

    rows: List[str] = []
    for item in at_risk:
        rows.append(
            '<div class="alert-row"><div class="alert-head">'
            '<span class="name">{name}</span>'
            '<span class="org">{org}</span>'
            "{pill}"
            '<span class="score">{score:.1f}</span>'
            "</div>{signals}</div>".format(
                name=_esc(item.team.team_name),
                org=_esc(item.team.org),
                pill=_status_pill(item.status),
                score=item.score,
                signals=_render_signals(item.signals),
            )
        )

    if not at_risk:
        rows.append('<p class="empty">No at-risk teams.</p>')

    if watch:
        rows.append(
            '<div class="alert-row"><div class="alert-head">'
            '<span class="org">Watch list</span></div>'
            '<ul class="signals">{}</ul></div>'.format(
                "".join(
                    "<li>{} - {} (score {:.1f})</li>".format(
                        _esc(item.team.org), _esc(item.team.team_name), item.score
                    )
                    for item in watch
                )
            )
        )

    panel_class = "panel alert" if at_risk else "panel"
    return '<section class="{}"><h2>Needs attention</h2>{}</section>'.format(
        panel_class, "".join(rows)
    )


def _render_component(label: str, score: float, weight: float) -> str:
    return (
        '<div class="component" title="{weight:.0%} of the score">'
        '<span class="clabel">{label}</span>{bar}'
        '<span class="cval">{score:.0f}</span></div>'.format(
            weight=weight, label=_esc(label), bar=_bar(score, small=True), score=score
        )
    )


def _render_metric(label: str, value: str) -> str:
    return '<div class="metric"><span>{}</span><b>{}</b></div>'.format(
        _esc(label), _esc(value)
    )


def _render_card(item: TeamHealth) -> str:
    team = item.team
    last_active = "{} ({})".format(
        team.last_active_date.isoformat(),
        "today" if item.days_since_active == 0
        else "{}d ago".format(item.days_since_active),
    )
    return (
        '<article class="card {status}">'
        '<div class="card-head"><span class="name">{name}</span>{pill}</div>'
        '<div class="score-line"><span class="big">{score:.1f}</span>'
        '<span class="of">/ 100</span></div>'
        "{score_bar}"
        '<div class="components">{components}</div>'
        '<div class="metrics">{metrics}</div>'
        "{signals}"
        "</article>".format(
            status=_status_class(item.status),
            name=_esc(team.team_name),
            pill=_status_pill(item.status),
            score=item.score,
            score_bar=_bar(item.score),
            components="".join(
                [
                    _render_component(
                        "Activation", item.activation_score, health.WEIGHT_ACTIVATION
                    ),
                    _render_component("Usage", item.usage_score, health.WEIGHT_USAGE),
                    _render_component(
                        "Recency", item.recency_score, health.WEIGHT_RECENCY
                    ),
                ]
            ),
            metrics="".join(
                [
                    _render_metric(
                        "Seats",
                        "{} / {} ({:.0%})".format(
                            team.cursor_seats_active,
                            team.engineers_count,
                            team.seat_activation_rate,
                        ),
                    ),
                    _render_metric("Runs / week", "{:,}".format(team.weekly_agent_runs)),
                    _render_metric(
                        "Runs / seat", "{:.1f}".format(team.runs_per_active_seat)
                    ),
                    _render_metric(
                        "PR cycle", "{:.1f}h".format(team.avg_pr_cycle_time_hours)
                    ),
                    _render_metric("Last active", last_active),
                ]
            ),
            signals=_render_signals(item.signals),
        )
    )


def _render_orgs(results: Sequence[TeamHealth]) -> str:
    sections: List[str] = []
    for org, teams in group_by_org(results).items():
        counts = summarize(teams).status_counts
        badges = "".join(
            '<span class="pill {}">{} {}</span>'.format(
                _status_class(status), counts[status], _esc(status.value)
            )
            for status in HealthStatus
            if counts[status]
        )
        sections.append(
            '<section class="org"><div class="org-head"><h2>{org}</h2>'
            '<span class="mean">mean score {mean:.1f}</span>{badges}</div>'
            '<div class="teams">{cards}</div></section>'.format(
                org=_esc(org),
                mean=mean_score(teams),
                badges=badges,
                cards="".join(_render_card(item) for item in teams),
            )
        )
    return "".join(sections)


def render_html(
    results: Sequence[TeamHealth],
    as_of: date,
    data_path: Optional[Path] = None,
    theme: str = DEFAULT_THEME,
) -> str:
    """Build the complete dashboard page as a single self-contained document."""
    if results:
        body = "".join(
            [
                _render_kpis(results),
                _render_attention(results),
                _render_orgs(results),
            ]
        )
    else:
        body = '<p class="empty">No teams matched the current filters.</p>'

    source = _esc(data_path) if data_path else "in-memory results"
    footer = (
        "<footer>Reference date <b>{as_of}</b>. Source <code>{source}</code>. "
        "Scored at {generated} with weights {activation:.0%} activation / "
        "{usage:.0%} usage / {recency:.0%} recency; healthy at {healthy:.0f}+, "
        "watch from {watch:.0f}. Synthetic sample data. "
        '<a href="/settings">Open settings</a> to change dark mode.</footer>'.format(
            as_of=_esc(as_of.isoformat()),
            source=source,
            generated=_esc(datetime.now().strftime("%Y-%m-%d %H:%M")),
            activation=health.WEIGHT_ACTIVATION,
            usage=health.WEIGHT_USAGE,
            recency=health.WEIGHT_RECENCY,
            healthy=health.HEALTHY_THRESHOLD,
            watch=health.WATCH_THRESHOLD,
        )
    )

    return _document(
        title="{} - {}".format(PAGE_TITLE, SUBTITLE),
        body_inner=body + footer,
        theme=theme,
        current_path="/",
        heading=PAGE_TITLE,
        subtitle_html="{} &middot; reference date <b>{}</b>".format(
            _esc(SUBTITLE), _esc(as_of.isoformat())
        ),
    )


def render_error_page(message: str, theme: str = DEFAULT_THEME) -> str:
    """Surface a data problem in the browser instead of a blank 500."""
    body = (
        '<section class="panel alert"><h2>Data error</h2>'
        "<p>{}</p>".format(_esc(message))
        + '<p class="empty">Fix the snapshot file and reload this page.</p>'
        "</section>"
    )
    return _document(
        title="Data error - {}".format(PAGE_TITLE),
        body_inner=body,
        theme=theme,
        current_path="/",
        heading="Could not load the snapshot",
    )


def render_settings_page(theme: str = DEFAULT_THEME) -> str:
    """Preferences page, including the dark-mode toggle."""
    theme = parse_theme(theme)
    checked = " checked" if theme == THEME_DARK else ""
    body = (
        '<section class="panel">'
        "<h2>Appearance</h2>"
        '<form method="post" action="/settings" class="settings-form">'
        '<label class="toggle" for="dark-mode">'
        '<input type="checkbox" id="dark-mode" name="dark_mode" value="on"{}>'
        "<span>Dark mode</span>"
        "</label>"
        '<p class="empty">Use the dark palette across the dashboard. '
        "Turn this off for a light background.</p>"
        '<button type="submit">Save</button>'
        "</form>"
        "</section>"
    ).format(checked)
    return _document(
        title="Settings - {}".format(PAGE_TITLE),
        body_inner=body,
        theme=theme,
        current_path="/settings",
        heading="Settings",
        subtitle_html=_esc("Dashboard preferences"),
    )


# --- Server ------------------------------------------------------------------


class DashboardHandler(BaseHTTPRequestHandler):
    """Serves the dashboard, re-reading the snapshot on every request.

    Reloading per request means editing ``teams.json`` and hitting refresh shows
    the new numbers, with no restart.
    """

    server_version = "CCDeploymentToolkit/1.0"

    data_path: Path = Path("data/teams.json")
    org: Optional[str] = None
    as_of_override: Optional[date] = None

    def _as_of(self) -> date:
        return self.as_of_override or date.today()

    def _load(self) -> List[TeamHealth]:
        teams = load_teams(self.data_path)
        if self.org:
            teams = filter_by_org(teams, self.org)
        return evaluate(teams, self._as_of())

    def _theme(self) -> str:
        return theme_from_cookie_header(self.headers.get("Cookie"))

    def _read_body(self, max_bytes: int = 4096) -> str:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return ""
        return self.rfile.read(min(length, max_bytes)).decode(
            "utf-8", errors="replace"
        )

    def _respond(
        self,
        status: int,
        body: str,
        content_type: str,
        extra_headers: Optional[Sequence[Tuple[str, str]]] = None,
    ) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "{}; charset=utf-8".format(content_type))
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        route = urlparse(self.path).path.rstrip("/") or "/"
        theme = self._theme()

        if route == "/healthz":
            self._respond(200, "ok\n", "text/plain")
            return

        if route == "/settings":
            self._respond(200, render_settings_page(theme), "text/html")
            return

        if route not in ("/", "/api/teams"):
            self._respond(404, "not found\n", "text/plain")
            return

        try:
            results = self._load()
        except (OSError, ValueError) as exc:
            message = str(exc)
            if route == "/api/teams":
                self._respond(
                    500, json.dumps({"error": message}, indent=2), "application/json"
                )
            else:
                self._respond(500, render_error_page(message, theme), "text/html")
            return

        if route == "/api/teams":
            payload = {
                "as_of": self._as_of().isoformat(),
                "team_count": len(results),
                "teams": [
                    item.to_dict()
                    for item in sorted(
                        results, key=lambda item: item.score, reverse=True
                    )
                ],
            }
            self._respond(200, json.dumps(payload, indent=2), "application/json")
        else:
            self._respond(
                200,
                render_html(results, self._as_of(), self.data_path, theme=theme),
                "text/html",
            )

    def do_POST(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        route = urlparse(self.path).path.rstrip("/") or "/"
        if route != "/settings":
            self._respond(404, "not found\n", "text/plain")
            return

        fields = parse_qs(self._read_body(), keep_blank_values=True)
        theme = theme_from_form(fields)
        self._respond(
            303,
            "",
            "text/plain",
            extra_headers=(
                ("Location", "/settings"),
                ("Set-Cookie", theme_cookie_header(theme)),
            ),
        )

    def do_HEAD(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        self.do_GET()

    def log_message(self, format: str, *args) -> None:
        # Quieter than the default, which prefixes every line with the client address.
        print("  {} {}".format(self.log_date_time_string(), format % args))


def make_handler(
    data_path: Path, org: Optional[str] = None, as_of: Optional[date] = None
):
    """Bind request-independent configuration to a handler class."""
    return type(
        "ConfiguredDashboardHandler",
        (DashboardHandler,),
        {"data_path": data_path, "org": org, "as_of_override": as_of},
    )


def serve(
    data_path: Path,
    host: str = "127.0.0.1",
    port: int = 8000,
    org: Optional[str] = None,
    as_of: Optional[date] = None,
) -> int:
    """Run the dashboard until interrupted. Returns a process exit code."""
    handler = make_handler(data_path, org=org, as_of=as_of)
    httpd = ThreadingHTTPServer((host, port), handler)
    bound_host, bound_port = httpd.server_address[:2]

    print("Cursor adoption dashboard")
    print("  data:  {}".format(data_path))
    print("  as of: {}".format(as_of.isoformat() if as_of else "today, per request"))
    print("  url:   http://{}:{}/".format(bound_host, bound_port))
    print("  api:   http://{}:{}/api/teams".format(bound_host, bound_port))
    print("  settings: http://{}:{}/settings".format(bound_host, bound_port))
    print("Press Ctrl+C to stop.")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return 0

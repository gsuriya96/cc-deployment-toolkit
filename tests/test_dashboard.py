"""Tests for the HTML dashboard and its stdlib server.

Run from the repository root:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from contextlib import contextmanager
from datetime import date
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard import (  # noqa: E402
    CSS,
    DEFAULT_THEME,
    THEME_DARK,
    THEME_LIGHT,
    make_handler,
    parse_theme,
    render_error_page,
    render_html,
    render_settings_page,
    theme_cookie_header,
    theme_from_cookie_header,
    theme_from_form,
)
from health import (  # noqa: E402
    HealthStatus,
    Team,
    evaluate,
    load_teams,
    score_team,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DATA = REPO_ROOT / "data" / "teams.json"
AS_OF = date(2026, 7, 28)


def sample_results():
    return evaluate(load_teams(SAMPLE_DATA), AS_OF)


@contextmanager
def running_server(**handler_kwargs):
    """Serve the dashboard on an ephemeral port for the duration of the block."""
    handler_kwargs.setdefault("as_of", AS_OF)
    handler = make_handler(SAMPLE_DATA, **handler_kwargs)
    handler.log_message = lambda *args, **kwargs: None
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:{}".format(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def http_request(base, method, path, body=None, headers=None):
    """Issue one HTTP request without following redirects."""
    parsed = urlparse(base)
    conn = HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, payload
    finally:
        conn.close()


class TestRenderHtml(unittest.TestCase):
    def setUp(self):
        self.html = render_html(sample_results(), AS_OF, SAMPLE_DATA)

    def test_is_a_complete_document(self):
        self.assertTrue(self.html.startswith("<!DOCTYPE html>"))
        self.assertIn('<html lang="en" class="theme-dark">', self.html)
        self.assertIn("</html>", self.html)

    def test_tags_are_balanced(self):
        for tag in ("div", "section", "article", "ul"):
            self.assertEqual(
                self.html.count("<{}".format(tag)),
                self.html.count("</{}>".format(tag)),
                "unbalanced <{}>".format(tag),
            )

    def test_is_self_contained(self):
        # No external stylesheet, script, or image request.
        for needle in ("http://", "https://", "<script", "<img"):
            self.assertNotIn(needle, self.html.replace('lang="en"', ""))

    def test_includes_every_team(self):
        for team in load_teams(SAMPLE_DATA):
            self.assertIn(team.team_name, self.html)

    def test_shows_reference_date_and_source(self):
        self.assertIn("2026-07-28", self.html)
        self.assertIn("teams.json", self.html)

    def test_renders_status_classes_for_each_band(self):
        for status in HealthStatus:
            self.assertIn('class="pill {}"'.format(status.value), self.html)

    def test_renders_signals_for_at_risk_teams(self):
        self.assertIn("no recorded activity in 28 days", self.html)

    def test_bar_widths_stay_within_bounds(self):
        import re

        widths = [float(match) for match in re.findall(r"width: ([\d.]+)%", self.html)]
        self.assertTrue(widths)
        self.assertTrue(all(0.0 <= width <= 100.0 for width in widths))

    def test_empty_results_render_an_empty_state(self):
        html = render_html([], AS_OF)
        self.assertIn("No teams matched", html)
        self.assertIn("</html>", html)

    def test_all_healthy_fleet_says_nothing_to_escalate(self):
        healthy = [
            item for item in sample_results() if item.status is HealthStatus.HEALTHY
        ]
        html = render_html(healthy, AS_OF)
        self.assertIn("Nothing to escalate", html)


class TestEscaping(unittest.TestCase):
    def test_team_and_org_names_are_escaped(self):
        team = Team(
            team_name='<script>alert("x")</script>',
            org="Photoshop & Friends",
            engineers_count=10,
            cursor_seats_active=2,
            weekly_agent_runs=4,
            avg_pr_cycle_time_hours=40.0,
            last_active_date=date(2026, 6, 1),
        )
        html = render_html([score_team(team, AS_OF)], AS_OF)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("Photoshop &amp; Friends", html)

    def test_error_page_escapes_the_message(self):
        html = render_error_page("bad <b>data</b>")
        self.assertNotIn("<b>data</b>", html)
        self.assertIn("&lt;b&gt;data&lt;/b&gt;", html)


class TestServer(unittest.TestCase):
    def test_index_serves_html(self):
        with running_server() as base:
            with urlopen(base + "/") as response:
                self.assertEqual(response.status, 200)
                self.assertIn("text/html", response.headers["Content-Type"])
                body = response.read().decode("utf-8")
        self.assertIn("Core Imaging Pipeline", body)

    def test_api_returns_scored_teams_ranked(self):
        with running_server() as base:
            with urlopen(base + "/api/teams") as response:
                self.assertEqual(response.status, 200)
                self.assertIn("application/json", response.headers["Content-Type"])
                payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(payload["as_of"], "2026-07-28")
        self.assertEqual(payload["team_count"], 12)
        scores = [team["score"] for team in payload["teams"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(payload["teams"][0]["team_name"], "Core Imaging Pipeline")

    def test_api_payload_matches_the_cli_json_shape(self):
        import main

        expected = json.loads(main.to_json(sample_results(), AS_OF))
        with running_server() as base:
            with urlopen(base + "/api/teams") as response:
                actual = json.loads(response.read().decode("utf-8"))
        self.assertEqual(actual, expected)

    def test_org_filter_applies_to_the_served_data(self):
        with running_server(org="acrobat") as base:
            with urlopen(base + "/api/teams") as response:
                payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload["team_count"], 3)
        self.assertEqual({team["org"] for team in payload["teams"]}, {"Acrobat"})

    def test_healthz(self):
        with running_server() as base:
            with urlopen(base + "/healthz") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read().decode("utf-8"), "ok\n")

    def test_unknown_route_is_404(self):
        with running_server() as base:
            with self.assertRaises(HTTPError) as ctx:
                urlopen(base + "/does-not-exist")
        self.assertEqual(ctx.exception.code, 404)

    def test_trailing_slash_is_accepted_on_the_api(self):
        with running_server() as base:
            with urlopen(base + "/api/teams/") as response:
                self.assertEqual(response.status, 200)

    def test_missing_data_file_returns_500_with_a_message(self):
        handler = make_handler(REPO_ROOT / "no-such-file.json", as_of=AS_OF)
        handler.log_message = lambda *args, **kwargs: None
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:{}".format(httpd.server_address[1])
            with self.assertRaises(HTTPError) as ctx:
                urlopen(base + "/")
            self.assertEqual(ctx.exception.code, 500)
            self.assertIn("Could not load the snapshot", ctx.exception.read().decode())
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)


class TestCliWiring(unittest.TestCase):
    """The serve-specific flags, which only matter for the dashboard."""

    def setUp(self):
        import main

        self.parser = main.build_parser()

    def test_serve_defaults_to_loopback(self):
        args = self.parser.parse_args(["--serve"])
        self.assertTrue(args.serve)
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 8000)

    def test_serve_and_json_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["--serve", "--json"])

    def test_out_of_range_port_is_rejected(self):
        for value in ("99999", "-1", "abc"):
            with self.assertRaises(SystemExit):
                self.parser.parse_args(["--serve", "--port", value])

    def test_port_zero_is_allowed(self):
        self.assertEqual(self.parser.parse_args(["--serve", "--port", "0"]).port, 0)


class TestThemeHelpers(unittest.TestCase):
    def test_parse_theme_defaults_to_dark(self):
        self.assertEqual(parse_theme(None), DEFAULT_THEME)
        self.assertEqual(parse_theme(""), THEME_DARK)
        self.assertEqual(parse_theme("nope"), THEME_DARK)

    def test_parse_theme_accepts_light_and_dark(self):
        self.assertEqual(parse_theme("light"), THEME_LIGHT)
        self.assertEqual(parse_theme("DARK"), THEME_DARK)
        self.assertEqual(parse_theme("off"), THEME_LIGHT)
        self.assertEqual(parse_theme("on"), THEME_DARK)

    def test_theme_from_cookie_header(self):
        self.assertEqual(theme_from_cookie_header(None), THEME_DARK)
        self.assertEqual(theme_from_cookie_header(""), THEME_DARK)
        self.assertEqual(theme_from_cookie_header("theme=light"), THEME_LIGHT)
        self.assertEqual(theme_from_cookie_header("other=1; theme=light"), THEME_LIGHT)
        self.assertEqual(theme_from_cookie_header("theme=dark"), THEME_DARK)
        self.assertEqual(theme_from_cookie_header("not-a-cookie"), THEME_DARK)

    def test_theme_from_form_treats_missing_checkbox_as_light(self):
        self.assertEqual(theme_from_form({}), THEME_LIGHT)
        self.assertEqual(theme_from_form({"dark_mode": ["on"]}), THEME_DARK)
        self.assertEqual(theme_from_form({"dark_mode": ["off"]}), THEME_LIGHT)

    def test_theme_cookie_header_persists_the_choice(self):
        header = theme_cookie_header(THEME_LIGHT)
        self.assertIn("theme=light", header)
        self.assertIn("Path=/", header)
        self.assertIn("Max-Age=", header)

    def test_css_defines_both_palettes(self):
        self.assertIn("html.theme-dark", CSS)
        self.assertIn("html.theme-light", CSS)
        self.assertIn("--bg:", CSS)


class TestSettingsPage(unittest.TestCase):
    def test_renders_a_dark_mode_toggle(self):
        html = render_settings_page(THEME_DARK)
        self.assertIn('id="dark-mode"', html)
        self.assertIn('name="dark_mode"', html)
        self.assertIn('type="checkbox"', html)
        self.assertIn("Dark mode", html)
        self.assertRegex(html, r'id="dark-mode"[^>]*\bchecked\b')

    def test_light_theme_leaves_the_toggle_unchecked(self):
        html = render_settings_page(THEME_LIGHT)
        self.assertIn('id="dark-mode"', html)
        self.assertNotRegex(html, r'id="dark-mode"[^>]*\bchecked\b')
        self.assertIn('class="theme-light"', html)

    def test_is_self_contained(self):
        html = render_settings_page(THEME_DARK)
        for needle in ("http://", "https://", "<script", "<img"):
            self.assertNotIn(needle, html.replace('lang="en"', ""))

    def test_links_back_to_the_dashboard(self):
        html = render_settings_page()
        self.assertIn('href="/"', html)
        self.assertIn('href="/settings"', html)
        self.assertIn('aria-current="page"', html)

    def test_dashboard_links_to_settings(self):
        html = render_html(sample_results(), AS_OF)
        self.assertIn('href="/settings"', html)
        self.assertIn("nav-settings", html)
        self.assertIn("Open settings", html)

    def test_render_html_applies_the_requested_theme(self):
        light = render_html(sample_results(), AS_OF, theme=THEME_LIGHT)
        self.assertIn('class="theme-light"', light)
        dark = render_html(sample_results(), AS_OF, theme=THEME_DARK)
        self.assertIn('class="theme-dark"', dark)

    def test_error_page_applies_the_requested_theme(self):
        html = render_error_page("boom", theme=THEME_LIGHT)
        self.assertIn('class="theme-light"', html)
        self.assertIn("boom", html)


class TestSettingsServer(unittest.TestCase):
    def test_settings_route_serves_the_page(self):
        with running_server() as base:
            with urlopen(base + "/settings") as response:
                self.assertEqual(response.status, 200)
                self.assertIn("text/html", response.headers["Content-Type"])
                body = response.read().decode("utf-8")
        self.assertIn("Dark mode", body)
        self.assertIn('id="dark-mode"', body)
        self.assertIn('class="theme-dark"', body)

    def test_trailing_slash_is_accepted_on_settings(self):
        with running_server() as base:
            with urlopen(base + "/settings/") as response:
                self.assertEqual(response.status, 200)

    def test_cookie_switches_the_dashboard_to_light(self):
        with running_server() as base:
            request = Request(base + "/", headers={"Cookie": "theme=light"})
            with urlopen(request) as response:
                body = response.read().decode("utf-8")
        self.assertIn('class="theme-light"', body)

    def test_settings_page_respects_the_theme_cookie(self):
        with running_server() as base:
            request = Request(base + "/settings", headers={"Cookie": "theme=light"})
            with urlopen(request) as response:
                body = response.read().decode("utf-8")
        self.assertIn('class="theme-light"', body)
        self.assertNotRegex(body, r'id="dark-mode"[^>]*\bchecked\b')

    def test_post_enables_dark_mode(self):
        with running_server() as base:
            status, headers, _body = http_request(
                base,
                "POST",
                "/settings",
                body="dark_mode=on",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/settings")
        self.assertIn("theme=dark", headers.get("set-cookie", ""))

    def test_post_without_checkbox_disables_dark_mode(self):
        with running_server() as base:
            status, headers, _body = http_request(
                base,
                "POST",
                "/settings",
                body="",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/settings")
        self.assertIn("theme=light", headers.get("set-cookie", ""))

    def test_saved_theme_cookie_is_applied_on_the_next_request(self):
        with running_server() as base:
            _status, headers, _body = http_request(
                base,
                "POST",
                "/settings",
                body="",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            cookie = headers.get("set-cookie", "").split(";", 1)[0]
            request = Request(base + "/", headers={"Cookie": cookie})
            with urlopen(request) as response:
                body = response.read().decode("utf-8")
        self.assertIn('class="theme-light"', body)

    def test_post_to_another_route_is_404(self):
        with running_server() as base:
            status, _headers, _body = http_request(base, "POST", "/")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()

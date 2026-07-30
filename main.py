#!/usr/bin/env python3
"""CLI entry point for the Creative Cloud Deployment Toolkit."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Optional, Sequence

from dashboard import serve
from health import HealthStatus, TeamHealth, evaluate, filter_by_org, load_teams
from report import render_report

DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "data" / "teams.json"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _parse_as_of(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected a date as YYYY-MM-DD, got {!r}".format(value)
        ) from None


def _parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected an integer port, got {!r}".format(value)
        ) from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            "port must be between 0 and 65535, got {}".format(port)
        )
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cc-deployment-toolkit",
        description=(
            "Score and report Cursor adoption health across Creative Cloud "
            "engineering teams."
        ),
        epilog="Exits with status 1 when at least one team is at-risk.",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=DEFAULT_DATA_PATH,
        metavar="PATH",
        help="team snapshot JSON file (default: %(default)s)",
    )
    parser.add_argument(
        "--org",
        metavar="NAME",
        help="restrict the report to a single org, e.g. Photoshop",
    )
    parser.add_argument(
        "--at-risk-only",
        action="store_true",
        help=(
            "skip the org tables and print only teams needing attention "
            "(text report only)"
        ),
    )
    parser.add_argument(
        "--as-of",
        type=_parse_as_of,
        default=None,
        metavar="YYYY-MM-DD",
        help="reference date for recency scoring (default: today)",
    )

    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="emit scored results as JSON instead of the text report",
    )
    output.add_argument(
        "--serve",
        action="store_true",
        help="serve the web dashboard instead of printing a report",
    )

    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help="interface for --serve to bind (default: %(default)s)",
    )
    parser.add_argument(
        "--port",
        type=_parse_port,
        default=DEFAULT_PORT,
        help="port for --serve, 0 picks a free one (default: %(default)s)",
    )
    return parser


def to_json(results: Sequence[TeamHealth], as_of: date) -> str:
    payload = {
        "as_of": as_of.isoformat(),
        "team_count": len(results),
        "teams": [
            item.to_dict()
            for item in sorted(results, key=lambda item: item.score, reverse=True)
        ],
    }
    return json.dumps(payload, indent=2)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    as_of = args.as_of or date.today()

    try:
        teams = load_teams(args.data)
        if args.org:
            teams = filter_by_org(teams, args.org)
    except FileNotFoundError:
        print("error: data file not found: {}".format(args.data), file=sys.stderr)
        return 2
    except OSError as exc:
        print("error: could not read {}: {}".format(args.data, exc), file=sys.stderr)
        return 2
    except ValueError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2

    if args.serve:
        # The snapshot above was loaded only to fail fast on bad data or a bad
        # org; the server re-reads it per request so edits show up on refresh.
        try:
            return serve(
                args.data,
                host=args.host,
                port=args.port,
                org=args.org,
                as_of=args.as_of,
            )
        except OSError as exc:
            print(
                "error: could not bind {}:{}: {}".format(args.host, args.port, exc),
                file=sys.stderr,
            )
            return 2

    results = evaluate(teams, as_of)

    if args.as_json:
        print(to_json(results, as_of))
    else:
        print(render_report(results, as_of, at_risk_only=args.at_risk_only), end="")

    at_risk = any(item.status is HealthStatus.AT_RISK for item in results)
    return 1 if at_risk else 0


if __name__ == "__main__":
    sys.exit(main())

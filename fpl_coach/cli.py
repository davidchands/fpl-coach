"""Command-line interface: `fpl-coach analyze <team-id>`."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .api import FPLClient, FPLError
from .coach import analyze_team
from .report import render
from .style import should_color


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fpl-coach",
        description="Analyse a Fantasy Premier League team by its public team ID. No login needed.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    a = sub.add_parser("analyze", aliases=["analyse"], help="Full report for a team")
    a.add_argument("team_id", type=int, help="Your team ID (the number after /entry/ in the FPL URL)")
    a.add_argument("--horizon", type=int, default=5, help="Gameweeks to look ahead (default 5)")
    a.add_argument("--free-transfers", type=int, help="Your free transfers (estimated if omitted)")
    a.add_argument("--bank", type=float, help="Money in the bank in £m (read from FPL if omitted)")
    a.add_argument("--model", choices=["blend", "xg", "form"], default="blend",
                   help="Projection model: underlying stats + form (blend, default), xg only, or form only")
    a.add_argument("--target", type=float, metavar="POINTS",
                   help="Points target per gameweek, e.g. 70: shows your chance of reaching it and "
                        "picks the captain and plan that give the best chance")
    a.add_argument("--teams", action="store_true",
                   help="Also show every club's playing style and the positions it gives points away to")
    a.add_argument("--max-hits", type=int, default=1,
                   help="Most -4 hits the plan may take (default 1, 0 = never take a hit)")
    a.add_argument("--no-review", action="store_true", help="Skip the season review (fewer API calls)")
    a.add_argument("--json", action="store_true", help="Print the report as JSON")
    colour = a.add_mutually_exclusive_group()
    colour.add_argument("--color", "--colour", dest="color", action="store_true", default=None,
                        help="Force coloured output (default: colour when printing to a terminal)")
    colour.add_argument("--no-color", "--no-colour", dest="color", action="store_false",
                        help="Plain text output")
    a.add_argument("--no-cache", action="store_true", help="Always fetch fresh data")
    a.add_argument("--doubt", metavar="NAMES", default="",
                   help="Players you've heard are doubtful for next gameweek, comma-separated "
                        "(e.g. \"Rogers,Calafiori\"): planned as 50%% to play")
    a.add_argument("--out", metavar="NAMES", default="",
                   help="Players you've heard will miss next gameweek, comma-separated")
    a.add_argument("--fresh", action="store_true",
                   help="Ignore the plan saved by your last run and plan from scratch")
    return parser


def main(argv: list[str] | None = None, client: FPLClient | None = None) -> int:
    args = build_parser().parse_args(argv)
    client = client or FPLClient(use_cache=not args.no_cache)
    try:
        report = analyze_team(
            client,
            args.team_id,
            horizon=max(1, args.horizon),
            free_transfers=args.free_transfers,
            bank=args.bank,
            review=not args.no_review,
            model=args.model,
            max_hits=max(0, args.max_hits),
            target=args.target,
            doubt=[n for n in args.doubt.split(",") if n.strip()],
            out=[n for n in args.out.split(",") if n.strip()],
            fresh=args.fresh,
        )
    except FPLError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report, color=should_color(sys.stdout, args.color), teams=args.teams), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())

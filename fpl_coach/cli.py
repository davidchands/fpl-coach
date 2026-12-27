"""Command-line interface: `fpl-coach analyze <team-id>`."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from . import __version__, memory
from .analysis import Game
from .api import FPLClient, FPLError
from .coach import analyze_team
from .chip_advice import chip_advice
from .report import render, render_chip_advice, render_review
from .review import last_finished_gw, review_gameweek
from .style import Style, should_color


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

    ch = sub.add_parser("chips", help="What to do with each chip: the best Free Hit or Wildcard team, "
                                      "Bench Boost transfers, Triple Captain pick")
    ch.add_argument("team_id", type=int, help="Your team ID")
    ch.add_argument("--chip", choices=["free-hit", "wildcard", "bench-boost", "triple-captain"],
                    help="Show details for one chip (default: overview of all chips)")
    ch.add_argument("--gw", type=int, help="Gameweek to plan the chip for (default: next gameweek)")
    ch.add_argument("--budget", type=float, help="Your exact Free Hit/Wildcard budget in £m (default: current "
                                                  "prices of your squad + bank)")
    ch.add_argument("--doubt", metavar="NAMES", default="", help="Players you've heard are doubtful next gameweek")
    ch.add_argument("--out", metavar="NAMES", default="", help="Players you've heard will miss next gameweek")
    ch.add_argument("--json", action="store_true", help="Print the result as JSON")
    ch.add_argument("--no-cache", action="store_true", help="Always fetch fresh data")
    cc = ch.add_mutually_exclusive_group()
    cc.add_argument("--color", "--colour", dest="color", action="store_true", default=None)
    cc.add_argument("--no-color", "--no-colour", dest="color", action="store_false")

    for name, helptext in (("history", "Every plan the tool has given you (saved on this computer)"),
                           ("review", "How a finished gameweek's decisions turned out")):
        x = sub.add_parser(name, help=helptext)
        x.add_argument("team_id", type=int, help="Your team ID")
        if name == "history":
            x.add_argument("--last", type=int, default=10, help="How many runs to show (default 10)")
        else:
            x.add_argument("--gw", type=int, help="Gameweek to review (default: the last finished one)")
        c = x.add_mutually_exclusive_group()
        c.add_argument("--color", "--colour", dest="color", action="store_true", default=None)
        c.add_argument("--no-color", "--no-colour", dest="color", action="store_false")
    return parser


DEFAULT_OPTIONS = {"max_hits": 1, "horizon": 5, "model": "blend"}


def _used_options(opts: dict) -> list[str]:
    """The options of a saved run that differed from the defaults, as they'd be typed."""
    used = []
    for k, v in opts.items():
        if v is None or v is False or v == [] or (k in DEFAULT_OPTIONS and v == DEFAULT_OPTIONS[k]):
            continue
        flag = f"--{k.replace('_', '-')}"
        used.append(flag if v is True else f"{flag} {','.join(v) if isinstance(v, list) else v}")
    return used


def _history(client, args) -> int:
    s = Style(should_color(sys.stdout, args.color))
    entries = memory.read_log(getattr(client, "cache_dir", None), args.team_id)
    if not entries:
        print("No saved plans yet. Every 'fpl-coach analyze' run from v0.9 on is logged here.")
        return 0
    for e in entries[-max(1, args.last):]:
        try:
            when = datetime.fromisoformat(e.get("time", "")).astimezone().strftime("%a %d %b %H:%M")
        except ValueError:
            when = (e.get("time") or "")[:16].replace("T", " ")
        moves = ", ".join(f"{m['out']} → {m['in']}" for m in e.get("transfers", [])) or "no transfer"
        print(s(f"{when}  GW{e.get('gw')}", "bold") + f"  {moves}" + (s(f"  (-{e['hits'] * 4} hit)", "bred")
                                                                         if e.get("hits") else ""))
        for m in e.get("deferred", []):
            print(s(f"    wait: {m['out']} → {m['in']} until after GW{e.get('gw')}", "byellow"))
        print(f"    captain {e.get('captain')}, vice {e.get('vice')}, expected {e.get('expected_points')}")
        for line in e.get("stability", []):
            print(s("    ↻ " + line, "bcyan"))
        used = _used_options(e.get("options") or {})
        if used:
            print(s("    options: " + " ".join(used), "dim"))
    return 0


def _review(client, args) -> int:
    s = Style(should_color(sys.stdout, args.color))
    game = Game(client.bootstrap(), client.fixtures())
    gw = args.gw or last_finished_gw(game, client.fixtures())
    if not gw:
        print("No finished gameweek yet.")
        return 0
    if gw not in {e["id"] for e in game.events}:
        raise FPLError(f"There is no GW{gw}.")
    if gw > game.current_gw:
        raise FPLError(f"GW{gw} hasn't started yet, so there is nothing to review.")
    rv = review_gameweek(client, game, args.team_id, gw, memory.read_log(getattr(client, "cache_dir", None),
                                                                         args.team_id))
    print(s(f"How GW{gw} went", "bold", "bcyan"))
    print("\n".join(render_review(rv, s)))
    return 0


def main(argv: list[str] | None = None, client: FPLClient | None = None) -> int:
    args = build_parser().parse_args(argv)
    client = client or FPLClient(use_cache=not getattr(args, "no_cache", False))
    if args.command == "chips":
        try:
            result = chip_advice(client, args.team_id, chip=args.chip, gw=args.gw, budget=args.budget,
                                 doubt=[n for n in args.doubt.split(",") if n.strip()],
                                 out=[n for n in args.out.split(",") if n.strip()])
        except FPLError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(render_chip_advice(result, color=should_color(sys.stdout, args.color)))
        return 0
    if args.command in ("history", "review"):
        try:
            return _history(client, args) if args.command == "history" else _review(client, args)
        except FPLError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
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

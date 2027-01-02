"""High-level entry point: fetch everything for a team ID and build one report.

`analyze_team` returns plain dicts/lists so the same report can feed the CLI,
JSON output, a web app or an MCP server.
"""

from __future__ import annotations

import unicodedata
from dataclasses import asdict, dataclass, field

from .analysis import (
    Game,
    best_lineup,
    chip_status,
    estimate_free_transfers,
    season_review,
    squad_health,
    suggest_transfers,
)
from . import research as R
from . import memory
from .api import FPLClient, FPLError
from .chips import plan_chips
from .patterns import Patterns, team_styles
from .planner import plan_gameweek
from .review import is_final, last_finished_gw, review_gameweek
from .tactics import Tactics
from .target import ceiling


def analyze_team(
    client: FPLClient,
    team_id: int,
    horizon: int = 5,
    free_transfers: int | None = None,
    bank: float | None = None,
    review: bool = True,
    model: str = "blend",
    max_hits: int = 1,
    target: float | None = None,
    doubt: list[str] | None = None,
    out: list[str] | None = None,
    fresh: bool = False,
    remember: bool = True,
) -> dict:
    """doubt / out: player names you've heard are doubtful (50% to play) or out, next gameweek only.
    fresh: ignore the plan saved by your last run. remember: save this run's plan for next time."""
    ctx = load_team(client, team_id, model=model, bank=bank, free_transfers=free_transfers, doubt=doubt, out=out)
    fixtures = ctx.fixtures
    pats, tac, game = ctx.patterns, ctx.tactics, ctx.game
    entry, history, picks, notes = ctx.entry, ctx.history, ctx.picks, ctx.notes
    bank, free_transfers, squad_ids, marked = ctx.bank, ctx.free_transfers, ctx.squad_ids, ctx.marked
    gw = game.current_gw

    gws = game.upcoming_gws(horizon)
    rows = squad_health(game, picks["picks"], gws)
    for r in rows:
        if r.id in marked:
            r.flags.insert(0, f"you marked {marked[r.id]}")

    cache_dir = getattr(client, "cache_dir", None) if remember else None
    saved = None if fresh else memory.load(cache_dir, team_id)
    prior_moves = memory.prior_for(saved, game.next_gw)
    prior_chips = (saved or {}).get("chips") or None

    plan = plan_gameweek(game, squad_ids, bank, free_transfers, gws, max_hits=max_hits, target=target,
                         prior_moves=prior_moves)
    chip_plan = plan_chips(game, history, plan.final_squad or squad_ids, plan.bank_after, prior=prior_chips)
    chips_timed = {a.chip: a.gw for a in chip_plan.advice if a.gw}
    memory.save(cache_dir, team_id, plan.gw, [tuple(m) for m in plan.planned_moves], chips_timed,
                later=[(t.out_id, t.in_id) for t in plan.deferred])
    memory.log_run(cache_dir, team_id, {
        "gw": plan.gw,
        "transfers": [_logged(t) for t in plan.transfers],
        "deferred": [_logged(t) for t in plan.deferred],
        "hits": plan.hits, "captain": plan.captain, "vice": plan.vice,
        "expected_points": plan.expected_points, "stability": plan.stability, "timing": plan.timing,
        "chips": chips_timed,
        "options": {"doubt": doubt or [], "out": out or [], "target": target, "max_hits": max_hits,
                    "fresh": fresh, "horizon": horizon, "model": model},
    })

    report = {
        "team": {
            "id": team_id,
            "name": entry.get("name"),
            "manager": f"{entry.get('player_first_name', '')} {entry.get('player_last_name', '')}".strip(),
            "overall_points": entry.get("summary_overall_points"),
            "overall_rank": entry.get("summary_overall_rank"),
            "gw_points": entry.get("summary_event_points"),
            "current_gw": gw,
            "next_gw": game.next_gw,
            "bank": round(bank, 1),
            "team_value": (picks.get("entry_history", {}).get("value") or 0) / 10,
            "free_transfers": free_transfers,
        },
        "horizon": gws,
        "model": model,
        "target": target,
        "team_strength": game.strength.table(game.team_short) if game.strength.available else [],
        "team_styles": team_styles(game, pats),
        "totw_patterns": pats.summary() if pats else {},
        "team_play": tac.profiles(game.team_short) if tac else [],
        "style_factors": tac.summary() if tac else {},
        "squad": [asdict(r) for r in rows],
        "plan": asdict(plan),
        "ceiling": (ceiling(game, squad_ids, bank, game.upcoming_gws(max(horizon, 6)), target)
                    if target is not None else None),
        "chip_plan": asdict(chip_plan),
        "lineup": best_lineup(rows),
        "transfers": [asdict(t) for t in suggest_transfers(game, squad_ids, bank, free_transfers, gws)],
        "chips": chip_status(game, history, rows),
        "notes": notes,
    }

    try:
        done = last_finished_gw(game, fixtures)
        if done:
            report["last_gw"] = review_gameweek(client, game, team_id, done, memory.read_log(cache_dir, team_id))
    except Exception:  # noqa: BLE001 - the look back is a bonus: never fail the run because of it
        pass

    if review:
        finished = [g["event"] for g in history.get("current", []) if g["event"] <= game.finished_gws]
        final = {e["id"]: is_final(e) for e in game.events}
        picks_by_gw, live_by_gw = {}, {}
        for g in finished:
            try:
                picks_by_gw[g] = client.picks(team_id, g, finished=final.get(g, False))
                live_by_gw[g] = client.live(g, finished=final.get(g, False))
            except FPLError:
                continue
        report["review"] = season_review(game, history, picks_by_gw, live_by_gw)

    return report


DOUBT_CHANCE = 0.5


# Letters that aren't a plain letter plus an accent, so Unicode can't take them apart ("Ødegaard").
PLAIN_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D",
                               "ı": "i", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "Th"})


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.translate(PLAIN_LETTERS))
    return "".join(c for c in text if not unicodedata.combining(c)).lower().replace(" ", "").replace(".", "")


def resolve_players(game: Game, names: list[str], squad_ids: list[int]) -> list[int]:
    """Turn names like "Rogers", "gibbs-white" or "Barnes:NEW" into player ids.

    Accents and capitals don't matter. If a name fits several players, your own squad wins;
    otherwise you're asked to add the club (e.g. "Barnes:NEW")."""
    found = []
    for raw in names:
        raw = raw.strip()
        if not raw:
            continue
        name, _, club = raw.partition(":")
        key, club = _norm(name), club.strip().upper()
        pool = [p for p in game.players.values() if not club or game.team_short(p["team"]) == club]

        def full(p):
            return _norm(f"{p.get('first_name', '')}{p.get('second_name', '')}")

        matches = ([p for p in pool if _norm(p["web_name"]) == key]
                   or [p for p in pool if full(p) == key or _norm(p.get("second_name", "")) == key]
                   or [p for p in pool if key and key in _norm(p["web_name"])])
        if len(matches) > 1:
            mine = [p for p in matches if p["id"] in squad_ids]
            matches = mine if len(mine) == 1 else matches
        if not matches:
            raise FPLError(f"No player called '{raw}'. Use the name as FPL shows it, e.g. 'Gibbs-White'.")
        if len(matches) > 1:
            options = ", ".join(f"{p['web_name']}:{game.team_short(p['team'])}" for p in matches[:6])
            raise FPLError(f"'{raw}' fits several players ({options}). Add the club, e.g. '{options.split(', ')[0]}'.")
        found.append(matches[0]["id"])
    return found


def _logged(t) -> dict:
    """A transfer as saved in the plan log, with this week's projections for the review."""
    week = t.weekly[0] if t.weekly else {}
    return {"out": t.out, "in": t.into, "out_id": t.out_id, "in_id": t.in_id,
            "proj_out": week.get("out"), "proj_in": week.get("in")}


@dataclass
class TeamContext:
    """Everything loaded for one team: shared by `analyze` and `chips`."""
    bootstrap: dict
    fixtures: list
    live_all: dict
    patterns: object
    tactics: object
    game: Game
    entry: dict
    history: dict
    picks: dict
    bank: float
    free_transfers: int
    squad_ids: list
    marked: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)


def load_team(client: FPLClient, team_id: int, model: str = "blend", bank: float | None = None,
              free_transfers: int | None = None, doubt: list[str] | None = None,
              out: list[str] | None = None) -> TeamContext:
    bootstrap = client.bootstrap()
    fixtures = client.fixtures()
    final = {e["id"]: is_final(e) for e in bootstrap["events"] if e.get("finished")}
    finished = list(final)
    live_all = {}
    for g in finished:  # confirmed gameweeks are cached for a week, so this is cheap after the first run
        try:
            live_all[g] = client.live(g, finished=final[g])
        except FPLError:
            pass
    recent_live = {g: live_all[g] for g in finished[-R.RECENT_GWS:] if g in live_all}
    by_id = {p["id"]: p for p in bootstrap["elements"]}
    pats = Patterns(by_id, fixtures, live_all) if live_all else None
    tac = Tactics(by_id, fixtures, live_all) if live_all else None
    game = Game(bootstrap, fixtures, model=model, recent=R.recent_form(recent_live), patterns=pats, tactics=tac)
    if game.current_gw == 0:
        raise FPLError("The season hasn't started yet, so there are no picks to analyse.")

    entry = client.entry(team_id)
    history = client.history(team_id)
    gw = game.current_gw
    picks = client.picks(team_id, gw)
    notes = []

    # After a Free Hit the squad reverts to the one from the week before.
    if picks.get("active_chip") == "freehit" and gw > 1:
        picks = client.picks(team_id, gw - 1, finished=True)
        notes.append(f"You played Free Hit in GW{gw}, so your squad from GW{gw - 1} is used.")

    if bank is None:
        bank = (picks.get("entry_history") or {}).get("bank")
        if bank is None:  # £0.0m is a real answer: after a Free Hit, last_deadline_bank is that week's bank
            bank = entry.get("last_deadline_bank") or 0
        bank /= 10
    if free_transfers is None:
        free_transfers = estimate_free_transfers(history, gw)
        notes.append("Free transfers are estimated from your history; pass --free-transfers to set them.")
    notes.append("Sell prices use current prices; your real sell price can be lower after price rises.")

    squad_ids = [p["element"] for p in picks["picks"]]
    marked = {}
    for names, chance_, label in ((doubt, DOUBT_CHANCE, "doubtful"), (out, 0.0, "out")):
        for pid in resolve_players(game, names or [], squad_ids):
            game.overrides[pid] = chance_
            marked[pid] = label
    if marked:
        notes.append("Your team news for GW{}: ".format(game.next_gw) + ", ".join(
            f"{game.players[pid]['web_name']} {label}" for pid, label in marked.items())
            + f" (doubtful = {DOUBT_CHANCE:.0%} chance of playing; applies to next gameweek only).")
    return TeamContext(bootstrap, fixtures, live_all, pats, tac, game, entry, history, picks, bank,
                       free_transfers, squad_ids, marked, notes)

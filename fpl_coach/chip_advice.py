"""`fpl-coach chips`: what to actually do with each chip.

    fpl-coach chips 1234567                         which chip, which week (overview)
    fpl-coach chips 1234567 --chip free-hit         the best one-week team for that gameweek
    fpl-coach chips 1234567 --chip wildcard         the best team for the next 6 gameweeks
    fpl-coach chips 1234567 --chip bench-boost      how strong your bench is, and transfers that help
    fpl-coach chips 1234567 --chip triple-captain   the best player and week to triple

Projections are exactly the ones `analyze` uses (same model, form, fixtures, team news).
"""

from __future__ import annotations

import copy
from collections import defaultdict

from .analysis import CHIP_LABELS, MAX_PER_CLUB, Game, project, reliability
from .api import FPLError
from .chips import POOL_PER_POS, WILDCARD_HORIZON, build_squad, plan_chips
from .coach import load_team
from .planner import _best_xi, fixture_text, squad_value, xi_ids

CHIP_NAMES = {"free-hit": "freehit", "freehit": "freehit", "wildcard": "wildcard", "bench-boost": "bboost",
              "bboost": "bboost", "triple-captain": "3xc", "3xc": "3xc"}
ROTATION_RISK = 0.75   # reliability below this: may not play, which hurts a Bench Boost
BENCH_TRANSFERS = 3


def _window(game: Game, history: dict, chip: str) -> tuple[int, int] | None:
    """(first, last) gameweek in which this chip can still be played, or None if it's used up."""
    nxt = game.next_gw or game.current_gw + 1
    used = history.get("chips", [])
    for w in game.chips:
        if w["name"] != chip:
            continue
        start, stop = w.get("start_event", 1), w.get("stop_event", game.last_gw)
        if stop < nxt or any(c["name"] == chip and start <= c["event"] <= stop for c in used):
            continue
        return max(start, nxt), stop
    return None


def _player(game: Game, pid: int, gw: int, pts: float) -> dict:
    p = game.players[pid]
    return {"id": pid, "name": p["web_name"], "team": game.team_short(p["team"]),
            "pos": {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}[p["element_type"]],
            "price": p["now_cost"] / 10, "fixture": fixture_text(game, p["team"], gw), "points": round(pts, 1)}


def _lineup(game: Game, squad: list[int], proj: dict[int, list[float]], week: int, gw: int) -> dict:
    xi, cap = xi_ids(squad, game, proj, week)
    total, (nd, nm, nf), bench = _best_xi([(game.players[pid]["element_type"], proj[pid][week]) for pid in squad])
    order = lambda pid: (game.players[pid]["element_type"], -proj[pid][week])  # noqa: E731
    return {
        "formation": f"{nd}-{nm}-{nf}",
        "starting": [_player(game, pid, gw, proj[pid][week]) for pid in sorted(xi, key=order)],
        "bench": [_player(game, pid, gw, proj[pid][week]) for pid in sorted(set(squad) - set(xi), key=order)],
        "captain": game.players[cap]["web_name"],
        "points": round(total, 1),
        "bench_points": round(bench, 1),
    }


def _changes(game: Game, old: list[int], new: list[int]) -> dict:
    name = lambda pid: f"{game.players[pid]['web_name']} ({game.team_short(game.players[pid]['team'])})"  # noqa: E731
    return {"out": [name(p) for p in old if p not in new], "in": [name(p) for p in new if p not in old],
            "kept": sum(1 for p in new if p in old)}


def _pool(game: Game, proj: dict[int, list[float]], weeks: list[int]) -> dict[int, list[int]]:
    pool: dict[int, list[int]] = defaultdict(list)
    for pid in proj:
        p = game.players[pid]
        if game.selectable(p):
            pool[p["element_type"]].append(pid)
    out = {}
    for et, ids in pool.items():
        best = sorted(ids, key=lambda pid: sum(proj[pid][w] for w in weeks), reverse=True)[:POOL_PER_POS]
        cheap = sorted(ids, key=lambda pid: (game.players[pid]["now_cost"], -sum(proj[pid][w] for w in weeks)))[:8]
        out[et] = best + [pid for pid in cheap if pid not in best]  # cheap options keep tight budgets workable
    return out


def _check_budget(game: Game, team: list[int], money: int) -> None:
    cost = sum(game.players[p]["now_cost"] for p in team)
    if cost > money:
        raise FPLError(f"No legal 15-player squad fits £{money / 10:.1f}m (the cheapest found costs "
                       f"£{cost / 10:.1f}m). Check --budget.")


def chip_advice(client, team_id: int, chip: str | None = None, gw: int | None = None, budget: float | None = None,
                doubt: list[str] | None = None, out: list[str] | None = None, model: str = "blend") -> dict:
    ctx = load_team(client, team_id, model=model, doubt=doubt, out=out)
    game, squad, history = ctx.game, ctx.squad_ids, ctx.history
    nxt = game.next_gw or game.current_gw + 1
    result = {"team": ctx.entry.get("name"), "next_gw": nxt,
              "notes": [n for n in ctx.notes if n.startswith(("Your team news", "You played Free Hit"))]}

    if chip is None:
        plan = plan_chips(game, history, squad, ctx.bank)
        result["overview"] = {"advice": [vars(a) for a in plan.advice], "weekly": plan.weekly,
                              "notes": plan.notes}
        return result

    key = CHIP_NAMES.get(chip.lower())
    if key is None:
        raise FPLError(f"Unknown chip '{chip}'. Use free-hit, wildcard, bench-boost or triple-captain.")
    label = CHIP_LABELS.get(key, key)
    window = _window(game, history, key)
    result["chip"] = label
    if window is None:
        result["unavailable"] = f"You've already used your {label} for this half of the season."
        return result
    first, last = window
    gw = gw or first
    if not first <= gw <= last:
        raise FPLError(f"{label} can be played from GW{first} to GW{last}; GW{gw} is outside that.")
    result.update({"gw": gw, "window": [first, last]})

    span = list(range(gw, min(game.last_gw, gw + WILDCARD_HORIZON - 1) + 1))
    window_gws = list(range(first, last + 1))
    weeks = sorted(set(span) | set(window_gws))
    idx = {g: i for i, g in enumerate(weeks)}
    candidates = [p for p in game.players.values() if game.selectable(p) or p["id"] in squad]
    proj = {p["id"]: project(p, game, weeks) for p in candidates}
    money = round(budget * 10) if budget else sum(game.players[p]["now_cost"] for p in squad) + round(ctx.bank * 10)
    result["budget"] = money / 10
    current = _lineup(game, squad, proj, idx[gw], gw)
    result["current"] = current

    if key == "freehit":
        week = idx[gw]
        score = lambda s: _best_xi([(game.players[p]["element_type"], proj[p][week]) for p in s])[0]  # noqa: E731
        team = build_squad(game, money, score, _pool(game, proj, [week]), start=squad)
        _check_budget(game, team, money)
        lineup = _lineup(game, team, proj, week, gw)
        result.update({
            "squad": lineup, "gain": round(lineup["points"] - current["points"], 1),
            "cost": sum(game.players[p]["now_cost"] for p in team) / 10, "changes": _changes(game, squad, team),
        })

    elif key == "wildcard":
        weeks_wc = [idx[g] for g in span]
        sub = {pid: [proj[pid][w] for w in weeks_wc] for pid in proj}
        team = build_squad(game, money, lambda s: squad_value(s, game, sub), _pool(game, proj, weeks_wc),
                           start=squad)
        _check_budget(game, team, money)
        per_week = []
        for g in span:
            mine = _best_xi([(game.players[p]["element_type"], proj[p][idx[g]]) for p in squad])[0]
            new = _best_xi([(game.players[p]["element_type"], proj[p][idx[g]]) for p in team])[0]
            per_week.append({"gw": g, "current": round(mine, 1), "wildcard": round(new, 1)})
        result.update({
            "squad": _lineup(game, team, proj, idx[gw], gw), "per_week": per_week,
            "gain": round(sum(r["wildcard"] - r["current"] for r in per_week), 1),
            "cost": sum(game.players[p]["now_cost"] for p in team) / 10, "changes": _changes(game, squad, team),
        })

    elif key == "bboost":
        result["by_week"] = [{"gw": g, "bench_points": _lineup(game, squad, proj, idx[g], g)["bench_points"]}
                             for g in window_gws]
        bench_ids = [b["id"] for b in current["bench"]]
        result["risks"] = [f"{game.players[p]['web_name']} may not play (starts {reliability(game.players[p], game):.0%} "
                           "of the time): a Bench Boost only pays if all four play"
                           for p in bench_ids if reliability(game.players[p], game) < ROTATION_RISK]
        # Single transfers that raise this week's bench without hurting the weeks after.
        week = idx[gw]
        horizon = [idx[g] for g in span]
        sub = {pid: [proj[pid][w] for w in horizon] for pid in proj}
        base_total = _best_xi([(game.players[p]["element_type"], proj[p][week]) for p in squad])
        base_all = base_total[0] + base_total[2]
        base_value = squad_value(squad, game, sub)
        clubs = defaultdict(int)
        for p in squad:
            clubs[game.players[p]["team"]] += 1
        options = []
        for o in squad:
            po = game.players[o]
            for i, pi in game.players.items():
                if i in squad or i not in proj or pi["element_type"] != po["element_type"] or not game.selectable(pi):
                    continue
                if pi["now_cost"] > po["now_cost"] + round(ctx.bank * 10):
                    continue
                if pi["team"] != po["team"] and clubs[pi["team"]] >= MAX_PER_CLUB:
                    continue
                new = [i if p == o else p for p in squad]
                t = _best_xi([(game.players[p]["element_type"], proj[p][week]) for p in new])
                gain = (t[0] + t[2]) - base_all
                later = squad_value(new, game, sub) - base_value
                if gain > 0.5 and later > -1.0:
                    options.append({"out": f"{po['web_name']} ({game.team_short(po['team'])})",
                                    "in": f"{pi['web_name']} ({game.team_short(pi['team'])}, £{pi['now_cost'] / 10})",
                                    "fixture": fixture_text(game, pi["team"], gw),
                                    "bench_boost_gain": round(gain, 1), "next_weeks": round(later, 1)})
        options.sort(key=lambda r: (r["bench_boost_gain"] + 0.5 * r["next_weeks"]), reverse=True)
        seen, best = set(), []
        for r in options:  # one suggestion per player sold
            if r["out"] in seen:
                continue
            seen.add(r["out"])
            best.append(r)
            if len(best) >= BENCH_TRANSFERS:
                break
        result["transfers"] = best

    elif key == "3xc":
        xg_game = copy.copy(game)
        xg_game.model = "xg"  # Triple Captain is about ceiling: rank on underlying stats
        tc = {pid: project(game.players[pid], xg_game, weeks) for pid in proj}
        rows = []
        for g in window_gws:
            mine = sorted((p for p in squad if game.players[p]["element_type"] != 1),
                          key=lambda p: tc[p][idx[g]], reverse=True)[:3]
            rows.append({"gw": g, "options": [_player(game, p, g, tc[p][idx[g]]) for p in mine]})
        best_week = max(rows, key=lambda r: r["options"][0]["points"]) if rows else None
        others = sorted((p for p in proj if p not in squad and game.players[p]["element_type"] != 1
                         and game.selectable(game.players[p])), key=lambda p: tc[p][idx[gw]], reverse=True)[:3]
        result.update({"by_week": rows, "best": best_week,
                       "not_owned": [_player(game, p, gw, tc[p][idx[gw]]) for p in others]})
    return result

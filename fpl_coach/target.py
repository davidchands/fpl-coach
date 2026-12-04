"""Points-target simulator: how likely is a lineup to reach, say, 70 points?

Expected points say what a team scores on average; a target is about the whole
range of outcomes. Each gameweek is played out thousands of times:

- whether each player starts, comes off the bench or doesn't play (minutes record, injuries),
- goals and assists drawn from his expected goals and assists against that opponent,
- clean sheets and goals conceded drawn once per TEAM, so a defence keeps (or
  loses) a clean sheet together, the way real FPL scores move together,
- saves, defensive-contribution points, bonus and bookings.

Each player's simulated average is then scaled to match his projection, so the
simulator and the rest of the tool always agree on the average; the simulator
adds the spread around it. Same-team attacking returns aren't linked, and auto-
subs aren't modelled, so treat the percentages as good guides, not exact odds.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict

from . import research as R
from .analysis import DC_THRESHOLD, POSITIONS, Game, _poisson_at_least, availability, project, reliability

SIMULATIONS = 3000


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, int(rng.gauss(lam, math.sqrt(lam)) + 0.5))
    limit, k, prod = math.exp(-lam), 0, rng.random()
    while prod > limit:
        k += 1
        prod *= rng.random()
    return k


def _player_params(p: dict, game: Game, fx: dict) -> dict:
    pos = POSITIONS[p["element_type"]]
    starts = p.get("starts") or 0
    share = min(1.0, (p.get("minutes") or 0) / (starts * 90)) if starts else 1.0
    att, dfn = game.attack_mult(fx), game.defence_mult(fx)

    def stat(key: str) -> float:
        return game.shrunk(p, key) * share if p.get(key) is not None else 0.0

    dc_p = 0.0
    if pos in DC_THRESHOLD and p.get("defensive_contribution_per_90") is not None:
        dc_p = _poisson_at_least(stat("defensive_contribution_per_90"), DC_THRESHOLD[pos])
    return {
        "pos": pos,
        "xg": stat("expected_goals_per_90") * att,
        "xa": stat("expected_assists_per_90") * att,
        "xgc": (game.shrunk(p, "expected_goals_conceded_per_90") if p.get("expected_goals_conceded_per_90") is not None else 1.3) * dfn,
        "saves": stat("saves_per_90"),
        "dc": dc_p,
        "bonus": min(2.0, (p.get("bonus") or 0) / starts) if starts else 0.0,
        "yc": R.booking_rate(p) * 0.6,
        "start": reliability(p, game),
        "avail": availability(p),
    }


def simulate_players(game: Game, ids: list[int], gw: int, n: int = SIMULATIONS, seed: int = 7) -> dict[int, list[float]]:
    """Simulated points for each player in `ids` for gameweek `gw`, scaled to his projection."""
    rng = random.Random(seed * 1000 + gw)
    s = game.scoring
    out: dict[int, list[float]] = {}
    plan = {}
    for pid in ids:
        p = game.players[pid]
        fixtures = game.fixtures_for(p["team"], gw)
        params = [(_player_params(p, game, fx), fx) for fx in fixtures]
        if gw == game.next_gw and pid in game.overrides:  # your own team news (--doubt / --out)
            for par, _ in params:
                par["avail"] *= game.overrides[pid]
        plan[pid] = (p, params)

    # Shared per-team goals conceded, one draw per (team, fixture) per simulation.
    team_fx = {}
    for pid, (p, fxs) in plan.items():
        for k, (par, fx) in enumerate(fxs):
            key = (p["team"], k)
            if key not in team_fx or par["pos"] == "GKP":
                team_fx[key] = par["xgc"]
    conceded = {key: [_poisson(rng, lam) for _ in range(n)] for key, lam in team_fx.items()}

    for pid, (p, fxs) in plan.items():
        samples = [0.0] * n
        for k, (par, _fx) in enumerate(fxs):
            pos = par["pos"]
            team_c = conceded[(p["team"], k)]
            for i in range(n):
                if rng.random() > par["avail"]:
                    continue
                if rng.random() < par["start"]:
                    mins_frac, pts = 1.0, s["long_play"]
                    full = True
                elif rng.random() < 0.5:
                    mins_frac, pts, full = 0.25, s.get("short_play", 1), False
                else:
                    continue
                goals = _poisson(rng, par["xg"] * mins_frac)
                assists = _poisson(rng, par["xa"] * mins_frac)
                pts += goals * s["goals_scored"][pos] + assists * s["assists"]
                if full:
                    c = team_c[i]
                    if c == 0:
                        pts += s["clean_sheets"][pos]
                    pts += s["goals_conceded"][pos] * (c // 2)
                    if pos == "GKP":
                        pts += s["saves"] * (_poisson(rng, par["saves"]) // 3)
                    elif rng.random() < par["dc"]:
                        pts += s["defensive_contribution"][pos]
                    # Bonus of 3, 2 or 1 with equal chances q, so the average is 6q;
                    # more likely when he scored or assisted.
                    b = min(2.0, par["bonus"] * (1.6 if goals + assists else 0.6))
                    q, u = b / 6, rng.random()
                    pts += 3 if u < q else 2 if u < 2 * q else 1 if u < 3 * q else 0
                if rng.random() < par["yc"]:
                    pts -= 1
                samples[i] += pts
        # Match the simulator's average to the projection (which also includes form).
        target_mean = project(p, game, [gw])[0]
        mean = sum(samples) / n if n else 0.0
        if mean > 0:
            f = target_mean / mean
            samples = [x * f for x in samples]
        out[pid] = samples
    return out


def team_totals(samples: dict[int, list[float]], xi: list[int], captain: int, hit: int = 0) -> list[float]:
    n = len(next(iter(samples.values()))) if samples else 0
    return [sum(samples[pid][i] for pid in xi) + samples[captain][i] - hit for i in range(n)]


def chance(totals: list[float], target: float) -> float:
    return sum(1 for t in totals if t >= target) / len(totals) if totals else 0.0


def summary(totals: list[float], target: float | None = None) -> dict:
    srt = sorted(totals)
    n = len(srt)
    pick = lambda q: round(srt[min(n - 1, int(q * n))], 1) if n else 0.0  # noqa: E731
    out = {"mean": round(sum(srt) / n, 1) if n else 0.0, "p10": pick(0.10), "median": pick(0.5), "p90": pick(0.90)}
    if target is not None:
        out["chance"] = round(chance(totals, target), 3)
    return out


def best_captain_for_target(samples: dict[int, list[float]], xi: list[int], candidates: list[int],
                            target: float, hit: int = 0) -> tuple[int, float]:
    best, best_p = candidates[0], -1.0
    for c in candidates:
        pr = chance(team_totals(samples, xi, c, hit), target)
        if pr > best_p + 1e-9:
            best, best_p = c, pr
    return best, best_p


def ceiling(game: Game, squad_ids: list[int], bank: float, gws: list[int], target: float) -> dict:
    """What's the most ANY squad could expect with this budget? Builds the best 15 for the
    coming weeks (as a Wildcard would), then compares it with the current squad, so a points
    target can be judged against what's actually achievable."""
    from .chips import build_squad
    from .planner import squad_value, weekly_xi, xi_ids

    proj = {p["id"]: project(p, game, gws) for p in game.players.values()
            if game.selectable(p) or p["id"] in squad_ids}
    pool: dict[int, list[int]] = defaultdict(list)
    for pid in proj:
        if game.selectable(game.players[pid]):
            pool[game.players[pid]["element_type"]].append(pid)
    pool = {et: sorted(v, key=lambda pid: sum(proj[pid]), reverse=True)[:40] for et, v in pool.items()}
    budget = sum(game.players[pid]["now_cost"] for pid in squad_ids) + round(bank * 10)
    best = build_squad(game, budget, lambda s: squad_value(s, game, proj), pool, start=squad_ids)
    best_weeks, now_weeks = weekly_xi(best, game, proj), weekly_xi(squad_ids, game, proj)
    xi, cap = xi_ids(best, game, proj, 0)
    samples = simulate_players(game, best, gws[0])
    return {
        "best_avg": round(sum(best_weeks) / len(best_weeks), 1),
        "current_avg": round(sum(now_weeks) / len(now_weeks), 1),
        "best_chance_next": round(chance(team_totals(samples, xi, cap), target), 3),
        "weeks_best_over_target": sum(1 for w in best_weeks if w >= target),
        "weeks": len(best_weeks),
        "best_squad": sorted(game.players[pid]["web_name"] for pid in best),
    }

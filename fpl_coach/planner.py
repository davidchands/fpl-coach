"""Gameweek planner: which transfers to make, then who to start and captain, and why.

The planner aims for consistent points, not one lucky week:

- It plans over at least PLAN_MIN_HORIZON gameweeks, so a transfer that helps
  next week but hurts the weeks after is seen for what it is.
- Decisions use confidence-adjusted projections (see `analysis.risk_adjusted`):
  proven starters whose points are backed by underlying stats are preferred
  over hot streaks and small samples.
- A squad is valued by what it would actually score: the best legal XI plus
  captain in every gameweek, a little for the bench, later weeks discounted.
- Weeks in which the new squad would score LESS than your current one are
  penalised on top (DOWNSIDE), so the plan avoids "great now, bad later" moves.

The search tries every single transfer, every pair (finds "downgrade X to afford
Y" moves), then extends greedily. Hits are only taken when the gain clearly
beats the -4, and an unused free transfer has value because it rolls over.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations

from . import research as R
from .analysis import (
    DC_THRESHOLD,
    HIT_COST,
    MAX_PER_CLUB,
    POSITIONS,
    Game,
    _poisson_at_least,
    availability,
    confidence,
    confidence_label,
    project,
    reliability,
    risk_adjusted,
)

FORMATIONS = [(d, m, f) for d in range(3, 6) for m in range(2, 6) for f in range(1, 4) if d + m + f == 10]

PLAN_MIN_HORIZON = 6    # always look at least this many gameweeks ahead when planning transfers
DISCOUNT = 0.85         # weight of each gameweek relative to the one before
BENCH_WEIGHT = 0.1      # bench points matter a little (injury cover)
DOWNSIDE = 1.0          # extra penalty per point a week gets WORSE than your current squad
HIT_MARGIN = 2.0        # a hit must beat -4 by at least this much (projections are noisy)
ROLL_VALUE = 1.5        # value of saving a free transfer for next week
CANDIDATES_PER_POS = 25
PAIR_SHORTLIST = 10
MAX_FREE_TRANSFERS = 5
TARGET_WEIGHT = 10.0    # in target mode: points of plan value per 100% chance of hitting the target
TARGET_WEEKS = 3        # weeks used to compare plans on their chance of hitting the target
STICK_MARGIN = 2.0      # a new plan must beat the plan from your last run by this much to replace it
WAIT_MARGIN = 0.5       # waiting a week must beat transferring now by this much (stops endless postponing)
PRICE_WAIT_COST = 0.3   # rough cost of waiting when the player you want is about to rise (or yours to fall)


@dataclass
class PlannedTransfer:
    out: str
    out_team: str
    price_out: float
    into: str
    into_team: str
    price_in: float
    position: str
    out_reasons: list[str] = field(default_factory=list)
    in_reasons: list[str] = field(default_factory=list)
    weekly: list[dict] = field(default_factory=list)   # [{gw, out, in, fixture_out, fixture_in}]
    summary: str = ""
    warning: str = ""
    confidence: str = ""
    cautions: list[str] = field(default_factory=list)
    out_id: int = 0
    in_id: int = 0


@dataclass
class GameweekPlan:
    gw: int
    transfers: list[PlannedTransfer]
    hits: int
    hit_cost: int
    free_transfers_used: int
    bank_after: float
    formation: str
    starting: list[dict]          # [{name, team, position, xpts, confidence}]
    bench: list[dict]
    captain: str
    vice: str
    expected_points: float        # next GW incl. captain, after transfers and hits
    expected_points_no_transfers: float
    horizon_gain: float           # discounted, confidence-adjusted points gained, after hits
    reasoning: list[str] = field(default_factory=list)
    final_squad: list[int] = field(default_factory=list)
    impact: list[dict] = field(default_factory=list)   # [{gw, before, after, chance_before, chance_after}]
    captain_reason: str = ""
    target: float | None = None
    target_outlook: dict = field(default_factory=dict)  # next GW: mean, p10, median, p90, chance
    captain_views: dict = field(default_factory=dict)   # when stats-only and form-only views pick different captains
    stability: list[str] = field(default_factory=list)  # how this plan relates to the one from your last run
    deferred: list[PlannedTransfer] = field(default_factory=list)  # good moves that are better made next week
    timing: list[str] = field(default_factory=list)     # why each deferred move should wait
    planned_moves: list = field(default_factory=list)   # [(out_id, in_id)] the full plan, now + deferred


# ---------------------------------------------------------------------------
# Lineup maths on plain numbers (fast, used thousands of times per search)
# ---------------------------------------------------------------------------
def _best_xi(players: list[tuple[int, float]]) -> tuple[float, tuple[int, int, int], float]:
    """players: (element_type, points). Returns (XI points incl. captain, formation, bench points)."""
    by_pos: dict[int, list[float]] = defaultdict(list)
    for et, pts in players:
        by_pos[et].append(pts)
    for v in by_pos.values():
        v.sort(reverse=True)
    gk, d, m, f = by_pos[1], by_pos[2], by_pos[3], by_pos[4]
    total = sum(pts for _, pts in players)
    best, best_form = -1.0, (4, 4, 2)
    for nd, nm, nf in FORMATIONS:
        if len(d) < nd or len(m) < nm or len(f) < nf or not gk:
            continue
        outfield = d[:nd] + m[:nm] + f[:nf]
        score = gk[0] + sum(outfield) + max(outfield)  # captain doubles the best outfielder
        if score > best:
            best, best_form = score, (nd, nm, nf)
    if best < 0:
        return 0.0, best_form, 0.0
    captain = max(d[: best_form[0]] + m[: best_form[1]] + f[: best_form[2]])
    bench = total - (best - captain)
    return best, best_form, bench


def weekly_xi(squad: list[int], game: Game, proj: dict[int, list[float]]) -> list[float]:
    n = len(proj[squad[0]]) if squad else 0
    return [_best_xi([(game.players[pid]["element_type"], proj[pid][i]) for pid in squad])[0] for i in range(n)]


def xi_ids(squad: list[int], game: Game, proj: dict[int, list[float]], week: int) -> tuple[list[int], int]:
    """Best XI (ids) and the highest-projected outfield player as captain, for one week."""
    _, (nd, nm, nf), _ = _best_xi([(game.players[pid]["element_type"], proj[pid][week]) for pid in squad])
    by_pos: dict[int, list[int]] = defaultdict(list)
    for pid in squad:
        by_pos[game.players[pid]["element_type"]].append(pid)
    for v in by_pos.values():
        v.sort(key=lambda pid: proj[pid][week], reverse=True)
    xi = by_pos[1][:1] + by_pos[2][:nd] + by_pos[3][:nm] + by_pos[4][:nf]
    cap = max((pid for pid in xi if game.players[pid]["element_type"] != 1), key=lambda pid: proj[pid][week])
    return xi, cap


def squad_value(squad: list[int], game: Game, proj: dict[int, list[float]],
                baseline: list[float] | None = None) -> float:
    """Discounted best-XI points over the horizon, a little for the bench, minus a
    penalty for every week that scores below `baseline` (the current squad)."""
    n = len(proj[squad[0]]) if squad else 0
    value = 0.0
    for i in range(n):
        xi, _, bench = _best_xi([(game.players[pid]["element_type"], proj[pid][i]) for pid in squad])
        w = DISCOUNT**i
        value += w * (xi + BENCH_WEIGHT * bench)
        if baseline is not None and xi < baseline[i]:
            value -= w * DOWNSIDE * (baseline[i] - xi)
    return value


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
def _legal(squad: list[int], game: Game, budget_left: int) -> bool:
    if budget_left < 0:
        return False
    clubs: dict[int, int] = defaultdict(int)
    for pid in squad:
        clubs[game.players[pid]["team"]] += 1
    return max(clubs.values()) <= MAX_PER_CLUB


def plan_gameweek(
    game: Game,
    squad_ids: list[int],
    bank: float,
    free_transfers: int,
    gws: list[int],
    max_hits: int = 1,
    target: float | None = None,
    prior_moves: list[tuple[int, int]] | None = None,
) -> GameweekPlan:
    """Best transfers + XI + captain for the next gameweek.

    prior_moves: the transfers suggested by your last run for this same gameweek ([] if it said
    to hold). They are kept unless today's best plan beats them by STICK_MARGIN points."""
    if gws and len(gws) < PLAN_MIN_HORIZON:
        gws = [g for g in range(gws[0], gws[0] + PLAN_MIN_HORIZON) if g <= game.last_gw]

    plain: dict[int, list[float]] = {}
    safe: dict[int, list[float]] = {}

    def ensure(pid: int) -> None:
        if pid not in safe:
            plain[pid] = project(game.players[pid], game, gws)
            safe[pid] = risk_adjusted(game.players[pid], game, gws)

    for pid in squad_ids:
        ensure(pid)

    def discounted(pid: int) -> float:
        ensure(pid)
        return sum((DISCOUNT**i) * x for i, x in enumerate(safe[pid]))

    pool: dict[int, list[int]] = defaultdict(list)
    for cand in game.players.values():
        if cand["id"] in squad_ids or not game.selectable(cand):
            continue
        pool[cand["element_type"]].append(cand["id"])
    for et in pool:
        pool[et].sort(key=discounted, reverse=True)
        pool[et] = pool[et][:CANDIDATES_PER_POS]

    bank10 = round(bank * 10)
    cost = {pid: game.players[pid]["now_cost"] for pid in set(squad_ids) | {c for v in pool.values() for c in v}}
    baseline = weekly_xi(squad_ids, game, safe)
    base_value = squad_value(squad_ids, game, safe, baseline)

    def value_of(squad: list[int]) -> float:
        return squad_value(squad, game, safe, baseline)

    def apply(squad: list[int], moves: list[tuple[int, int]]) -> tuple[list[int], int]:
        outs = {o for o, _ in moves}
        new = [pid for pid in squad if pid not in outs] + [i for _, i in moves]
        return new, bank10 - sum(cost[i] - cost[o] for o, i in moves)

    best_by_k: dict[int, tuple[float, list[tuple[int, int]]]] = {0: (base_value, [])}
    max_k = min(MAX_FREE_TRANSFERS, max(free_transfers, 0) + max_hits)

    if max_k >= 1:
        for out in squad_ids:
            for cand in pool[game.players[out]["element_type"]]:
                new, left = apply(squad_ids, [(out, cand)])
                if _legal(new, game, left):
                    v = value_of(new)
                    if v > best_by_k.get(1, (-1e9, []))[0]:
                        best_by_k[1] = (v, [(out, cand)])

    if max_k >= 2:
        shortlist = {}
        for out in squad_ids:
            et = game.players[out]["element_type"]
            ranked = pool[et][:PAIR_SHORTLIST]
            cheap = sorted(pool[et], key=lambda c: discounted(c) / max(cost[c], 1), reverse=True)[:4]
            shortlist[out] = list(dict.fromkeys(ranked + cheap))
        for o1, o2 in combinations(squad_ids, 2):
            for c1 in shortlist[o1]:
                for c2 in shortlist[o2]:
                    if c1 == c2:
                        continue
                    new, left = apply(squad_ids, [(o1, c1), (o2, c2)])
                    if _legal(new, game, left):
                        v = value_of(new)
                        if v > best_by_k.get(2, (-1e9, []))[0]:
                            best_by_k[2] = (v, [(o1, c1), (o2, c2)])

    for k in range(3, max_k + 1):
        if k - 1 not in best_by_k:
            break
        _, moves = best_by_k[k - 1]
        current, _ = apply(squad_ids, moves)
        used_out = {o for o, _ in moves}
        for out in squad_ids:
            if out in used_out:
                continue
            for cand in pool[game.players[out]["element_type"]]:
                if cand in current:
                    continue
                trial = moves + [(out, cand)]
                new, left = apply(squad_ids, trial)
                if _legal(new, game, left):
                    v = value_of(new)
                    if v > best_by_k.get(k, (-1e9, []))[0]:
                        best_by_k[k] = (v, trial)

    def score_of(value: float, k: int) -> float:
        hits = max(0, k - free_transfers)
        saved = max(0, min(free_transfers, MAX_FREE_TRANSFERS - 1) - k)
        return value - hits * (HIT_COST + HIT_MARGIN) + saved * ROLL_VALUE

    def score(k: int) -> float:
        return score_of(best_by_k[k][0], k)

    target_cache: dict[tuple[int, int], list[float]] = {}

    def target_chance(squad: list[int], hits: int) -> float:
        """Average chance of reaching the target over the next few weeks."""
        from . import target as T
        probs = []
        for w in range(min(TARGET_WEEKS, len(gws))):
            xi, cap = xi_ids(squad, game, safe, w)
            need = [pid for pid in xi if (pid, gws[w]) not in target_cache]
            if need:
                for pid, smp in T.simulate_players(game, need, gws[w]).items():
                    target_cache[(pid, gws[w])] = smp
            samples = {pid: target_cache[(pid, gws[w])] for pid in xi}
            probs.append(T.chance(T.team_totals(samples, xi, cap, hits * HIT_COST if w == 0 else 0), target))
        return sum(probs) / len(probs) if probs else 0.0

    def total_score(value: float, moves_: list[tuple[int, int]]) -> float:
        k = len(moves_)
        base = score_of(value, k)
        if target is None:
            return base
        squad, _ = apply(squad_ids, moves_)
        for pid in squad:
            ensure(pid)
        return base + TARGET_WEIGHT * target_chance(squad, max(0, k - free_transfers))

    def score_with_target(k: int) -> float:
        return total_score(*best_by_k[k])

    chosen = max((k for k in best_by_k if k <= max_k), key=score_with_target)
    value, moves = best_by_k[chosen]

    # --- Stability: keep last run's plan unless today's is clearly better.
    stability: list[str] = []
    name = lambda pid: game.players[pid]["web_name"]  # noqa: E731
    describe = lambda ms: ", ".join(f"{name(o)} → {name(i)}" for o, i in ms) or "no transfer"  # noqa: E731
    if prior_moves is not None:
        squad_set = set(squad_ids)
        done = [(o, i) for o, i in prior_moves if o not in squad_set and i in squad_set]
        todo = [(o, i) for o, i in prior_moves if (o, i) not in done]
        problem = ""
        for o, i in todo:
            if o not in game.players or i not in game.players:
                problem = "a player in it is no longer in the game"
            elif o not in squad_set:
                problem = f"{name(o)} is no longer in your squad"
            elif i in squad_set:
                problem = f"you already own {name(i)}"
            elif not game.selectable(game.players[i]):
                problem = f"{name(i)} is now unavailable"
            elif game.players[o]["element_type"] != game.players[i]["element_type"]:
                problem = "the positions no longer match"
            if problem:
                break
        if not problem and todo:
            for o, i in todo:
                cost.setdefault(i, game.players[i]["now_cost"])
                cost.setdefault(o, game.players[o]["now_cost"])
                ensure(i)
            new, left_ = apply(squad_ids, todo)
            if not _legal(new, game, left_):
                problem = "it no longer fits your budget or the 3-per-club rule"
        if done:
            stability.append(f"Already done from your last plan: {describe(done)}.")
        if problem:
            stability.append(f"Last run's plan ({describe(todo)}) isn't possible any more: {problem}.")
        elif sorted(todo) != sorted(moves) and len(todo) <= max_k:
            new, _ = apply(squad_ids, todo)
            prior_value = value_of(new)
            gain = total_score(value, moves) - total_score(prior_value, todo)
            if gain < STICK_MARGIN:
                stability.append(
                    f"Kept the plan from your last run ({describe(todo)}). Today's best alternative "
                    f"({describe(moves)}) is only {gain:+.1f} points better over the coming weeks, below the "
                    f"{STICK_MARGIN:.0f}-point bar for changing plans.")
                value, moves = prior_value, todo
            else:
                stability.append(
                    f"Plan changed since your last run: {describe(todo)} → {describe(moves)}, "
                    f"{gain:+.1f} points better over the coming weeks (the bar for changing is "
                    f"{STICK_MARGIN:.0f}).")
        elif todo or prior_moves == []:
            stability.append("Same plan as your last run.")
    # --- Timing: is each move better made now, or after this gameweek?
    planned_moves = list(moves)
    deferred_moves, timing = _timing_check(game, squad_ids, moves, free_transfers, safe, plain, baseline, gws,
                                           apply, ensure)
    moves = [m for m in moves if m not in deferred_moves]

    chosen = len(moves)
    hits = max(0, chosen - free_transfers)
    final_squad, left = apply(squad_ids, moves)
    for pid in final_squad:
        ensure(pid)

    lineup = _lineup_details(final_squad, game, plain, safe, gws[0] if gws else 0)
    before_weeks = weekly_xi(squad_ids, game, plain)
    after_weeks = weekly_xi(final_squad, game, plain)
    if hits and after_weeks:
        after_weeks[0] -= hits * HIT_COST
    impact = [{"gw": g, "before": round(b, 1), "after": round(a, 1)} for g, b, a in zip(gws, before_weeks, after_weeks)]

    outlook = {}
    if target is not None and gws:
        from . import target as T
        for w, row in enumerate(impact):
            union = sorted(set(squad_ids) | set(final_squad))
            samples = T.simulate_players(game, union, gws[w])
            xb, cb = xi_ids(squad_ids, game, plain, w)
            xa, ca = xi_ids(final_squad, game, plain, w)
            if w == 0:
                # Captain for the target: whoever gives the best chance of reaching it (top 3 candidates).
                ids = {game.players[pid]["web_name"]: pid for pid in final_squad}
                xa = [ids[p["name"]] for p in lineup["starting"]]
                cands = sorted((pid for pid in xa if game.players[pid]["element_type"] != 1),
                               key=lambda pid: safe[pid][0], reverse=True)[:3]
                ca, best_p = T.best_captain_for_target(samples, xa, cands, target, hits * HIT_COST)
                if game.players[ca]["web_name"] != lineup["captain"]:
                    old = lineup["captain"]
                    lineup["vice"] = old
                    lineup["captain"] = game.players[ca]["web_name"]
                    cp = game.players[ca]
                    conf, _ = confidence(cp, game)
                    lineup["captain_reason"] = (
                        f"{cp['web_name']}: {plain[ca][0]:.1f} projected pts, {fixture_text(game, cp['team'], gws[0])}, "
                        f"{confidence_label(conf)} confidence; chosen over {old} because he gives your "
                        f"{target:.0f}-point target the best chance ({best_p * 100:.0f}%): higher ceiling")
                    lineup["expected"] = round(sum(plain[pid][0] for pid in xa) + plain[ca][0], 1)
                outlook = T.summary(T.team_totals(samples, xa, ca, hits * HIT_COST), target)
            row["chance_before"] = round(T.chance(T.team_totals(samples, xb, cb), target), 3)
            row["chance_after"] = round(T.chance(T.team_totals(samples, xa, ca, hits * HIT_COST if w == 0 else 0), target), 3)

    reasoning = []
    if not moves:
        reasoning.append("No transfer adds enough over the coming weeks, so save your free transfer "
                         "(you'll have more flexibility next week).")
    else:
        worse = [r for r in impact if r["after"] < r["before"] - 0.5]
        better = [r for r in impact if r["after"] > r["before"] + 0.5]
        reasoning.append(f"Better than your current team in {len(better)} of the next {len(impact)} gameweeks"
                         + (", worse in none." if not worse else
                            f"; slightly worse in {', '.join('GW' + str(r['gw']) for r in worse)}."))
        total = sum(r["after"] - r["before"] for r in impact)
        reasoning.append(f"About {total:+.1f} expected points over GW{gws[0]}–{gws[-1]}"
                         + (f" after the -{hits * HIT_COST} hit." if hits else "."))
        if hits:
            reasoning.append(f"The hit is worth it: the gain beats -{hits * HIT_COST} by more than {HIT_MARGIN:.0f} "
                             "points even after shading down uncertain projections.")
        unused = free_transfers - len(moves)
        if unused > 0:
            reasoning.append(f"Keeps {unused} free transfer(s) for next week.")

    spent = {o: cost[i] - cost[o] for o, i in planned_moves}
    transfers = [explain_transfer(game, o, i, plain, gws, cost, spent, planned_moves) for o, i in moves]
    for t, (o, i) in zip(transfers, moves):
        t.out_id, t.in_id = o, i
    deferred = [explain_transfer(game, o, i, plain, gws, cost, spent, planned_moves) for o, i in deferred_moves]
    for t, (o, i) in zip(deferred, deferred_moves):
        t.out_id, t.in_id = o, i
    if deferred_moves and not moves:
        reasoning = [f"Hold this week: the best transfer{'s are' if len(deferred_moves) > 1 else ' is'} better "
                     f"made after GW{gws[0]} (see below)."]

    return GameweekPlan(
        gw=gws[0] if gws else 0,
        transfers=transfers,
        hits=hits,
        hit_cost=hits * HIT_COST,
        free_transfers_used=min(len(moves), free_transfers),
        bank_after=left / 10,
        formation=lineup["formation"],
        starting=lineup["starting"],
        bench=lineup["bench"],
        captain=lineup["captain"],
        vice=lineup["vice"],
        expected_points=round(lineup["expected"] - hits * HIT_COST, 1),
        expected_points_no_transfers=round(before_weeks[0], 1) if before_weeks else 0.0,
        horizon_gain=round(value - base_value - hits * HIT_COST, 1),
        reasoning=reasoning,
        final_squad=final_squad,
        impact=impact,
        captain_reason=lineup["captain_reason"],
        target=target,
        target_outlook=outlook,
        captain_views=lineup.get("captain_views", {}),
        stability=stability,
        deferred=deferred,
        timing=timing,
        planned_moves=[list(m) for m in planned_moves],
    )


# ---------------------------------------------------------------------------
# Explanations
# ---------------------------------------------------------------------------
def fixture_text(game: Game, team: int, gw: int) -> str:
    fx = game.fixtures_for(team, gw)
    if not fx:
        return "blank"
    return "+".join(
        (game.team_short(f["opp"]) if f["home"] else game.team_short(f["opp"]).lower()) + f"({f['fdr']})" for f in fx
    )


def explain_transfer(game: Game, out_id: int, in_id: int, proj: dict[int, list[float]], gws: list[int],
                     cost: dict[int, int], spent: dict[int, int], moves: list[tuple[int, int]]) -> PlannedTransfer:
    po, pi = game.players[out_id], game.players[in_id]
    pos = POSITIONS[po["element_type"]]
    played = max(game.finished_gws, 1)

    # Why he goes
    out_r = []
    if po.get("news"):
        out_r.append(po["news"])
    elif availability(po) < 1:
        out_r.append(f"{int(availability(po) * 100)}% chance of playing")
    starts = po.get("starts") or 0
    if reliability(po, game) < 0.5:
        out_r.append(f"started only {starts} of {max(played, starts)} games")
    form_o = float(po.get("form") or 0)
    if form_o < 2.5 and game.finished_gws >= 4 and availability(po) == 1:
        out_r.append(f"form {form_o:.1f}")
    fdrs = [f["fdr"] for g in gws[:4] for f in game.fixtures_for(po["team"], g)]
    if fdrs and sum(fdrs) / len(fdrs) >= 3.5:
        out_r.append("tough fixtures: " + " ".join(fixture_text(game, po["team"], g) for g in gws[:4]))
    if gws and not game.fixtures_for(po["team"], gws[0]):
        out_r.append(f"no match in GW{gws[0]}")
    for gw, why in R.unavailable_gws(po).items():
        if gw in gws:
            out_r.append(f"misses GW{gw}: {why}")
    if any(R.ban_risk(po, game.team_played(po["team"]), len(gws))):
        out_r.append("on 4 yellow cards: one booking from a ban")
    if R.price_trend(po) <= -R.PRICE_SOON:
        out_r.append(R.price_note(po) + ": selling now protects your budget")
    _, note_o = confidence(po, game)
    if "cool off" in note_o:
        out_r.append("his points have been running ahead of his underlying stats")
    strong = any(k in r for r in out_r for k in ("injur", "chance of playing", "started only", "form ",
                                                    "tough fixtures", "no match", "misses", "yellow", "suspend"))
    if not strong:
        out_r.insert(0, f"projected only {sum(proj[out_id]):.1f} pts over GW{gws[0]}–{gws[-1]} "
                        f"({sum(proj[out_id]) / max(len(gws), 1):.1f} a week)")

    # Why his replacement comes in
    in_r = []
    form_i = float(pi.get("form") or 0)
    if form_i >= 4:
        in_r.append(f"form {form_i:.1f}")
    s_i = pi.get("starts") or 0
    if reliability(pi, game) >= 0.9:
        in_r.append(f"nailed: started {s_i} of {max(played, s_i)} games")
    xg, xa = pi.get("expected_goals_per_90"), pi.get("expected_assists_per_90")
    prior_g = game.priors.get((pi["element_type"], "expected_goals_per_90"))
    prior_a = game.priors.get((pi["element_type"], "expected_assists_per_90"))
    if xg is not None and prior_g and float(xg) >= 1.5 * prior_g and float(xg) >= 0.15:
        in_r.append(f"{float(xg):.2f} xG per 90 ({float(xg) / prior_g:.1f}x the average {pos.lower()})")
    if xa is not None and prior_a and float(xa) >= 1.5 * prior_a and float(xa) >= 0.12:
        in_r.append(f"{float(xa):.2f} xA per 90")
    if pos in ("GKP", "DEF") and pi.get("expected_goals_conceded_per_90") is not None:
        cs = math.exp(-game.shrunk(pi, "expected_goals_conceded_per_90"))
        if cs >= 0.28:
            in_r.append(f"{cs * 100:.0f}% clean-sheet chance per game")
    if pos in DC_THRESHOLD and pi.get("defensive_contribution_per_90") is not None:
        dc = _poisson_at_least(game.shrunk(pi, "defensive_contribution_per_90"), DC_THRESHOLD[pos])
        if dc >= 0.35:
            in_r.append(f"earns defensive-contribution points in ~{dc * 100:.0f}% of games")
    fdrs_i = [f["fdr"] for g in gws[:4] for f in game.fixtures_for(pi["team"], g)]
    if fdrs_i and sum(fdrs_i) / len(fdrs_i) <= 2.75:
        in_r.append("good fixtures: " + " ".join(fixture_text(game, pi["team"], g) for g in gws[:4]))
    dgw = [g for g in gws if len(game.fixtures_for(pi["team"], g)) >= 2]
    if dgw:
        in_r.append("double gameweek in GW" + ", GW".join(map(str, dgw)))
    from .patterns import player_role
    role = player_role(pi, game)
    roles = R.set_pieces(pi)
    in_r.append("role: " + role + (" · " + ", ".join(roles) if roles else ""))
    if game.patterns is not None and gws:
        fx0 = game.fixtures_for(pi["team"], gws[0])
        if fx0:
            ch = game.patterns.totw_chance(pi, fx0[0])
            gp = game.patterns.groups.get("ATT" if pi["element_type"] >= 3 else "DEF")
            if ch is not None and gp and gp.model:
                ratio = ch / gp.model.base_rate
                if ratio >= 1.3:
                    in_r.append(f"fits the Team-of-the-Week pattern: {ch * 100:.0f}% chance next GW "
                                f"({ratio:.1f}x a typical starter)")
            vuln = game.patterns.opponent_vulnerability(fx0[0]["opp"], pi["element_type"])
            if vuln and vuln >= 1.2:
                pos_name = {1: "goalkeepers", 2: "defenders", 3: "midfielders", 4: "forwards"}[pi["element_type"]]
                in_r.append(f"next opponent {game.team_short(fx0[0]['opp'])} gives away {vuln:.1f}x the average "
                            f"FPL points to {pos_name}")
    style_cautions = []
    if game.tactics is not None and gws:
        fx0 = game.fixtures_for(pi["team"], gws[0])
        if fx0:
            good, bad = game.tactics.matchup_notes(pi, fx0[0], game.team_short)
            in_r.extend(good)
            style_cautions.extend(bad)
    rec = game.recent.get(in_id)
    if rec and rec.get("gws") and rec.get("minutes", 0) >= R.RECENT_MIN_MINUTES:
        g_, a_ = rec.get("expected_goals", 0), rec.get("expected_assists", 0)
        if g_ + a_ >= 0.8:
            in_r.append(f"last {int(rec['gws'])} GWs: {g_:.1f} xG + {a_:.1f} xA, {int(rec.get('starts', 0))} starts")
    if R.price_trend(pi) >= R.PRICE_SOON:
        in_r.append(R.price_note(pi) + ": buy before the deadline")
    conf, note_i = confidence(pi, game)
    cautions = list(style_cautions)
    for part in filter(None, note_i.split("; ")):
        (cautions if ("cool off" in part or "small sample" in part) else in_r).append(part)
    if availability(pi) < 1:
        cautions.append(pi.get("news") or f"{int(availability(pi) * 100)}% chance of playing")
    if any(R.ban_risk(pi, game.team_played(pi["team"]), len(gws))):
        cautions.append("on 4 yellow cards: one booking from a one-match ban")
    for gw, why in R.unavailable_gws(pi).items():
        if gw in gws:
            cautions.append(f"misses GW{gw}: {why}")

    sel = float(pi.get("selected_by_percent") or 0)
    if sel and sel < 5:
        in_r.append(f"differential: {sel:.1f}% owned")
    diff = cost[in_id] - cost[out_id]
    if diff < 0:
        others = [game.players[i]["web_name"] for o, i in moves if o != out_id and spent.get(o, 0) > 0]
        in_r.append(f"saves £{-diff / 10:.1f}m" + (f", which helps pay for {', '.join(others)}" if others else ""))

    weekly = [
        {"gw": g, "out": proj[out_id][k], "in": proj[in_id][k],
         "fixture_out": fixture_text(game, po["team"], g), "fixture_in": fixture_text(game, pi["team"], g)}
        for k, g in enumerate(gws)
    ]
    better = sum(1 for w in weekly if w["in"] > w["out"] + 0.2)
    worse = [w for w in weekly if w["in"] < w["out"] - 0.5]
    tot_in, tot_out = sum(proj[in_id]), sum(proj[out_id])
    summary = (f"Projected {tot_in:.1f} pts vs {tot_out:.1f} over GW{gws[0]}–{gws[-1]}, "
               f"better in {better} of {len(weekly)} weeks.")
    warning = ""
    if worse:
        warning = "Weaker in " + ", ".join(f"GW{w['gw']} ({w['fixture_in']})" for w in worse) + ", but ahead overall."

    return PlannedTransfer(
        out=po["web_name"], out_team=game.team_short(po["team"]), price_out=cost[out_id] / 10,
        into=pi["web_name"], into_team=game.team_short(pi["team"]), price_in=cost[in_id] / 10,
        position=pos, out_reasons=out_r, in_reasons=in_r, weekly=weekly,
        summary=summary, warning=warning, confidence=confidence_label(conf), cautions=cautions,
    )


def _split_value(now_squad: list[int], later_squad: list[int], game: Game, proj: dict[int, list[float]],
                 baseline: list[float]) -> float:
    """Like squad_value, but the first week is played with now_squad and later weeks with later_squad."""
    n = len(baseline)
    value = 0.0
    for i in range(n):
        squad = now_squad if i == 0 else later_squad
        xi, _, bench = _best_xi([(game.players[pid]["element_type"], proj[pid][i]) for pid in squad])
        w = DISCOUNT**i
        value += w * (xi + BENCH_WEIGHT * bench)
        if xi < baseline[i]:
            value -= w * DOWNSIDE * (baseline[i] - xi)
    return value


def _transfer_bank(free_transfers: int, now: int, later: int) -> tuple[int, float]:
    """Hits paid, and free transfers left two weeks from now, when making `now` moves this week and
    `later` moves next week."""
    hits_now = max(0, now - free_transfers)
    ft_next = min(MAX_FREE_TRANSFERS, max(0, free_transfers - now) + 1)
    hits_later = max(0, later - ft_next)
    ft_after = min(MAX_FREE_TRANSFERS, max(0, ft_next - later) + 1)
    return hits_now + hits_later, ft_after


def _timing_check(game: Game, squad: list[int], moves: list[tuple[int, int]], free_transfers: int,
                  safe: dict, plain: dict, baseline: list[float], gws: list[int], apply, ensure):
    """Postpone a move to next week when that is clearly at least as good as making it now.

    Waiting keeps the player you'd sell for this gameweek (good if his fixture is better), can avoid a
    hit (next week brings another free transfer), and costs a little if prices are about to move."""
    if not moves or len(gws) < 2:
        return [], []
    for o, i in moves:
        ensure(o)
        ensure(i)
    full, _ = apply(squad, moves)

    def score(deferred: list[tuple[int, int]]) -> float:
        now_moves = [m for m in moves if m not in deferred]
        now_squad, left = apply(squad, now_moves)
        if not _legal(now_squad, game, left):
            return float("-inf")  # e.g. the postponed sale was paying for a purchase made now
        hits, ft_after = _transfer_bank(free_transfers, len(now_moves), len(deferred))
        price = 0.0
        for o, i in deferred:
            if R.price_trend(game.players[i]) >= R.PRICE_SOON:
                price += PRICE_WAIT_COST
            if R.price_trend(game.players[o]) <= -R.PRICE_SOON:
                price += PRICE_WAIT_COST
        return _split_value(now_squad, full, game, safe, baseline) - hits * HIT_COST + ROLL_VALUE * ft_after - price

    deferred: list[tuple[int, int]] = []
    best = score([])
    # Try the moves that help least this week first.
    for m in sorted(moves, key=lambda m: safe[m[1]][0] - safe[m[0]][0]):
        trial = score(deferred + [m])
        if trial >= best + WAIT_MARGIN:
            deferred.append(m)
            best = trial
    notes = []
    for o, i in deferred:
        po, pi = game.players[o], game.players[i]
        why = []
        if plain[o][0] > plain[i][0]:
            why.append(f"{po['web_name']} has the better GW{gws[0]} ({fixture_text(game, po['team'], gws[0])}: "
                       f"{plain[o][0]:.1f} vs {plain[i][0]:.1f} projected)")
        hits_now, _ = _transfer_bank(free_transfers, len(moves), 0)
        hits_wait, _ = _transfer_bank(free_transfers, len(moves) - len(deferred), len(deferred))
        if hits_wait < hits_now:
            why.append("waiting avoids a hit, because next week brings another free transfer")
        if not why:
            why.append(f"{po['web_name']} is the better pick for GW{gws[0]} once bench and captaincy are counted")
        notes.append(f"Wait with {po['web_name']} → {pi['web_name']} until after GW{gws[0]}: " + "; ".join(why)
                     + f". It's still the right move for GW{gws[1]} onwards.")
    return deferred, notes


def _captain_views(game: Game, ids: list[int], gw: int) -> dict:
    """Best captain by underlying stats alone and by recent form alone; {} when they agree."""
    if not ids or not gw or game.model != "blend":
        return {}
    picks = {}
    old = game.model
    try:
        for view, model in (("stats", "xg"), ("form", "form")):
            game.model = model
            pts = {pid: project(game.players[pid], game, [gw])[0] for pid in ids}
            best = max(pts, key=pts.get)
            picks[view] = {"name": game.players[best]["web_name"], "id": best, "points": round(pts[best], 1)}
    finally:
        game.model = old
    return picks if picks["stats"]["id"] != picks["form"]["id"] else {}


def _lineup_details(squad: list[int], game: Game, plain: dict[int, list[float]],
                    safe: dict[int, list[float]], gw: int) -> dict:
    """Pick the XI and captain on confidence-adjusted points; show plain projections."""
    rows = [(pid, game.players[pid]["element_type"], safe[pid][0] if safe[pid] else 0.0) for pid in squad]
    _, (nd, nm, nf), _ = _best_xi([(et, x) for _, et, x in rows])
    by_pos: dict[int, list[tuple[int, int, float]]] = defaultdict(list)
    for r in rows:
        by_pos[r[1]].append(r)
    for v in by_pos.values():
        v.sort(key=lambda r: r[2], reverse=True)
    xi = by_pos[1][:1] + by_pos[2][:nd] + by_pos[3][:nm] + by_pos[4][:nf]
    xi_ids = {r[0] for r in xi}
    bench = [r for r in by_pos[1] if r[0] not in xi_ids] + sorted(
        (r for r in rows if r[0] not in xi_ids and r[1] != 1), key=lambda r: r[2], reverse=True)
    caps = sorted((r for r in xi if r[1] != 1), key=lambda r: r[2], reverse=True)

    def nxt(pid: int) -> float:
        return plain[pid][0] if plain[pid] else 0.0

    def info(r):
        pl = game.players[r[0]]
        conf, _ = confidence(pl, game)
        return {"name": pl["web_name"], "team": game.team_short(pl["team"]), "position": POSITIONS[r[1]],
                "xpts": round(nxt(r[0]), 1), "confidence": confidence_label(conf)}

    reason = ""
    if caps:
        cap = caps[0][0]
        cp = game.players[cap]
        conf, _ = confidence(cp, game)
        reason = (f"{cp['web_name']}: {nxt(cap):.1f} projected pts, {fixture_text(game, cp['team'], gw)}, "
                  f"{confidence_label(conf)} confidence")
        outfield = [r for r in xi if r[1] != 1]
        top_plain = max(outfield, key=lambda r: nxt(r[0]))[0]
        if top_plain != cap:
            other = game.players[top_plain]
            reason += (f"; chosen over {other['web_name']} ({nxt(top_plain):.1f}) because his points are "
                       "more reliable")
    views = _captain_views(game, [r[0] for r in xi if r[1] != 1], gw) if caps else {}
    if views:
        chosen = game.players[caps[0][0]]["web_name"]
        st, fm = views["stats"], views["form"]
        reason += (f". Underlying stats alone favour {st['name']} ({st['points']:.1f}), recent form alone "
                   f"favours {fm['name']} ({fm['points']:.1f}); {chosen} comes from the 60/40 blend of both, "
                   "which predicted real points best when tested on 2026/27 GW4–13")
    return {
        "captain_views": views,
        "formation": f"{nd}-{nm}-{nf}",
        "starting": [info(r) for r in xi],
        "bench": [info(r) for r in bench],
        "captain": game.players[caps[0][0]]["web_name"] if caps else "",
        "vice": game.players[caps[1][0]]["web_name"] if len(caps) > 1 else "",
        "expected": round(sum(nxt(r[0]) for r in xi) + (nxt(caps[0][0]) if caps else 0), 1),
        "captain_reason": reason,
    }

"""Team of the Week patterns, team styles and player roles.

What makes a Team-of-the-Week (TOTW) player? Every finished gameweek's TOTW is
compared with all other starters, using ONLY what was known before kick-off:

  the player's xG, xA and defensive actions per 90 so far, his start rate and
  points per start, whether he's at home, his own team's attacking output, how
  many chances the opponent concedes and how many FPL points it gives away to
  his position, and whether he's on penalties.

A small logistic regression is fitted per position group (attackers = MID/FWD,
defence = GKP/DEF) on the earlier gameweeks, then TESTED on the most recent ones.
The pattern is only used for a group if it predicts the held-out weeks well
(AUC >= MIN_AUC); otherwise the tool says so and ignores it. In 2026/27 it passes
for attackers (they haul on their own chances, at home, in teams that create)
and fails for defenders (clean sheets are too random to predict from these signals).

Team "style" and player "roles" are measured from the same data: FPL has no
formation or tactics feed, so style here means what a team actually does (how
much it creates and concedes, how its chances are shared, how much it defends)
and which positions it gives points away to.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

FEATURES = {
    "ATT": ["xg90", "xa90", "dc90", "ppst", "start_rate", "opp_xga", "opp_conc", "team_xg", "home", "pen"],
    "DEF": ["xg90", "xa90", "dc90", "ppst", "start_rate", "opp_xga", "opp_conc", "team_xg", "home"],
}
GROUP = {1: "DEF", 2: "DEF", 3: "ATT", 4: "ATT"}
# The projection already uses these; the tilt only adds what the pattern knows BEYOND them.
BASELINE_FEATURES = ["xg90", "xa90", "ppst"]
MIN_PRIOR_MINUTES = 270    # need ~3 games of history before a start counts
MIN_GW = 4                 # first gameweek used for learning
TEST_SHARE = 0.35          # most recent ~third of gameweeks held out for testing
MIN_AUC = 0.65             # pattern must beat this on held-out weeks to be used
MIN_EVENTS = 8             # ...and have enough TOTW appearances to judge
PATTERN_STRENGTH = 0.15    # how strongly the pattern tilts projections (cautious: few TOTW events per season)
PATTERN_CAP = (0.85, 1.15) # never move a projection by more than -15% / +15%


# ---------------------------------------------------------------------------
# Building the learning table from per-gameweek live data
# ---------------------------------------------------------------------------
def _team_of(p: dict) -> int:
    return p["team"]


def build_rows(players: dict[int, dict], fixtures: list, live_by_gw: dict[int, dict]):
    """Rows of pre-match features + outcome for every start, plus season-to-date team
    and player totals (used to score upcoming fixtures)."""
    fx_by_id = {f["id"]: f for f in fixtures if "id" in f}
    pc: dict[int, dict] = defaultdict(lambda: defaultdict(float))   # player cumulative
    tc: dict[int, dict] = defaultdict(lambda: defaultdict(float))   # team cumulative
    rows, totw = [], []
    for gw in sorted(live_by_gw):
        recs, fx_team = [], {}
        for e in live_by_gw[gw].get("elements", []):
            p = players.get(e["id"])
            explain = e.get("explain") or []
            if not p or not explain:
                continue
            # FPL lists a player's current club: drop matches from before a mid-season move.
            explain = [ex for ex in explain if (f_ := fx_by_id.get(ex.get("fixture")))
                       and p["team"] in (f_["team_h"], f_["team_a"])]
            if not explain:
                continue
            st = e.get("stats", {})
            share = 1 / len(explain)
            first = fx_by_id.get(explain[0].get("fixture"))
            for ex in explain:
                f = fx_by_id.get(ex.get("fixture"))
                if not f:
                    continue
                home = f["team_h"] == p["team"]
                key = (ex["fixture"], p["team"])
                t = fx_team.setdefault(key, {"xg": 0.0, "pts": defaultdict(float), "opp": f["team_a"] if home else f["team_h"]})
                t["xg"] += float(st.get("expected_goals") or 0) * share
                t["pts"][p["element_type"]] += float(st.get("total_points") or 0) * share
            if not first:
                continue
            home = first["team_h"] == p["team"]
            src = defaultdict(float)
            for ex in explain:
                for s_ in ex.get("stats", []):
                    src[s_["identifier"]] += s_.get("points", 0)
            recs.append((e["id"], p, st, home, first["team_a"] if home else first["team_h"], src, len(explain)))

        for pid, p, st, home, opp, src, n_fx in recs:
            if st.get("in_dreamteam"):
                totw.append({"gw": gw, "id": pid, "pos": p["element_type"], "points": st.get("total_points", 0),
                             "home": home, "opp": opp, "src": dict(src)})
            if not st.get("starts"):
                continue
            c, ot, mt = pc[pid], tc.get(opp), tc.get(p["team"])
            if gw >= MIN_GW and c["minutes"] >= MIN_PRIOR_MINUTES and ot and mt and ot["m"] and mt["m"]:
                rows.append({
                    "gw": gw, "id": pid, "pos": p["element_type"], "totw": 1 if st.get("in_dreamteam") else 0,
                    "points": st.get("total_points", 0),
                    **_player_features(c), "home": 1.0 if home else 0.0,
                    "opp_xga": ot["xga"] / ot["m"], "opp_conc": ot[f"conc{p['element_type']}"] / ot["m"],
                    "team_xg": mt["xgf"] / mt["m"], "pen": 1.0 if p.get("penalties_order") == 1 else 0.0,
                })

        for pid, p, st, home, opp, src, n_fx in recs:
            c = pc[pid]
            c["minutes"] += float(st.get("minutes") or 0)
            c["starts"] += float(st.get("starts") or 0)
            c["games"] += n_fx
            c["xg"] += float(st.get("expected_goals") or 0)
            c["xa"] += float(st.get("expected_assists") or 0)
            c["dc"] += float(st.get("defensive_contribution") or 0)
            c["points"] += float(st.get("total_points") or 0)
        for (fid, team), t in fx_team.items():
            other = fx_team.get((fid, t["opp"]))
            T = tc[team]
            T["m"] += 1
            T["xgf"] += t["xg"]
            T["xga"] += other["xg"] if other else 0.0
            for et in (1, 2, 3, 4):
                T[f"conc{et}"] += other["pts"][et] if other else 0.0
    return rows, totw, {k: dict(v) for k, v in pc.items()}, {k: dict(v) for k, v in tc.items()}


def _player_features(c: dict) -> dict:
    mins = max(c.get("minutes", 0.0), 1.0)
    return {
        "xg90": c.get("xg", 0.0) * 90 / mins,
        "xa90": c.get("xa", 0.0) * 90 / mins,
        "dc90": c.get("dc", 0.0) * 90 / mins,
        "ppst": c.get("points", 0.0) / max(c.get("starts", 0.0), 1.0),
        "start_rate": c.get("starts", 0.0) / max(c.get("games", 0.0), 1.0),
    }


# ---------------------------------------------------------------------------
# Logistic regression (Newton's method; no dependencies)
# ---------------------------------------------------------------------------
def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        if abs(m[col][col]) < 1e-12:
            continue
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                for k in range(col, n + 1):
                    m[r][k] -= f * m[col][k]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


@dataclass
class Model:
    features: list[str]
    mean: dict[str, float]
    sd: dict[str, float]
    weights: list[float]          # [bias, w1, w2, ...] on standardised features
    base_rate: float
    norm: float = 1.0             # average raw tilt over starters, so the tilt re-orders but never inflates

    def predict(self, row: dict) -> float:
        z = self.weights[0] + sum(w * (row[f] - self.mean[f]) / self.sd[f]
                                  for w, f in zip(self.weights[1:], self.features))
        return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))

    def importance(self) -> list[tuple[str, float]]:
        return sorted(zip(self.features, self.weights[1:]), key=lambda t: -abs(t[1]))


def fit(rows: list[dict], features: list[str], l2: float = 1.0, iters: int = 12, target: str = "totw") -> Model:
    mean = {f: sum(r[f] for r in rows) / len(rows) for f in features}
    sd = {f: (math.sqrt(sum((r[f] - mean[f]) ** 2 for r in rows) / len(rows)) or 1.0) for f in features}
    X = [[1.0] + [(r[f] - mean[f]) / sd[f] for f in features] for r in rows]
    y = [r[target] for r in rows]
    k = len(features) + 1
    base = max(1e-3, min(0.999, sum(y) / len(y)))
    w = [math.log(base / (1 - base))] + [0.0] * (k - 1)
    for _ in range(iters):
        grad = [0.0] * k
        hess = [[0.0] * k for _ in range(k)]
        for xi, yi in zip(X, y):
            p = 1 / (1 + math.exp(-max(-30.0, min(30.0, sum(a * b for a, b in zip(w, xi))))))
            d = p * (1 - p)
            for a in range(k):
                grad[a] += (p - yi) * xi[a]
                for b in range(a, k):
                    hess[a][b] += d * xi[a] * xi[b]
        for a in range(k):
            for b in range(a):
                hess[a][b] = hess[b][a]
            if a:  # ridge penalty keeps weights stable with few TOTW events
                grad[a] += l2 * w[a]
                hess[a][a] += l2
        step = _solve(hess, grad)
        w = [wi - si for wi, si in zip(w, step)]
        if max(abs(si) for si in step) < 1e-5:  # converged (Newton usually needs 4-6 steps)
            break
    return Model(features, mean, sd, w, base)


def auc(rows: list[dict], score, target: str = "totw") -> float | None:
    pos = [score(r) for r in rows if r[target]]
    neg = [score(r) for r in rows if not r[target]]
    if not pos or not neg:
        return None
    s = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return s / (len(pos) * len(neg))


def _raw_tilt(prob: float, base: float) -> float:
    return (max(prob, 1e-4) / base) ** PATTERN_STRENGTH


# ---------------------------------------------------------------------------
# Patterns: learn, validate, summarise, apply
# ---------------------------------------------------------------------------
@dataclass
class GroupPattern:
    group: str
    used: bool
    auc_test: float | None
    test_events: int
    rows: int
    importance: list[tuple[str, float]] = field(default_factory=list)
    model: Model | None = None
    reason: str = ""
    baseline: Model | None = None


FEATURE_TEXT = {
    "xg90": "expected goals per 90", "xa90": "expected assists per 90", "dc90": "defensive actions per 90",
    "ppst": "points per start", "start_rate": "starting every week", "opp_xga": "opponent concedes chances",
    "opp_conc": "opponent gives away FPL points to his position", "team_xg": "his team creates a lot",
    "home": "playing at home", "pen": "on penalties",
}


class Patterns:
    def __init__(self, players: dict[int, dict], fixtures: list, live_by_gw: dict[int, dict]) -> None:
        self.rows, self.totw, self.player_totals, self.team_totals = build_rows(players, fixtures, live_by_gw)
        self.players = players
        self.groups: dict[str, GroupPattern] = {}
        gws = sorted({r["gw"] for r in self.rows})
        cut = gws[int(len(gws) * (1 - TEST_SHARE))] if len(gws) >= 3 else None
        for g, feats in FEATURES.items():
            rows = [r for r in self.rows if GROUP[r["pos"]] == g]
            train = [r for r in rows if cut is not None and r["gw"] < cut]
            test = [r for r in rows if cut is not None and r["gw"] >= cut]
            ev_train, ev_test = sum(r["totw"] for r in train), sum(r["totw"] for r in test)
            if ev_train < MIN_EVENTS or ev_test < 3:
                self.groups[g] = GroupPattern(g, False, None, ev_test, len(rows),
                                              reason="not enough Team of the Week data yet")
                continue
            model = fit(train, feats)
            score = auc(test, model.predict)
            used = score is not None and score >= MIN_AUC
            final = fit(rows, feats) if used else model
            baseline = fit(rows, BASELINE_FEATURES) if used else None
            if used:
                raw = [_raw_tilt(final.predict(r), baseline.predict(r)) for r in rows]
                final.norm = sum(raw) / len(raw)
            self.groups[g] = GroupPattern(
                g, used, round(score, 3) if score is not None else None, ev_test, len(rows),
                importance=[(f, round(w, 2)) for f, w in final.importance()], model=final if used else None,
                reason=("predicts recent weeks well" if used else "doesn't predict recent weeks better than chance"),
                baseline=baseline,
            )

    # --- summary for the report -------------------------------------------------
    def summary(self) -> dict:
        t = self.totw
        if not t:
            return {}
        pts = sum(x["points"] for x in t) or 1

        def share(key):
            return round(100 * sum(x["src"].get(key, 0) for x in t) / pts)

        def pct(cond, items=None):
            items = t if items is None else items
            return round(100 * sum(1 for x in items if cond(x)) / len(items)) if items else 0

        defs = [x for x in t if x["pos"] == 2]
        fwds = [x for x in t if x["pos"] == 4]
        return {
            "appearances": len(t),
            "gameweeks": len({x["gw"] for x in t}),
            "avg_points": round(pts / len(t), 1),
            "points_from": {"goals": share("goals_scored"), "bonus": share("bonus"), "appearance": share("minutes"),
                            "clean_sheets": share("clean_sheets"), "assists": share("assists"),
                            "defensive_contribution": share("defensive_contribution"), "saves": share("saves")},
            "got_bonus": pct(lambda x: x["src"].get("bonus", 0) > 0),
            "scored_or_assisted": pct(lambda x: x["src"].get("goals_scored", 0) + x["src"].get("assists", 0) > 0),
            "defenders_clean_sheet": pct(lambda x: x["src"].get("clean_sheets", 0) > 0, defs),
            "defenders_home": pct(lambda x: x["home"], defs),
            "forwards_home": pct(lambda x: x["home"], fwds),
            "groups": {g: {"used": gp.used, "auc": gp.auc_test, "test_events": gp.test_events, "reason": gp.reason,
                           "drivers": [(FEATURE_TEXT[f], w) for f, w in gp.importance[:4]]}
                       for g, gp in self.groups.items()},
        }

    # --- scoring upcoming fixtures ----------------------------------------------
    def features_for(self, p: dict, fx: dict) -> dict | None:
        c = self.player_totals.get(p["id"])
        ot, mt = self.team_totals.get(fx["opp"]), self.team_totals.get(p["team"])
        if not c or c.get("minutes", 0) < MIN_PRIOR_MINUTES or not ot or not mt or not ot.get("m") or not mt.get("m"):
            return None
        return {**_player_features(c), "home": 1.0 if fx["home"] else 0.0,
                "opp_xga": ot["xga"] / ot["m"], "opp_conc": ot.get(f"conc{p['element_type']}", 0.0) / ot["m"],
                "team_xg": mt["xgf"] / mt["m"], "pen": 1.0 if p.get("penalties_order") == 1 else 0.0}

    def totw_chance(self, p: dict, fx: dict) -> float | None:
        gp = self.groups.get(GROUP[p["element_type"]])
        if not gp or not gp.used:
            return None
        row = self.features_for(p, fx)
        return gp.model.predict(row) if row else None

    def multiplier(self, p: dict, fx: dict) -> float:
        """Tilt a projection by how strongly the player fits the TOTW pattern (validated groups only)."""
        gp = self.groups.get(GROUP[p["element_type"]])
        if not gp or not gp.model or not gp.baseline:
            return 1.0
        row = self.features_for(p, fx)
        if row is None:
            return 1.0
        lo, hi = PATTERN_CAP
        return max(lo, min(hi, _raw_tilt(gp.model.predict(row), gp.baseline.predict(row)) / gp.model.norm))

    # --- styles and roles ---------------------------------------------------------
    def opponent_vulnerability(self, team: int, et: int) -> float | None:
        """FPL points the team gives away to a position per match, relative to the league average."""
        t = self.team_totals.get(team)
        vals = [v.get(f"conc{et}", 0.0) / v["m"] for v in self.team_totals.values() if v.get("m")]
        if not t or not t.get("m") or not vals:
            return None
        avg = sum(vals) / len(vals)
        return (t.get(f"conc{et}", 0.0) / t["m"]) / avg if avg else None


def team_styles(game, patterns: Patterns | None) -> list[dict]:
    """Style profile per club from data: attack, defence, how chances are shared, defensive work rate."""
    st = game.strength
    if not st.available:
        return []
    by_team: dict[int, list[dict]] = defaultdict(list)
    for p in game.players.values():
        if (p.get("minutes") or 0) > 0 and p.get("expected_goals_per_90") is not None:
            by_team[p["team"]].append(p)
    out = []
    for t, plist in by_team.items():
        xgs = sorted((float(p["expected_goals_per_90"]) * p["minutes"] / 90 for p in plist), reverse=True)
        total_xg = sum(xgs) or 1e-9
        outfield = [p for p in plist if p["element_type"] != 1]
        mins = sum(p["minutes"] for p in outfield) or 1
        dc = sum(float(p.get("defensive_contribution_per_90") or 0) * p["minutes"] for p in outfield) / mins
        att, dfn = st.attack.get(t, 0), st.defence.get(t, 0)
        a_rel = att / st.avg_attack if st.avg_attack else 1.0       # >1: creates more than average
        d_rel = st.avg_defence / dfn if dfn else 1.0                # >1: concedes less than average
        if a_rel >= 1.1 and d_rel >= 1.1:
            style = "dominant"
        elif a_rel >= 1.1 and d_rel < 0.95:
            style = "open, high-scoring"
        elif a_rel >= 1.1:
            style = "attack-minded"
        elif d_rel >= 1.1 and a_rel < 0.95:
            style = "defensive, low-scoring"
        elif d_rel >= 1.1:
            style = "solid"
        elif a_rel < 0.9 and d_rel < 0.9:
            style = "struggling"
        else:
            style = "balanced"
        vuln = []
        if patterns:
            for et, name in ((2, "defenders"), (3, "midfielders"), (4, "forwards")):
                v = patterns.opponent_vulnerability(t, et)
                if v and v >= 1.25:
                    vuln.append(f"{name} ({v:.1f}x)")
        out.append({
            "team": game.team_short(t), "style": style, "xg_for": round(att, 2), "xg_against": round(dfn, 2),
            "top2_share": round(sum(xgs[:2]) / total_xg, 2), "def_actions_per90": round(dc, 1),
            "concedes_most_to": vuln,
        })
    return sorted(out, key=lambda r: r["xg_for"] - r["xg_against"], reverse=True)


def player_role(p: dict, game) -> str:
    """Role from the player's per-90 profile compared with others in his position."""
    et = p["element_type"]
    if et == 1:
        return "goalkeeper"

    def rel(key):
        prior = game.priors.get((et, key))
        return float(p.get(key) or 0) / prior if prior else 1.0

    g, a, d = rel("expected_goals_per_90"), rel("expected_assists_per_90"), rel("defensive_contribution_per_90")
    if et == 2:
        if g >= 1.5 or a >= 1.5:
            return "attacking defender"
        return "ball-winning defender" if d >= 1.15 else "defender"
    if et == 3:
        if g >= 1.4 and a >= 1.2:
            return "all-round attacking midfielder"
        if g >= 1.4:
            return "goal-threat midfielder"
        if a >= 1.4:
            return "creator"
        if d >= 1.2:
            return "holding midfielder"
        return "midfielder"
    if g >= 1.5:
        return "penalty-box striker"
    if a >= 1.3 and g >= 0.8:
        return "all-round forward"
    if a >= 1.5:
        return "deep-lying forward"
    return "penalty-box striker" if g >= 1.1 else "forward"

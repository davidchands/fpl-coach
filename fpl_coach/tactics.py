"""How teams play, measured from FPL's own match-by-match stats.

FPL's live data records, for every player in every match: xG, xA, threat (shots and
touches in dangerous areas), creativity (chance creation), tackles, clearances/blocks/
interceptions, recoveries and saves. Added up per team and match, they show:

  * control      share of the match's dangerous play (threat) a team had: a proxy for
                 field tilt, i.e. who spends the game in the other team's half
  * deep defence clearances, blocks and interceptions per match: high = pinned back
  * ball-winning tackles + recoveries per match
  * shots on target allowed (opponent goals + own keeper's saves)
  * chance channel: how a team's xG splits between forwards, midfielders and defenders
  * centrality:  each player's share of his team's dangerous play and xG

Style factors are *described* for every team and player. They only change projected
points when they prove themselves: each candidate factor is added to a baseline model
(player xG+xA, home, opponent xG conceded, team xG) and must improve predictions on
held-out recent gameweeks in most time splits. With a few hundred goal/assist events per
season, most style factors don't pass early on; the test re-runs on every run, so factors
switch on by themselves once the data supports them.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .patterns import fit

MIN_MATCHES = 3            # team matches needed before a profile is shown or used
MIN_PRIOR_MINUTES = 270    # player minutes needed before his share counts
MIN_GW = 4                 # first gameweek used for learning
TEST_FROM = 0.4            # forward-chaining tests start 40% into the learning weeks
Z_MIN = 2.5                # a factor must beat the stats model by 2.5 standard errors (7 candidates tried)
MIN_GAIN = 0.001           # ...and by a meaningful amount per match
MIN_TESTED = 150           # held-out player-matches needed to judge
MAX_BLOCKS = 6             # at most 6 forward-chaining refits per factor (keeps a run fast late in the season)
MAX_FACTORS = 3
MIN_TRAIN_EVENTS = 60
ATT_SHARE = 0.5            # rough share of an attacker's points that depend on returning
CS_SHARE = 0.35            # rough share of a defender's points that depend on a clean sheet
TILT_CAP = (0.9, 1.1)
RECENT_MATCHES = 4

BASE = {
    "ATT": ["xgi90", "home", "opp_xga", "team_xg"],
    "DEF": ["own_xga", "opp_xg", "home"],
}
CANDIDATES = {
    "ATT": ["threat_share", "xg_share", "team_control", "opp_threat_allowed", "opp_sot_allowed",
            "opp_deep", "opp_control"],
    "DEF": ["opp_threat", "team_control", "own_deep", "opp_control"],
}
FACTOR_TEXT = {
    "threat_share": "his share of his team's dangerous play",
    "xg_share": "his share of his team's xG",
    "team_control": "his team controls games",
    "opp_threat_allowed": "opponent lets teams into dangerous areas",
    "opp_sot_allowed": "opponent allows shots on target",
    "opp_deep": "opponent defends deep",
    "opp_control": "opponent controls games",
    "opp_threat": "opponent's dangerous play",
    "own_deep": "his team defends deep",
}
TARGET = {"ATT": "ret", "DEF": "cs"}
GROUP = {1: "DEF", 2: "DEF", 3: "ATT", 4: "ATT"}
POS_KEY = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _logloss(rows: list[dict], score, y: str) -> float:
    total = 0.0
    for r in rows:
        p = min(max(score(r), 1e-6), 1 - 1e-6)
        total += math.log(p) if r[y] else math.log(1 - p)
    return -total / len(rows)


def _ordinal(n: int) -> str:
    return f"{n}{'tsnrhtdd'[(n // 10 % 10 != 1) * (n % 10 < 4) * n % 10::4]}"


# ---------------------------------------------------------------------------
# Team-per-match records
# ---------------------------------------------------------------------------
TEAM_STATS = ("xg", "xa", "threat", "creativity", "tackles", "cbi", "recoveries", "saves")


def _team_matches(players: dict[int, dict], fixtures: list, live_by_gw: dict[int, dict]):
    """One record per (fixture, team) plus the player-match rows they were built from.

    A player's club in FPL is his *current* club, so for a player who moved mid-season the
    match is skipped when that club didn't play in it (the stats can't be placed reliably)."""
    fx_by_id = {f["id"]: f for f in fixtures if "id" in f}
    matches: dict[tuple, dict] = {}
    appearances = []
    for gw in sorted(live_by_gw):
        for e in live_by_gw[gw].get("elements", []):
            p = players.get(e["id"])
            explain = e.get("explain") or []
            st = e.get("stats") or {}
            if not p or not explain or not st.get("minutes"):
                continue
            share = 1 / len(explain)
            for ex in explain:
                f = fx_by_id.get(ex.get("fixture"))
                if not f or p["team"] not in (f["team_h"], f["team_a"]):
                    continue
                home = f["team_h"] == p["team"]
                key = (f["id"], p["team"])
                m = matches.get(key)
                if m is None:
                    m = matches[key] = {
                        "gw": gw, "fixture": f["id"], "team": p["team"], "home": home,
                        "opp": f["team_a"] if home else f["team_h"],
                        "goals_for": (f.get("team_h_score") if home else f.get("team_a_score")) or 0,
                        **{k: 0.0 for k in TEAM_STATS}, "xg_by_pos": defaultdict(float),
                    }
                vals = {
                    "xg": _f(st.get("expected_goals")), "xa": _f(st.get("expected_assists")),
                    "threat": _f(st.get("threat")), "creativity": _f(st.get("creativity")),
                    "tackles": _f(st.get("tackles")), "cbi": _f(st.get("clearances_blocks_interceptions")),
                    "recoveries": _f(st.get("recoveries")), "saves": _f(st.get("saves")),
                }
                for k, v in vals.items():
                    m[k] += v * share
                m["xg_by_pos"][p["element_type"]] += vals["xg"] * share
                if len(explain) == 1:
                    appearances.append({
                        "gw": gw, "id": p["id"], "key": key, "et": p["element_type"],
                        "minutes": _f(st.get("minutes")), "starts": _f(st.get("starts")),
                        "goal_or_assist": 1 if (st.get("goals_scored") or 0) + (st.get("assists") or 0) > 0 else 0,
                        "clean_sheet": 1 if st.get("clean_sheets") else 0, **vals,
                    })
    for (fid, team), m in matches.items():
        o = matches.get((fid, m["opp"]))
        m["xga"] = o["xg"] if o else 0.0
        m["threat_against"] = o["threat"] if o else 0.0
        m["goals_against"] = o["goals_for"] if o else 0
        m["sot_against"] = m["saves"] + m["goals_against"]
    return matches, appearances


class _Totals:
    """Running per-team and per-player totals, so features only use matches played before."""

    def __init__(self) -> None:
        self.team: dict[int, dict] = defaultdict(lambda: defaultdict(float))
        self.player: dict[int, dict] = defaultdict(lambda: defaultdict(float))

    def add_match(self, m: dict) -> None:
        t = self.team[m["team"]]
        t["m"] += 1
        for k in ("xg", "xga", "threat", "threat_against", "creativity", "cbi", "tackles", "recoveries",
                  "sot_against"):
            t[k] += m[k]
        for et, v in m["xg_by_pos"].items():
            t[f"xg{et}"] += v

    def add_appearance(self, a: dict, m: dict) -> None:
        c = self.player[a["id"]]
        c["minutes"] += a["minutes"]
        c["xg"] += a["xg"]
        c["xa"] += a["xa"]
        c["threat"] += a["threat"]
        c["creativity"] += a["creativity"]
        frac = a["minutes"] / 90
        c["team_threat"] += m["threat"] * frac
        c["team_xg"] += m["xg"] * frac
        c["team_creativity"] += m["creativity"] * frac

    # --- features ---
    def team_rates(self, team: int) -> dict | None:
        t = self.team.get(team)
        if not t or t["m"] < MIN_MATCHES:
            return None
        n = t["m"]
        both = t["threat"] + t["threat_against"]
        return {
            "m": n, "xg": t["xg"] / n, "xga": t["xga"] / n, "threat": t["threat"] / n,
            "threat_against": t["threat_against"] / n, "creativity": t["creativity"] / n,
            "control": t["threat"] / both if both else 0.5, "deep": t["cbi"] / n,
            "ball_winning": (t["tackles"] + t["recoveries"]) / n, "sot_against": t["sot_against"] / n,
            "xg_share": {et: (t[f"xg{et}"] / t["xg"] if t["xg"] else 0.0) for et in (2, 3, 4)},
        }

    def player_shares(self, pid: int) -> dict | None:
        c = self.player.get(pid)
        if not c or c["minutes"] < MIN_PRIOR_MINUTES:
            return None
        return {
            "minutes": c["minutes"],
            "xgi90": (c["xg"] + c["xa"]) * 90 / c["minutes"],
            "threat_share": c["threat"] / c["team_threat"] if c["team_threat"] else 0.0,
            "xg_share": c["xg"] / c["team_xg"] if c["team_xg"] else 0.0,
            "creativity_share": c["creativity"] / c["team_creativity"] if c["team_creativity"] else 0.0,
        }


def _features(et: int, home: bool, own: dict, opp: dict, shares: dict | None) -> dict | None:
    if GROUP[et] == "ATT":
        if not shares:
            return None
        return {
            "xgi90": shares["xgi90"], "home": 1.0 if home else 0.0, "opp_xga": opp["xga"], "team_xg": own["xg"],
            "threat_share": shares["threat_share"], "xg_share": shares["xg_share"],
            "team_control": own["control"], "opp_threat_allowed": opp["threat_against"],
            "opp_sot_allowed": opp["sot_against"], "opp_deep": opp["deep"], "opp_control": opp["control"],
        }
    return {
        "own_xga": own["xga"], "opp_xg": opp["xg"], "home": 1.0 if home else 0.0,
        "opp_threat": opp["threat"], "team_control": own["control"], "own_deep": own["deep"],
        "opp_control": opp["control"],
    }


# ---------------------------------------------------------------------------
# Validation: which style factors earn a place
# ---------------------------------------------------------------------------
@dataclass
class FactorTest:
    factor: str
    gain: float            # average held-out log-loss improvement per match (positive = better)
    z: float               # gain divided by its standard error
    tested_on: int         # held-out player-matches
    used: bool


@dataclass
class GroupModel:
    group: str
    used: list[str] = field(default_factory=list)
    tests: list[FactorTest] = field(default_factory=list)
    reason: str = ""
    base_model: object = None
    full_model: object = None
    norm: float = 1.0
    events: int = 0
    rows: int = 0


def _row_loss(model, r: dict, y: str) -> float:
    p = min(max(model.predict(r), 1e-6), 1 - 1e-6)
    return -math.log(p) if r[y] else -math.log(1 - p)


def _held_out_losses(rows: list[dict], feats: list[str], y: str, test_gws: list[int]) -> list[float] | None:
    """Forward chaining: for each test gameweek, learn on every week before it and score that week.

    Test weeks never overlap, so the per-match losses can be compared pairwise."""
    out = []
    size = max(1, math.ceil(len(test_gws) / MAX_BLOCKS))
    for i in range(0, len(test_gws), size):
        block = set(test_gws[i:i + size])
        start = min(block)
        train = [r for r in rows if r["gw"] < start]
        if sum(r[y] for r in train) < MIN_TRAIN_EVENTS:
            continue
        m = fit(train, feats, target=y)
        out += [_row_loss(m, r, y) for r in rows if r["gw"] in block]
    return out or None


def select_factors(rows: list[dict], group: str) -> GroupModel:
    y = TARGET[group]
    base = BASE[group]
    gm = GroupModel(group, rows=len(rows), events=sum(r[y] for r in rows))
    gws = sorted({r["gw"] for r in rows})
    if len(gws) < 6:
        gm.reason = "not enough gameweeks yet to test style factors"
        return gm
    test_gws = gws[int(len(gws) * TEST_FROM):]
    chosen = list(base)
    current = _held_out_losses(rows, chosen, y, test_gws)
    if not current or len(current) < MIN_TESTED:
        gm.reason = "not enough goals, assists or clean sheets yet to test style factors"
        return gm
    remaining = list(CANDIDATES[group])
    first = True
    while remaining and len(chosen) - len(base) < MAX_FACTORS:
        best = None
        for f in remaining:
            trial = _held_out_losses(rows, chosen + [f], y, test_gws)
            if not trial or len(trial) != len(current):
                continue
            d = [c - t for c, t in zip(current, trial)]
            mean = sum(d) / len(d)
            sd = math.sqrt(sum((x - mean) ** 2 for x in d) / max(len(d) - 1, 1))
            z = mean / (sd / math.sqrt(len(d))) if sd > 0 else 0.0
            test = FactorTest(f, mean, z, len(d), False)
            if first:
                gm.tests.append(test)   # report every factor's stand-alone result
            if z >= Z_MIN and mean >= MIN_GAIN and (best is None or z > best[1].z):
                best = (f, test, trial)
        first = False
        if best is None:
            break
        f, test, trial = best
        for t in gm.tests:
            if t.factor == f:
                t.used = True
        chosen.append(f)
        remaining.remove(f)
        current = trial
    gm.used = chosen[len(base):]
    gm.tests.sort(key=lambda t: t.z, reverse=True)
    if gm.used:
        gm.base_model = fit(rows, base, target=y)
        gm.full_model = fit(rows, chosen, target=y)
        share = ATT_SHARE if group == "ATT" else CS_SHARE
        raw = [_tilt(gm.full_model.predict(r), gm.base_model.predict(r), share) for r in rows]
        gm.norm = sum(raw) / len(raw) if raw else 1.0
        gm.reason = "clearly improves predictions on held-out gameweeks"
    else:
        gm.reason = "no style factor clearly beats the stats model on held-out gameweeks yet"
    return gm


def _tilt(full: float, base: float, share: float) -> float:
    if base <= 0:
        return 1.0
    return 1 + share * (full / base - 1)


# ---------------------------------------------------------------------------
# Public object
# ---------------------------------------------------------------------------
class Tactics:
    def __init__(self, players: dict[int, dict], fixtures: list, live_by_gw: dict[int, dict]) -> None:
        self.players = players
        self.matches, appearances = _team_matches(players, fixtures, live_by_gw)
        by_gw: dict[int, list] = defaultdict(list)
        for a in appearances:
            by_gw[a["gw"]].append(a)
        match_gw: dict[int, list] = defaultdict(list)
        for m in self.matches.values():
            match_gw[m["gw"]].append(m)

        totals = _Totals()
        rows = []
        for gw in sorted(set(by_gw) | set(match_gw)):
            for a in by_gw.get(gw, []):
                if not a["starts"] or gw < MIN_GW:
                    continue
                m = self.matches[a["key"]]
                own, opp = totals.team_rates(m["team"]), totals.team_rates(m["opp"])
                if not own or not opp:
                    continue
                feats = _features(a["et"], m["home"], own, opp, totals.player_shares(a["id"]))
                if feats is None:
                    continue
                rows.append({"gw": gw, "group": GROUP[a["et"]], "ret": a["goal_or_assist"],
                             "cs": a["clean_sheet"], **feats})
            for m in match_gw.get(gw, []):
                totals.add_match(m)
            for a in by_gw.get(gw, []):
                totals.add_appearance(a, self.matches[a["key"]])
        self.totals = totals
        self.rows = rows
        self.groups = {g: select_factors([r for r in rows if r["group"] == g], g) for g in ("ATT", "DEF")}
        self._recent = self._recent_control()

    # --- profiles -------------------------------------------------------------------
    def _recent_control(self) -> dict[int, float]:
        by_team: dict[int, list] = defaultdict(list)
        for m in sorted(self.matches.values(), key=lambda m: m["gw"]):
            by_team[m["team"]].append(m)
        out = {}
        for t, ms in by_team.items():
            last = ms[-RECENT_MATCHES:]
            a = sum(m["threat"] for m in last)
            b = sum(m["threat_against"] for m in last)
            if len(last) >= MIN_MATCHES and a + b:
                out[t] = a / (a + b)
        return out

    def team(self, team: int) -> dict | None:
        return self.totals.team_rates(team)

    def player(self, pid: int) -> dict | None:
        return self.totals.player_shares(pid)

    def _league(self) -> dict[int, dict]:
        return {t: r for t in list(self.totals.team) if (r := self.totals.team_rates(t))}

    def rank(self, team: int, key: str, high_first: bool = True) -> tuple[int, int] | None:
        league = self._league()
        if team not in league:
            return None
        order = sorted(league, key=lambda t: league[t][key], reverse=high_first)
        return order.index(team) + 1, len(order)

    def relative(self, team: int, key: str) -> float | None:
        """The team's value divided by the league average (None if there's nothing to compare)."""
        league = self._league()
        if team not in league:
            return None
        avg = sum(r[key] for r in league.values()) / len(league)
        return league[team][key] / avg if avg > 0 else None

    def profiles(self, short) -> list[dict]:
        league = self._league()
        if not league:
            return []
        avg = {k: sum(r[k] for r in league.values()) / len(league)
               for k in ("deep", "ball_winning", "sot_against", "threat")}
        avg_sh = {et: sum(r["xg_share"][et] for r in league.values()) / len(league) for et in (2, 3, 4)}
        out = []
        for t, r in league.items():
            labels = []
            if r["control"] >= 0.56:
                labels.append("controls games")
            elif r["control"] <= 0.44:
                labels.append("often pinned back")
            if avg["deep"] > 0 and r["deep"] >= 1.15 * avg["deep"]:
                labels.append("defends deep")
            elif avg["deep"] > 0 and r["deep"] <= 0.85 * avg["deep"]:
                labels.append("rarely defends its box")
            if avg["ball_winning"] > 0 and r["ball_winning"] >= 1.08 * avg["ball_winning"]:
                labels.append("wins the ball back a lot")
            if avg["sot_against"] > 0 and r["sot_against"] >= 1.2 * avg["sot_against"]:
                labels.append("lets opponents test the keeper")
            elif avg["sot_against"] > 0 and r["sot_against"] <= 0.8 * avg["sot_against"]:
                labels.append("keeper rarely tested")
            sh = r["xg_share"]
            if not any(sh.values()):
                pass
            elif sh[4] >= avg_sh[4] + 0.12:
                labels.append("attack runs through the striker")
            elif sh[3] >= avg_sh[3] + 0.12:
                labels.append("midfielders get most chances")
            if avg_sh[2] > 0 and sh[2] >= 1.3 * avg_sh[2]:
                labels.append("defenders get chances (set pieces)")
            rc = self._recent.get(t)
            if rc is not None and rc - r["control"] >= 0.06:
                labels.append("more control lately")
            elif rc is not None and r["control"] - rc >= 0.06:
                labels.append("less control lately")
            out.append({
                "team": short(t), "matches": int(r["m"]), "control": round(r["control"], 3),
                "recent_control": round(rc, 3) if rc is not None else None,
                "xg_for": round(r["xg"], 2), "xg_against": round(r["xga"], 2),
                "shots_on_target_against": round(r["sot_against"], 1), "deep_defending": round(r["deep"], 1),
                "ball_winning": round(r["ball_winning"], 1),
                "xg_share": {POS_KEY[et]: round(v, 2) for et, v in sh.items()},
                "labels": labels,
            })
        return sorted(out, key=lambda x: x["control"], reverse=True)

    # --- matchups --------------------------------------------------------------------
    def features_for(self, p: dict, fx: dict) -> dict | None:
        if fx.get("opp") is None:
            return None
        own, opp = self.team(p["team"]), self.team(fx["opp"])
        if not own or not opp:
            return None
        return _features(p["element_type"], fx["home"], own, opp, self.player(p["id"]))

    def multiplier(self, p: dict, fx: dict) -> float:
        gm = self.groups.get(GROUP[p["element_type"]])
        if not gm or not gm.full_model:
            return 1.0
        row = self.features_for(p, fx)
        if row is None:
            return 1.0
        share = ATT_SHARE if gm.group == "ATT" else CS_SHARE
        lo, hi = TILT_CAP
        return max(lo, min(hi, _tilt(gm.full_model.predict(row), gm.base_model.predict(row), share) / gm.norm))

    def matchup_notes(self, p: dict, fx: dict, short) -> tuple[list[str], list[str]]:
        """Plain-language reasons (positives, cautions) from how both teams play."""
        pos, cau = [], []
        own, opp_id = self.team(p["team"]), fx.get("opp")
        opp = self.team(opp_id) if opp_id is not None else None
        team_name = short(p["team"])
        et = p["element_type"]
        sh = self.player(p["id"])
        if et >= 3 and sh:
            if sh["threat_share"] >= 0.22:
                pos.append(f"takes {sh['threat_share'] * 100:.0f}% of {team_name}'s dangerous play")
            if sh["creativity_share"] >= 0.22:
                pos.append(f"creates {sh['creativity_share'] * 100:.0f}% of {team_name}'s chances")
        if et == 2 and sh and sh["threat_share"] >= 0.08:
            pos.append(f"gets forward: {sh['threat_share'] * 100:.0f}% of {team_name}'s dangerous play")
        if own:
            r = self.rank(p["team"], "control")
            if r and r[0] <= 5 and own["control"] >= 0.54:
                pos.append(f"{team_name} control games ({own['control'] * 100:.0f}% of the dangerous play, "
                           f"{_ordinal(r[0])})")
            elif r and r[0] > r[1] - 4 and et >= 3 and own["control"] <= 0.45:
                cau.append(f"{team_name} are often pinned back ({own['control'] * 100:.0f}% of the dangerous play)")
        if opp:
            on = short(opp_id)
            if et >= 3:
                r, rel = self.rank(opp_id, "threat_against"), self.relative(opp_id, "threat_against")
                if r and rel and r[0] <= 5 and rel >= 1.1:
                    pos.append(f"next opponent {on} let teams into dangerous areas ({_ordinal(r[0])} most)")
                elif r and rel and r[0] > r[1] - 3 and rel <= 0.85:
                    cau.append(f"next opponent {on} rarely let teams near their box ({_ordinal(r[1] - r[0] + 1)} "
                               "fewest dangerous attacks allowed)")
                r, rel = self.rank(opp_id, "sot_against"), self.relative(opp_id, "sot_against")
                if r and rel and r[0] <= 3 and rel >= 1.15:
                    pos.append(f"{on} allow {opp['sot_against']:.1f} shots on target a match ({_ordinal(r[0])} most)")
            else:
                r, rel = self.rank(opp_id, "threat"), self.relative(opp_id, "threat")
                if r and rel and r[0] > r[1] - 5 and rel <= 0.85:
                    pos.append(f"next opponent {on} create little ({_ordinal(r[0])} for dangerous play)")
                elif r and rel and r[0] <= 3 and rel >= 1.15:
                    cau.append(f"next opponent {on} create a lot ({_ordinal(r[0])} for dangerous play)")
        return pos, cau

    # --- summary for the report --------------------------------------------------------
    def summary(self) -> dict:
        return {
            g: {"used": [FACTOR_TEXT[f] for f in gm.used], "reason": gm.reason, "rows": gm.rows,
                "events": gm.events,
                "tested": [{"factor": FACTOR_TEXT[t.factor], "gain": round(t.gain, 4), "z": round(t.z, 2),
                            "tested_on": t.tested_on, "used": t.used}
                           for t in gm.tests]}
            for g, gm in self.groups.items()
        }

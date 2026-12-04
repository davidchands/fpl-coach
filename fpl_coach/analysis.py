"""Pure analysis functions. No network access here: everything works on plain
API-shaped dicts, which keeps it easy to test and reuse (CLI, web app, MCP...)."""

from __future__ import annotations

import math
from collections import defaultdict

from . import research as R
from dataclasses import dataclass, field
from itertools import product

POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}

# How much an opponent's FDR (1 = easiest, 5 = hardest) scales expected points.
DIFFICULTY_FACTOR = {1: 1.25, 2: 1.12, 3: 1.0, 4: 0.85, 5: 0.7}

CHIP_LABELS = {
    "wildcard": "Wildcard",
    "freehit": "Free Hit",
    "bboost": "Bench Boost",
    "3xc": "Triple Captain",
    "manager": "Assistant Manager",
}

# Opponent FDR also scales how many goals a team is expected to concede.
DEFENCE_FACTOR = {1: 0.75, 2: 0.88, 3: 1.0, 4: 1.15, 5: 1.3}

# Defensive-contribution actions needed in a match for the bonus (rules since 2025/26).
DC_THRESHOLD = {"DEF": 10, "MID": 12, "FWD": 12}

# Share of the projection that comes from underlying stats in the default "blend" model.
XG_WEIGHT = 0.6

# Minutes of "average player" assumed when shrinking per-90 stats (about 5 full games).
PRIOR_MINUTES = 450

SHRUNK_STATS = (
    "expected_goals_per_90",
    "expected_assists_per_90",
    "expected_goals_conceded_per_90",
    "saves_per_90",
    "defensive_contribution_per_90",
)

# Used when the API doesn't send game_config.scoring.
DEFAULT_SCORING = {
    "long_play": 2,
    "goals_scored": {"GKP": 10, "DEF": 6, "MID": 5, "FWD": 4},
    "assists": 3,
    "clean_sheets": {"GKP": 4, "DEF": 4, "MID": 1, "FWD": 0},
    "goals_conceded": {"GKP": -1, "DEF": -1, "MID": 0, "FWD": 0},
    "saves": 1,
    "defensive_contribution": {"GKP": 0, "DEF": 2, "MID": 2, "FWD": 2},
}

MODELS = ("blend", "xg", "form")

MAX_PER_CLUB = 3
HIT_COST = 4


# ---------------------------------------------------------------------------
# Game context
# ---------------------------------------------------------------------------
class Game:
    """Static game state: players, teams, gameweeks and fixtures."""

    def __init__(self, bootstrap: dict, fixtures: list, model: str = "blend",
                 recent: dict[int, dict] | None = None, patterns=None, tactics=None) -> None:
        if model not in MODELS:
            raise ValueError(f"model must be one of {MODELS}")
        self.model = model
        self.recent = recent or {}
        self.patterns = patterns  # validated Team-of-the-Week pattern (patterns.Patterns) or None
        self.tactics = tactics    # how teams play (tactics.Tactics) or None; only validated factors tilt points
        self.overrides: dict[int, float] = {}  # your own team news: player id -> chance of playing next gameweek
        self.players = {p["id"]: p for p in bootstrap["elements"]}
        api_scoring = (bootstrap.get("game_config") or {}).get("scoring") or {}
        self.scoring = {k: api_scoring.get(k, v) for k, v in DEFAULT_SCORING.items()}
        self.teams = {t["id"]: t for t in bootstrap["teams"]}
        self.events = bootstrap["events"]
        self.chips = bootstrap.get("chips", [])
        self.current_gw = next((e["id"] for e in self.events if e.get("is_current")), 0)
        self.next_gw = next((e["id"] for e in self.events if e.get("is_next")), None)
        self.last_gw = max((e["id"] for e in self.events), default=38)
        self.finished_gws = sum(1 for e in self.events if e.get("finished"))
        self.average_score = {e["id"]: e.get("average_entry_score") for e in self.events}

        self._fixtures: dict[tuple[int, int], list[dict]] = defaultdict(list)
        for f in fixtures:
            gw = f.get("event")
            if gw is None:  # postponed / not yet scheduled
                continue
            self._fixtures[(f["team_h"], gw)].append(
                {"opp": f["team_a"], "home": True, "fdr": f.get("team_h_difficulty", 3)}
            )
            self._fixtures[(f["team_a"], gw)].append(
                {"opp": f["team_h"], "home": False, "fdr": f.get("team_a_difficulty", 3)}
            )

        # Position averages (weighted by minutes) for players with a decent sample.
        self.priors: dict[tuple[int, str], float] = {}
        for etype in POSITIONS:
            pool = [p for p in self.players.values() if p["element_type"] == etype and (p.get("minutes") or 0) >= 450]
            mins = sum(p["minutes"] for p in pool)
            for key in SHRUNK_STATS:
                vals = [(float(p.get(key) or 0), p["minutes"]) for p in pool if p.get(key) is not None]
                if vals and mins:
                    self.priors[(etype, key)] = sum(v * m for v, m in vals) / sum(m for _, m in vals)

        self.strength = R.TeamStrength(self.players, self.teams, self.finished_gws)

    def shrunk(self, p: dict, key: str) -> float:
        """Per-90 stat: season blended with recent form, shrunk towards the position average."""
        value = float(p.get(key) or 0)
        if key in R.RECENT_KEYS:
            recent = R.recent_per90(self.recent.get(p["id"]), R.RECENT_KEYS[key])
            if recent is not None:
                value = (1 - R.RECENT_WEIGHT) * value + R.RECENT_WEIGHT * recent
        prior = self.priors.get((p["element_type"], key))
        if prior is None:
            return value
        mins = p.get("minutes") or 0
        return (value * mins + prior * PRIOR_MINUTES) / (mins + PRIOR_MINUTES)

    def attack_mult(self, fx: dict) -> float:
        """Scoring multiplier against this opponent: data-driven strength blended with FDR."""
        fdr = DIFFICULTY_FACTOR.get(fx["fdr"], 1.0)
        data = self.strength.attack_factor(fx["opp"], fx["home"]) if self.strength.available else None
        return fdr if data is None else R.DATA_WEIGHT * data + (1 - R.DATA_WEIGHT) * fdr

    def defence_mult(self, fx: dict) -> float:
        """Goals-conceded multiplier against this opponent (higher = more goals expected)."""
        fdr = DEFENCE_FACTOR.get(fx["fdr"], 1.0)
        data = self.strength.defence_factor(fx["opp"], fx["home"]) if self.strength.available else None
        return fdr if data is None else R.DATA_WEIGHT * data + (1 - R.DATA_WEIGHT) * fdr

    def team_played(self, team_id: int) -> int:
        return self.teams.get(team_id, {}).get("played") or self.finished_gws

    def fixtures_for(self, team_id: int, gw: int) -> list[dict]:
        return self._fixtures.get((team_id, gw), [])

    def upcoming_gws(self, horizon: int) -> list[int]:
        start = self.next_gw or (self.current_gw + 1)
        return [gw for gw in range(start, start + horizon) if gw <= self.last_gw]

    def team_short(self, team_id: int) -> str:
        return self.teams.get(team_id, {}).get("short_name", "???")

    def fixture_string(self, team_id: int, gws: list[int]) -> str:
        parts = []
        for gw in gws:
            fx = self.fixtures_for(team_id, gw)
            if not fx:
                parts.append("-blank-")
                continue
            parts.append(
                "+".join(
                    f"{self.team_short(f['opp']).lower() if not f['home'] else self.team_short(f['opp'])}"
                    f"({f['fdr']})"
                    for f in fx
                )
            )
        return " ".join(parts)

    def selectable(self, p: dict) -> bool:
        return not p.get("removed") and p.get("can_select", True) and p.get("status") != "u"


# ---------------------------------------------------------------------------
# Projection model (deliberately simple and transparent)
# ---------------------------------------------------------------------------
def availability(p: dict) -> float:
    chance = p.get("chance_of_playing_next_round")
    if chance is not None:
        return chance / 100
    return {"a": 1.0, "d": 0.5}.get(p.get("status", "a"), 0.0)


def recovery_rate(p: dict) -> float:
    """How quickly a flagged player's availability returns to normal, week by week
    (fraction of the remaining doubt left after each gameweek). 0 = fit next week, 1 = never."""
    status = p.get("status", "a")
    news = (p.get("news") or "").lower()
    if status in ("u", "n"):  # left the club / on loan / not in squad
        return 1.0
    if "unknown return" in news or "expected back" in news and "unknown" in news:
        return 0.85
    if status == "s":  # suspensions are short and predictable
        return 0.3
    return 0.6


def reliability(p: dict, game: Game) -> float:
    """Share of finished gameweeks the player started (falls back to minutes)."""
    played = max(game.finished_gws, 1)
    if p.get("starts") is not None:
        season = min(1.0, p["starts"] / played)
    else:
        season = min(1.0, p.get("minutes", 0) / (60 * played))
    recent = game.recent.get(p["id"])
    if recent and recent.get("gws") and recent.get("has_starts"):
        # Recent starts matter as much as the season: catches rotation and players who've lost/won a place.
        return 0.5 * season + 0.5 * min(1.0, recent.get("starts", 0) / recent["gws"])
    return season


def base_rate(p: dict, game: Game) -> float:
    form = float(p.get("form") or 0)
    ppg = float(p.get("points_per_game") or 0)
    rate = 0.6 * form + 0.4 * ppg
    return rate * (0.4 + 0.6 * reliability(p, game))


def _poisson_at_least(lam: float, k: int) -> float:
    """P(X >= k) for X ~ Poisson(lam)."""
    if lam <= 0:
        return 0.0
    term, cdf = math.exp(-lam), 0.0
    for i in range(k):
        cdf += term
        term *= lam / (i + 1)
    return max(0.0, 1.0 - cdf)


def _poisson_floor_half(lam: float) -> float:
    """E[floor(X/2)] for X ~ Poisson(lam): FPL's -1 per 2 goals conceded."""
    term, total = math.exp(-lam), 0.0
    for i in range(30):
        total += term * (i // 2)
        term *= lam / (i + 1)
    return total


def _fx(fixture) -> dict:
    return fixture if isinstance(fixture, dict) else {"fdr": fixture, "opp": None, "home": True}


def xg_points(p: dict, game: Game, fixture) -> float | None:
    """Expected FPL points for 90 minutes against an opponent of difficulty `fdr`,
    built from underlying stats: xG, xA, expected goals conceded, saves and
    defensive contributions, scored with the game's own scoring rules.

    Per-90 stats are shrunk towards the position average in proportion to
    minutes played, so a striker with one lucky cameo doesn't top the charts.
    Returns None when the API doesn't provide the underlying stats."""
    if p.get("expected_goals_per_90") is None:
        return None
    pos = POSITIONS[p["element_type"]]
    s = game.scoring
    fx = _fx(fixture)
    if fx["opp"] is None:
        att, dfn = DIFFICULTY_FACTOR.get(fx["fdr"], 1.0), DEFENCE_FACTOR.get(fx["fdr"], 1.0)
    else:
        att, dfn = game.attack_mult(fx), game.defence_mult(fx)

    # Per-90 rates only apply for the minutes actually played: attackers are often
    # subbed off around the hour mark, so scale by minutes per start.
    starts = p.get("starts") or 0
    share = min(1.0, (p.get("minutes") or 0) / (starts * 90)) if starts else 1.0

    def stat(key: str) -> float:
        return game.shrunk(p, key) * share

    pts = s["long_play"]
    pts += stat("expected_goals_per_90") * s["goals_scored"][pos] * att
    pts += stat("expected_assists_per_90") * s["assists"] * att
    conceded = stat("expected_goals_conceded_per_90") * dfn
    pts += s["clean_sheets"][pos] * math.exp(-conceded)
    pts += s["goals_conceded"][pos] * _poisson_floor_half(conceded)
    if pos == "GKP":
        pts += s["saves"] * max(0.0, stat("saves_per_90") / 3 - 1 / 3)
    else:
        threshold = DC_THRESHOLD[pos]
        pts += s["defensive_contribution"][pos] * _poisson_at_least(stat("defensive_contribution_per_90"), threshold)
    if starts:
        pts += (p.get("bonus") or 0) / starts
    return pts


def fixture_points(p: dict, game: Game, fixture) -> float:
    fx = _fx(fixture)
    att = DIFFICULTY_FACTOR.get(fx["fdr"], 1.0) if fx["opp"] is None else game.attack_mult(fx)
    form_pts = base_rate(p, game) * att
    if game.model == "form":
        return form_pts
    xg = xg_points(p, game, fx)
    if xg is None:
        return form_pts
    # A non-starter earns roughly 1 point when he comes off the bench, 0 when he doesn't.
    rel = reliability(p, game)
    xg_pts = rel * xg + (1 - rel) * 0.5
    tilt = game.patterns.multiplier(p, fx) if game.patterns is not None and fx["opp"] is not None else 1.0
    if game.tactics is not None and fx["opp"] is not None:
        tilt *= game.tactics.multiplier(p, fx)
    tilt = max(0.8, min(1.2, tilt))  # the two learned tilts together never move a projection more than 20%
    if game.model == "xg":
        return xg_pts * tilt
    return (XG_WEIGHT * xg_pts + (1 - XG_WEIGHT) * form_pts) * tilt


RISK_WEIGHT = 0.4  # how strongly low confidence lowers a projection when making decisions


def confidence(p: dict, game: Game) -> tuple[float, str]:
    """How much to trust a player's projection, 0-1, plus a short explanation.

    Built from three things:
    - sample size: minutes played (about 10 full games is a solid sample),
    - nailedness: share of games started,
    - agreement: whether recent points are backed by underlying stats. A player
      scoring far above his xG/xA tends to cool off; one far below tends to bounce back.
    """
    mins = p.get("minutes") or 0
    sample = min(1.0, mins / 900)
    rel = reliability(p, game)
    form_pts = base_rate(p, game)
    xg = xg_points(p, game, 3)
    agree, note = 1.0, ""
    if xg is not None:
        xg_pts = rel * xg + (1 - rel) * 0.5
        top = max(form_pts, xg_pts)
        if top > 0:
            diff = (form_pts - xg_pts) / top
            agree = 1 - min(1.0, abs(diff))
            if diff > 0.3:
                note = "points running ahead of his underlying stats (may cool off)"
            elif diff < -0.3:
                note = "underlying stats better than recent points (due a rise)"
            else:
                note = "form backed by underlying stats"
    conf = 0.4 * sample + 0.3 * rel + 0.3 * agree
    if mins < 450:
        note = (note + "; " if note else "") + f"small sample ({mins} mins)"
    return round(conf, 2), note


def confidence_label(conf: float) -> str:
    return "high" if conf >= 0.8 else "medium" if conf >= 0.6 else "low"


def risk_adjusted(p: dict, game: Game, gws: list[int]) -> list[float]:
    """Projection shaded down for players we're less sure about: used for decisions,
    so the planner prefers steady, proven points over hot streaks and tiny samples."""
    conf, _ = confidence(p, game)
    factor = 1 - RISK_WEIGHT * (1 - conf)
    return [round(x * factor, 2) for x in project(p, game, gws)]


def project(p: dict, game: Game, gws: list[int]) -> list[float]:
    """Expected points per upcoming gameweek.

    Each fixture is scored by a blend of two models (see `fixture_points`):
    - underlying stats (xG, xA, clean-sheet odds, saves, defensive contributions),
    - recent output: 0.6*form + 0.4*points-per-game,
    both scaled by fixture difficulty and by how often the player starts.
    Doubles count twice, blanks score 0, and availability (chance of playing)
    is assumed to recover over the following weeks for flagged players: quickly
    for knocks and suspensions, slowly for injuries with an unknown return date,
    never for players who have left (see `recovery_rate`).
    """
    avail = availability(p)
    keep = recovery_rate(p)
    missing = R.unavailable_gws(p)
    ban = R.ban_risk(p, game.team_played(p["team"]), len(gws))
    out = []
    for i, gw in enumerate(gws):
        a = (1 - (1 - avail) * (keep**i)) * (1 - ban[i])
        if gw == game.next_gw and p["id"] in game.overrides:  # --doubt / --out: next gameweek only
            a *= game.overrides[p["id"]]
        fixtures = game.fixtures_for(p["team"], gw)
        pts = sum(fixture_points(p, game, f) for f in fixtures)
        if gw in missing:  # known absence (e.g. can't face parent club): lose one match
            pts = pts - pts / len(fixtures) if fixtures else 0.0
        out.append(round(pts * a, 2))
    return out


# ---------------------------------------------------------------------------
# Squad health
# ---------------------------------------------------------------------------
@dataclass
class PlayerRow:
    id: int
    name: str
    team: str
    position: str
    price: float
    form: float
    total_points: int
    selected_by: float
    fixtures: str
    projected: float
    next_gw: float
    starting: bool
    captain: bool
    vice: bool
    flags: list[str] = field(default_factory=list)
    news: str = ""
    set_pieces: list[str] = field(default_factory=list)
    price_note: str = ""                 # FPL's overnight price-change projection


def squad_health(game: Game, picks: list[dict], gws: list[int]) -> list[PlayerRow]:
    rows = []
    for pick in picks:
        p = game.players[pick["element"]]
        proj = project(p, game, gws)
        flags = []
        avail = availability(p)
        if avail == 0:
            flags.append("unavailable")
        elif avail < 1:
            flags.append(f"{int(avail * 100)}% to play")
        if reliability(p, game) < 0.5 and p["element_type"] != 1:
            flags.append("rarely starts")
        if gws and not game.fixtures_for(p["team"], gws[0]):
            flags.append("blank next GW")
        fdrs = [f["fdr"] for gw in gws[:3] for f in game.fixtures_for(p["team"], gw)]
        if fdrs and sum(fdrs) / len(fdrs) >= 4:
            flags.append("tough fixtures")
        if float(p.get("form") or 0) < 2 and avail > 0 and game.finished_gws >= 4:
            flags.append("poor form")
        ban = R.ban_risk(p, game.team_played(p["team"]), len(gws) + 1)
        if any(ban):
            flags.append("4 yellows: ban risk")
        for gw, why in R.unavailable_gws(p).items():
            if gw in gws:
                flags.append(f"misses GW{gw}")
        if R.price_trend(p) <= -R.PRICE_LIKELY:
            flags.append("price falling")
        rows.append(
            PlayerRow(
                id=p["id"],
                name=p["web_name"],
                team=game.team_short(p["team"]),
                position=POSITIONS[p["element_type"]],
                price=p["now_cost"] / 10,
                form=float(p.get("form") or 0),
                total_points=p.get("total_points", 0),
                selected_by=float(p.get("selected_by_percent") or 0),
                fixtures=game.fixture_string(p["team"], gws),
                projected=round(sum(proj), 1),
                next_gw=proj[0] if proj else 0.0,
                starting=pick["position"] <= 11,
                captain=bool(pick.get("is_captain")),
                vice=bool(pick.get("is_vice_captain")),
                flags=flags,
                news=p.get("news") or "",
                set_pieces=R.set_pieces(p),
                price_note=R.price_note(p),
            )
        )
    return rows


# ---------------------------------------------------------------------------
# Best lineup and captaincy for next gameweek
# ---------------------------------------------------------------------------
FORMATION_LIMITS = {"GKP": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}


def best_lineup(rows: list[PlayerRow]) -> dict:
    by_pos: dict[str, list[PlayerRow]] = defaultdict(list)
    for r in rows:
        by_pos[r.position].append(r)
    for pos in by_pos:
        by_pos[pos].sort(key=lambda r: r.next_gw, reverse=True)

    best = None
    lo, hi = FORMATION_LIMITS["DEF"], FORMATION_LIMITS["MID"]
    for d, m, f in product(range(lo[0], lo[1] + 1), range(hi[0], hi[1] + 1), range(1, 4)):
        if d + m + f != 10:
            continue
        if len(by_pos["DEF"]) < d or len(by_pos["MID"]) < m or len(by_pos["FWD"]) < f or not by_pos["GKP"]:
            continue
        xi = by_pos["GKP"][:1] + by_pos["DEF"][:d] + by_pos["MID"][:m] + by_pos["FWD"][:f]
        score = sum(r.next_gw for r in xi)
        if best is None or score > best[0]:
            best = (score, f"{d}-{m}-{f}", xi)
    if best is None:
        return {"formation": None, "starting": [], "bench": [], "captain": None, "vice": None, "expected": 0}

    score, formation, xi = best
    xi_ids = {r.id for r in xi}
    bench_outfield = sorted(
        (r for r in rows if r.id not in xi_ids and r.position != "GKP"), key=lambda r: r.next_gw, reverse=True
    )
    bench_gk = [r for r in rows if r.id not in xi_ids and r.position == "GKP"]
    caps = sorted((r for r in xi if r.position != "GKP"), key=lambda r: r.next_gw, reverse=True)
    current_xi = {r.id for r in rows if r.starting}
    return {
        "formation": formation,
        "starting": [r.name for r in xi],
        "bench": [r.name for r in bench_gk + bench_outfield],
        "captain": caps[0].name,
        "vice": caps[1].name if len(caps) > 1 else None,
        "captain_options": [(r.name, r.next_gw) for r in caps[:3]],
        "expected": round(score + caps[0].next_gw, 1),
        "changes_in": [r.name for r in xi if r.id not in current_xi],
        "changes_out": [r.name for r in rows if r.starting and r.id not in xi_ids],
    }


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------
@dataclass
class Transfer:
    out: str
    out_team: str
    into: str
    into_team: str
    position: str
    price_out: float
    price_in: float
    gain: float
    net_gain: float
    hit: bool


def estimate_free_transfers(history: dict, current_gw: int, max_bank: int = 5) -> int:
    """Estimate free transfers for the next deadline (rules since 2024/25: +1 per
    gameweek, up to 5 saved; in a Wildcard/Free Hit week saved transfers are kept but
    no new one is added).
    Real values can differ (e.g. special top-ups), so users can override this."""
    gws = {g["event"]: g for g in history.get("current", [])}
    chips = {c["event"]: c["name"] for c in history.get("chips", [])}
    if not gws:
        return 1
    start = min(gws)
    ft = 1
    for gw in range(start + 1, current_gw + 1):
        made = gws.get(gw, {}).get("event_transfers", 0)
        if chips.get(gw) in ("wildcard", "freehit"):
            continue
        ft = min(max_bank, max(ft - made, 0) + 1)
    return ft


def suggest_transfers(
    game: Game,
    squad_ids: list[int],
    bank: float,
    free_transfers: int,
    gws: list[int],
    limit: int = 5,
) -> list[Transfer]:
    proj_cache: dict[int, float] = {}

    def proj(pid: int) -> float:
        if pid not in proj_cache:
            proj_cache[pid] = sum(project(game.players[pid], game, gws))
        return proj_cache[pid]

    club_counts: dict[int, int] = defaultdict(int)
    for pid in squad_ids:
        club_counts[game.players[pid]["team"]] += 1
    squad = set(squad_ids)

    options = []  # (best gain, out player, ranked candidates)
    for pid in squad_ids:
        out = game.players[pid]
        budget = out["now_cost"] + round(bank * 10)
        cands = []
        for cand in game.players.values():
            if cand["id"] in squad or cand["element_type"] != out["element_type"]:
                continue
            if cand["now_cost"] > budget or not game.selectable(cand):
                continue
            count = club_counts[cand["team"]] - (1 if cand["team"] == out["team"] else 0)
            if count >= MAX_PER_CLUB:
                continue
            cands.append(cand)
        cands.sort(key=lambda c: proj(c["id"]), reverse=True)
        cands = cands[:5]
        if cands:
            options.append((proj(cands[0]["id"]) - proj(pid), out, cands))

    # Greedy: strongest upgrades first, each incoming player suggested only once.
    options.sort(key=lambda o: o[0], reverse=True)
    used: set[int] = set()
    suggestions = []
    for _, out, cands in options:
        best = next((c for c in cands if c["id"] not in used), None)
        if best is None:
            continue
        gain = proj(best["id"]) - proj(out["id"])
        if gain <= 0.5:
            continue
        used.add(best["id"])
        hit = free_transfers < 1
        suggestions.append(
            Transfer(
                out=out["web_name"],
                out_team=game.team_short(out["team"]),
                into=best["web_name"],
                into_team=game.team_short(best["team"]),
                position=POSITIONS[out["element_type"]],
                price_out=out["now_cost"] / 10,
                price_in=best["now_cost"] / 10,
                gain=round(gain, 1),
                net_gain=round(gain - (HIT_COST if hit else 0), 1),
                hit=hit,
            )
        )
    suggestions.sort(key=lambda t: t.gain, reverse=True)
    return suggestions[:limit]


# ---------------------------------------------------------------------------
# Season review
# ---------------------------------------------------------------------------
def season_review(game: Game, history: dict, picks_by_gw: dict[int, dict], live_by_gw: dict[int, dict]) -> dict:
    gws = history.get("current", [])
    chips = {c["event"]: c["name"] for c in history.get("chips", [])}
    hits = sum(g.get("event_transfers_cost", 0) for g in gws)
    bench = sum(g.get("points_on_bench", 0) for g in gws if chips.get(g["event"]) != "bboost")

    captain_lost = 0
    captain_rows = []
    for gw, picks in sorted(picks_by_gw.items()):
        live = live_by_gw.get(gw)
        if not live:
            continue
        stats = {e["id"]: e["stats"] for e in live.get("elements", [])}
        pts = lambda pid: stats.get(pid, {}).get("total_points", 0)  # noqa: E731
        mins = lambda pid: stats.get(pid, {}).get("minutes", 0)  # noqa: E731
        plist = picks.get("picks", [])
        cap = next((p for p in plist if p.get("is_captain")), None)
        vice = next((p for p in plist if p.get("is_vice_captain")), None)
        if not cap:
            continue
        effective = cap["element"]
        if mins(effective) == 0 and vice and mins(vice["element"]) > 0:
            effective = vice["element"]
        mult = 3 if picks.get("active_chip") == "3xc" else 2
        starters = [p["element"] for p in plist if p["position"] <= 11]
        best_id = max(starters, key=pts) if starters else effective
        lost = (pts(best_id) - pts(effective)) * (mult - 1)
        captain_lost += lost
        captain_rows.append(
            {
                "gw": gw,
                "captain": game.players.get(effective, {}).get("web_name", "?"),
                "captain_points": pts(effective),
                "best": game.players.get(best_id, {}).get("web_name", "?"),
                "best_points": pts(best_id),
                "lost": lost,
            }
        )

    vs_avg = [
        g["points"] - game.average_score[g["event"]]
        for g in gws
        if game.average_score.get(g["event"]) is not None
    ]
    best_gw = max(gws, key=lambda g: g["points"], default=None)
    worst_gw = min(gws, key=lambda g: g["points"], default=None)
    return {
        "gameweeks": len(vs_avg),
        "points_lost_to_hits": hits,
        "bench_points_wasted": bench,
        "captain_points_missed": captain_lost,
        "captain_correct": sum(1 for r in captain_rows if r["lost"] == 0),
        "captain_weeks": len(captain_rows),
        "worst_captain_calls": sorted(captain_rows, key=lambda r: r["lost"], reverse=True)[:3],
        "avg_vs_average": round(sum(vs_avg) / len(vs_avg), 1) if vs_avg else None,
        "weeks_above_average": sum(1 for v in vs_avg if v > 0),
        "best_gw": {"gw": best_gw["event"], "points": best_gw["points"]} if best_gw else None,
        "worst_gw": {"gw": worst_gw["event"], "points": worst_gw["points"]} if worst_gw else None,
        "rank_trend": [(g["event"], g.get("overall_rank")) for g in gws[-6:]],
    }


# ---------------------------------------------------------------------------
# Chips
# ---------------------------------------------------------------------------
def chip_status(game: Game, history: dict, rows: list[PlayerRow], horizon: int = 8) -> dict:
    used = history.get("chips", [])
    next_gw = game.next_gw or game.current_gw + 1

    available = []
    for window in game.chips:
        name = window["name"]
        start, stop = window.get("start_event", 1), window.get("stop_event", game.last_gw)
        if stop < next_gw:
            continue
        if any(c["name"] == name and start <= c["event"] <= stop for c in used):
            continue
        available.append({"chip": CHIP_LABELS.get(name, name), "until_gw": stop, "from_gw": start})
    available.sort(key=lambda c: (c["until_gw"], c["chip"]))

    doubles, blanks = {}, {}
    for gw in game.upcoming_gws(horizon):
        counts = {t: len(game.fixtures_for(t, gw)) for t in game.teams}
        if not any(counts.values()):  # nothing scheduled yet: unknown, not a blank
            continue
        d = [game.team_short(t) for t, n in counts.items() if n >= 2]
        b = [game.team_short(t) for t, n in counts.items() if n == 0]
        if d:
            doubles[gw] = d
        if b:
            blanks[gw] = b

    names = {c["chip"] for c in available if c["from_gw"] <= next_gw}
    tips = []
    for gw, teams in doubles.items():
        if len(teams) >= 4:
            if "Bench Boost" in names:
                tips.append(f"GW{gw} is a double for {len(teams)} teams: strong Bench Boost week.")
            if "Triple Captain" in names:
                tips.append(f"GW{gw}: consider Triple Captain on a premium with two fixtures.")
    for gw, teams in blanks.items():
        if len(teams) >= 4 and "Free Hit" in names:
            tips.append(f"GW{gw} is a blank for {len(teams)} teams: a Free Hit can rescue that week.")
    flagged = sum(1 for r in rows if r.flags)
    if flagged >= 5 and "Wildcard" in names:
        tips.append(f"{flagged} of your 15 players have problem flags: a Wildcard may beat taking hits.")
    expiring = [c for c in available if c["until_gw"] - next_gw <= 3 and c["from_gw"] <= next_gw]
    for c in expiring:
        tips.append(f"Your {c['chip']} expires after GW{c['until_gw']}. Use it or lose it.")

    return {"available": available, "doubles": doubles, "blanks": blanks, "tips": tips}

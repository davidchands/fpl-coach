"""Research layer: every extra piece of evidence the FPL API offers, turned into
numbers the projection model can use.

- Team strength from data: each club's expected goals for and against per match,
  home and away. FPL's own strength ratings are blank in 2026/27, and its 1-5
  difficulty scale is coarse, so opponents are rated from what actually happens.
- Recent form: minutes, starts, xG, xA, xGC and defensive actions over the last
  few gameweeks (from the per-gameweek "live" data), blended with the season.
- Set pieces: penalty, corner and free-kick takers.
- Suspension risk: Premier League players on 4 yellow cards are one booking from
  a one-match ban until their club's 19th league game (FA rules, 2026/27).
- Price changes: FPL's own overnight price-change projections (likelihood -5..+5;
  only the extremes are acted on, because most players sit between -3 and +3).
- Known absences: "scout risks", e.g. loan players who can't face their parent club.

Not used: FPL's own "ep_next" expected points. In 2026/27 it equals each player's
form exactly, so it adds no independent information.
"""

from __future__ import annotations

from collections import defaultdict

RECENT_GWS = 4               # gameweeks of recent form to fetch
RECENT_WEIGHT = 0.35         # weight of recent per-90 stats vs the season
RECENT_MIN_MINUTES = 180     # need at least two full games before trusting recent stats
YELLOW_BAN_AT = 5            # bookings for a one-match ban...
YELLOW_CUTOFF_GAMES = 19     # ...if reached within the club's first 19 league games
HOME_ATTACK = 1.10           # home sides create ~10% more, away ~9% less
AWAY_ATTACK = 0.91
DATA_WEIGHT = 0.65           # data-driven opponent rating vs FPL's FDR
STRENGTH_SHRINK = 0.3        # pull team ratings 30% towards average (small samples)


# ---------------------------------------------------------------------------
# Team strength
# ---------------------------------------------------------------------------
class TeamStrength:
    """Expected goals for/against per match for every club, from player data."""

    def __init__(self, players: dict[int, dict], teams: dict[int, dict], finished_gws: int) -> None:
        xg_for: dict[int, float] = defaultdict(float)
        gk_min: dict[int, float] = defaultdict(float)
        gk_xgc: dict[int, float] = defaultdict(float)
        for p in players.values():
            mins = p.get("minutes") or 0
            if p.get("expected_goals_per_90") is None or not mins:
                continue
            xg_for[p["team"]] += float(p["expected_goals_per_90"]) * mins / 90
            if p["element_type"] == 1 and p.get("expected_goals_conceded_per_90") is not None:
                gk_min[p["team"]] += mins
                gk_xgc[p["team"]] += float(p["expected_goals_conceded_per_90"]) * mins
        self.attack: dict[int, float] = {}
        self.defence: dict[int, float] = {}  # expected goals conceded per match (higher = leakier)
        for t, team in teams.items():
            games = team.get("played") or finished_gws or 1
            if xg_for.get(t):
                self.attack[t] = xg_for[t] / games
            if gk_min.get(t):
                self.defence[t] = gk_xgc[t] / gk_min[t]
        self.avg_attack = sum(self.attack.values()) / len(self.attack) if self.attack else 0.0
        self.avg_defence = sum(self.defence.values()) / len(self.defence) if self.defence else 0.0

    @property
    def available(self) -> bool:
        return bool(self.attack and self.defence and self.avg_attack and self.avg_defence)

    def _shrink(self, ratio: float) -> float:
        return (1 - STRENGTH_SHRINK) * ratio + STRENGTH_SHRINK

    def attack_factor(self, opp: int, home: bool) -> float | None:
        """How much easier than average it is to score against `opp` (1.0 = average)."""
        if opp not in self.defence or not self.avg_defence:
            return None
        return self._shrink(self.defence[opp] / self.avg_defence) * (HOME_ATTACK if home else AWAY_ATTACK)

    def defence_factor(self, opp: int, home: bool) -> float | None:
        """How many more goals than average `opp` is expected to score (1.0 = average)."""
        if opp not in self.attack or not self.avg_attack:
            return None
        return self._shrink(self.attack[opp] / self.avg_attack) * (AWAY_ATTACK if home else HOME_ATTACK)

    def table(self, team_short) -> list[dict]:
        rows = [{"team": team_short(t), "xg_for": round(self.attack.get(t, 0), 2),
                 "xg_against": round(self.defence.get(t, 0), 2)} for t in self.attack]
        return sorted(rows, key=lambda r: r["xg_for"] - r["xg_against"], reverse=True)


# ---------------------------------------------------------------------------
# Recent form
# ---------------------------------------------------------------------------
def recent_form(live_by_gw: dict[int, dict]) -> dict[int, dict]:
    """Sum the last few gameweeks of per-player stats from event/{gw}/live/."""
    out: dict[int, dict] = defaultdict(lambda: defaultdict(float))
    for gw, live in live_by_gw.items():
        for e in live.get("elements", []):
            st, r = e.get("stats", {}), out[e["id"]]
            r["gws"] += 1
            for key in ("minutes", "starts", "expected_goals", "expected_assists", "expected_goals_conceded",
                        "defensive_contribution", "total_points", "bonus"):
                if key in st:  # missing data must never be read as zero
                    r[key] += float(st.get(key) or 0)
                    r["has_" + key] = 1
    return {pid: dict(v) for pid, v in out.items()}


def recent_per90(recent: dict | None, key: str) -> float | None:
    if not recent or recent.get("minutes", 0) < RECENT_MIN_MINUTES or not recent.get("has_" + key):
        return None
    return recent.get(key, 0.0) * 90 / recent["minutes"]


RECENT_KEYS = {
    "expected_goals_per_90": "expected_goals",
    "expected_assists_per_90": "expected_assists",
    "expected_goals_conceded_per_90": "expected_goals_conceded",
    "defensive_contribution_per_90": "defensive_contribution",
}


# ---------------------------------------------------------------------------
# Player details
# ---------------------------------------------------------------------------
def set_pieces(p: dict) -> list[str]:
    roles = []
    if p.get("penalties_order") == 1:
        roles.append("first-choice penalty taker")
    elif p.get("penalties_order") == 2:
        roles.append("second-choice penalty taker")
    if p.get("corners_and_indirect_freekicks_order") == 1:
        roles.append("takes corners")
    if p.get("direct_freekicks_order") == 1:
        roles.append("takes direct free kicks")
    return roles


PRICE_LIKELY = 4   # |likelihood| >= 4: change expected tonight
PRICE_SOON = 3     # |likelihood| == 3: building towards a change


def price_trend(p: dict) -> int:
    """FPL's likelihood of a price change tonight, -5 (fall) .. +5 (rise)."""
    for proj in p.get("price_change_projections") or []:
        if proj.get("offset") == 0:
            return int(proj.get("likelihood") or 0)
    return 0


def price_note(p: dict) -> str:
    t = price_trend(p)
    if t >= PRICE_LIKELY:
        return "price likely to rise tonight"
    if t >= PRICE_SOON:
        return "price may rise soon"
    if t <= -PRICE_LIKELY:
        return "price likely to fall tonight"
    if t <= -PRICE_SOON:
        return "price may fall soon"
    return ""


def unavailable_gws(p: dict) -> dict[int, str]:
    """Gameweeks a player is known to miss (e.g. loanees v their parent club)."""
    out = {}
    for r in p.get("scout_risks") or []:
        if r.get("gameweek") and r.get("property") in ("loan_ineligible", "suspended", "unavailable"):
            out[int(r["gameweek"])] = r.get("notes") or r["property"]
    return out


def booking_rate(p: dict) -> float:
    starts = max(p.get("starts") or 0, 1)
    return min(0.4, max(0.05, (p.get("yellow_cards") or 0) / starts))


def ban_risk(p: dict, team_played: int, weeks_ahead: int) -> list[float]:
    """Chance the player is serving a yellow-card ban in each of the next weeks."""
    yc = p.get("yellow_cards") or 0
    if yc != YELLOW_BAN_AT - 1 or team_played >= YELLOW_CUTOFF_GAMES:
        return [0.0] * weeks_ahead
    rate = booking_rate(p)
    out, clean = [], 1.0
    for i in range(weeks_ahead):
        if i == 0:
            out.append(0.0)  # can't be banned before he's booked
            continue
        games_before = team_played + i  # the booking had to come in a game before the cut-off
        p_book = rate if games_before <= YELLOW_CUTOFF_GAMES else 0.0
        out.append(clean * p_book)
        clean *= 1 - p_book
    return out


def fpl_expected(p: dict) -> float | None:
    try:
        return float(p.get("ep_next")) if p.get("ep_next") is not None else None
    except (TypeError, ValueError):
        return None

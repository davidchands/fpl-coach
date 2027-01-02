"""Weekly decision review: what you did, what the tool advised, and what actually happened.

One gameweek's points are mostly luck, so every decision is judged twice:

  * actual points:       what the players really scored
  * points from chances: the same score, but goals and assists replaced by what their chances
                         were worth (xG and xA), i.e. what a typical week with those chances gives

and, when the plan log has it, against the projection made before the deadline:

  * lost on points, not on chances        -> "good decision, bad luck" (finishing)
  * lost on both, but the data favoured it -> "right call, lost this week" (the other player
                                              genuinely got better chances; nothing to fix)
  * lost on both, and the data didn't       -> "missed"
"""

from __future__ import annotations

from datetime import datetime

from .analysis import POSITIONS, Game

CLOSE = 1.0  # differences under a point count as a draw


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_final(event: dict) -> bool:
    """Whether a gameweek's points are settled. Until FPL marks it finished and checked, bonus
    points and auto-subs can change, so provisional scores mustn't be cached as the final ones."""
    return bool(event.get("finished") and event.get("data_checked", True))


def last_finished_gw(game: Game, fixtures: list) -> int | None:
    """Latest gameweek whose matches have all been played."""
    done = None
    for e in game.events:
        fx = [f for f in fixtures if f.get("event") == e["id"]]
        if fx and all(f.get("finished") or f.get("finished_provisional") for f in fx):
            done = e["id"]
    return done


class _Points:
    def __init__(self, game: Game, live: dict) -> None:
        self.game = game
        self.stats = {e["id"]: e.get("stats") or {} for e in live.get("elements", [])}

    def actual(self, pid: int) -> float:
        return _f(self.stats.get(pid, {}).get("total_points"))

    def chances(self, pid: int) -> float:
        """Actual points with goals and assists swapped for xG and xA."""
        st = self.stats.get(pid, {})
        pos = POSITIONS[self.game.players[pid]["element_type"]]
        goal = self.game.scoring["goals_scored"][pos]
        assist = self.game.scoring["assists"]
        return (_f(st.get("total_points")) - goal * _f(st.get("goals_scored")) - assist * _f(st.get("assists"))
                + goal * _f(st.get("expected_goals")) + assist * _f(st.get("expected_assists")))

    def line(self, pid: int) -> str:
        st = self.stats.get(pid, {})
        bits = [f"{int(self.actual(pid))} pts"]
        if st.get("goals_scored"):
            bits.append(f"{st['goals_scored']}G")
        if st.get("assists"):
            bits.append(f"{st['assists']}A")
        bits.append(f"xG {_f(st.get('expected_goals')):.2f}, xA {_f(st.get('expected_assists')):.2f}")
        return ", ".join(bits)


def verdict(actual: float, chances: float, expected: float | None = None) -> str:
    """Judge one transfer on three numbers (each: player bought minus player sold):
    expected = the projection before the deadline, chances = points from chances, actual = real points."""
    if actual > CLOSE:
        return "worked" if chances >= -CLOSE else "got lucky"
    if actual >= -CLOSE:
        return "about even"
    if chances >= -CLOSE:
        return "good decision, bad luck"        # the chances were there; the finishing wasn't
    if expected is None:
        return "lost this week"                 # no saved projection to judge the decision itself
    if expected >= 0:
        return "right call, lost this week"     # the data favoured it; the other player got better chances
    return "missed"


def _judge(pts: _Points, game: Game, o: int, i: int, who: str, expected: float | None) -> dict:
    a = pts.actual(i) - pts.actual(o)
    c = pts.chances(i) - pts.chances(o)
    po, pi = game.players[o], game.players[i]
    return {
        "who": who, "out": po["web_name"], "into": pi["web_name"],
        "out_line": pts.line(o), "in_line": pts.line(i),
        "expected_gain": None if expected is None else round(expected, 1),
        "actual_gain": round(a, 1), "chance_gain": round(c, 1), "verdict": verdict(a, c, expected),
    }


def review_gameweek(client, game: Game, team_id: int, gw: int, log: list[dict]) -> dict:
    ev = next((e for e in game.events if e["id"] == gw), {})
    final = is_final(ev)
    live = client.live(gw, finished=final)
    pts = _Points(game, live)
    picks = client.picks(team_id, gw, finished=final)
    try:
        made = [(t["element_out"], t["element_in"]) for t in client.transfers(team_id) if t.get("event") == gw]
    except Exception:  # noqa: BLE001 - the review is a bonus: never fail a run because of it
        made = []
    made = [(o, i) for o, i in made if o in game.players and i in game.players]

    deadline = _when(ev.get("deadline_time"))
    advice = None
    for entry in log:
        if entry.get("gw") != gw:
            continue
        t = _when(entry.get("time"))
        if deadline is None or t is None or t <= deadline:
            advice = entry  # the last run before the deadline wins
    expected: dict[tuple[int, int], float] = {}
    for kind in ("transfers", "deferred"):
        for m in (advice or {}).get(kind, []):
            if m.get("proj_in") is not None and m.get("proj_out") is not None:
                expected[(m["out_id"], m["in_id"])] = m["proj_in"] - m["proj_out"]
    tool_moves = [(m["out_id"], m["in_id"]) for m in (advice or {}).get("transfers", [])]
    tool_waits = [(m["out_id"], m["in_id"]) for m in (advice or {}).get("deferred", [])]

    yours = [_judge(pts, game, o, i, "both" if (o, i) in tool_moves else "you", expected.get((o, i)))
             for o, i in made]
    skipped = [_judge(pts, game, o, i, "tool only", expected.get((o, i))) for o, i in tool_moves
               if (o, i) not in made]
    waited = [_judge(pts, game, o, i, "tool said wait", expected.get((o, i))) for o, i in tool_waits
              if (o, i) not in made]

    starters = [p["element"] for p in picks.get("picks", []) if p["position"] <= 11]
    cap_id = next((p["element"] for p in picks.get("picks", []) if p.get("is_captain")), None)
    best_id = max(starters, key=pts.actual) if starters else None
    by_name = {game.players[pid]["web_name"]: pid for pid in starters}
    tool_cap = (advice or {}).get("captain")
    captain = {
        "yours": game.players[cap_id]["web_name"] if cap_id else None,
        "yours_points": pts.actual(cap_id) if cap_id else None,
        "tool": tool_cap,
        "tool_points": pts.actual(by_name[tool_cap]) if tool_cap in by_name else None,
        "best": game.players[best_id]["web_name"] if best_id else None,
        "best_points": pts.actual(best_id) if best_id else None,
    }
    eh = picks.get("entry_history") or {}
    return {
        "gw": gw,
        "your_points": eh.get("points"),
        "hit_cost": eh.get("event_transfers_cost", 0),
        "average": ev.get("average_entry_score"),
        "had_advice": advice is not None,
        "advice_time": (advice or {}).get("time"),
        "transfers": yours,
        "tool_only": skipped,
        "tool_waited": waited,
        "captain": captain,
    }

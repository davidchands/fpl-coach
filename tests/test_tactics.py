"""Tests for the 'how teams play' layer on synthetic seasons where the truth is known."""

import random

from fpl_coach.tactics import Tactics, _team_matches

N_TEAMS = 10
ROUNDS = 18


def _schedule():
    teams = list(range(1, N_TEAMS + 1))
    rounds = []
    for r in range(N_TEAMS - 1):
        pairs = [(teams[i], teams[-1 - i]) for i in range(N_TEAMS // 2)]
        rounds.append(pairs)
        teams = [teams[0]] + [teams[-1]] + teams[1:-1]
    rounds += [[(a, h) for h, a in rs] for rs in rounds]  # second half: reverse venues
    return rounds[:ROUNDS]


def make_season(signal: str | None, seed: int = 7):
    """10 teams; team t is stronger with higher t. Each team: GK, 2 DEF, 2 MID, 1 FWD.

    signal="share": an attacker's goal/assist chance depends only on his share of his team's
    threat, while his xG is pure noise, so the baseline model can't see it but the threat-share
    factor can. signal=None: goals/assists are pure noise."""
    rng = random.Random(seed)
    players, pid = {}, 0
    involvement = {}
    for t in range(1, N_TEAMS + 1):
        for et, n in ((1, 1), (2, 2), (3, 2), (4, 1)):
            for _ in range(n):
                pid += 1
                players[pid] = {"id": pid, "team": t, "element_type": et, "web_name": f"P{pid}"}
                involvement[pid] = rng.choice([0.1, 0.45]) if et >= 3 else 0.02
    team_inv = {t: sum(v for k, v in involvement.items() if players[k]["team"] == t) for t in range(1, N_TEAMS + 1)}
    fixtures, live, fid = [], {}, 0
    for gw, pairs in enumerate(_schedule(), start=1):
        elements = []
        for h, a in pairs:
            fid += 1
            fixtures.append({"id": fid, "event": gw, "team_h": h, "team_a": a, "team_h_score": 1, "team_a_score": 1})
            for team, opp in ((h, a), (a, h)):
                team_threat = 40 + 8 * team + rng.uniform(-5, 5)
                for p in (q for q in players.values() if q["team"] == team):
                    inv = involvement[p["id"]] / team_inv[team]
                    if signal == "share":
                        ret = rng.random() < (0.55 if involvement[p["id"]] > 0.3 else 0.08) and p["element_type"] >= 3
                    else:
                        ret = rng.random() < 0.25 and p["element_type"] >= 3
                    elements.append({"id": p["id"], "explain": [{"fixture": fid, "stats": []}], "stats": {
                        "minutes": 90, "starts": 1, "expected_goals": round(rng.uniform(0, 0.4), 2),
                        "expected_assists": round(rng.uniform(0, 0.2), 2),
                        "threat": round(team_threat * inv, 1), "creativity": round(team_threat * inv * 0.8, 1),
                        "tackles": 2, "clearances_blocks_interceptions": 30 - 2 * team if p["element_type"] == 2 else 1,
                        "recoveries": 4, "saves": 3 if p["element_type"] == 1 else 0,
                        "goals_scored": 1 if ret else 0, "assists": 0,
                        "clean_sheets": 1 if rng.random() < 0.3 and p["element_type"] <= 2 else 0,
                    }})
        live[gw] = {"elements": elements}
    return players, fixtures, live


def test_control_follows_team_strength():
    players, fixtures, live = make_season(None)
    tac = Tactics(players, fixtures, live)
    prof = tac.profiles(lambda t: f"T{t}")
    order = [r["team"] for r in prof]
    assert order[0] == f"T{N_TEAMS}" and order[-1] == "T1"
    assert "controls games" in prof[0]["labels"] or prof[0]["control"] > 0.55
    assert any("pinned back" in lab for lab in prof[-1]["labels"])
    # weak teams make more clearances/blocks: deep-defending is highest for team 1
    assert max(prof, key=lambda r: r["deep_defending"])["team"] == "T1"


def test_noise_switches_on_no_style_factor():
    players, fixtures, live = make_season(None)
    tac = Tactics(players, fixtures, live)
    assert tac.groups["ATT"].used == []
    p = players[5]  # a midfielder
    fx = {"opp": 2 if p["team"] != 2 else 3, "home": True}
    assert tac.multiplier(p, fx) == 1.0


def test_real_signal_is_found_and_tilts_projections():
    players, fixtures, live = make_season("share")
    tac = Tactics(players, fixtures, live)
    gm = tac.groups["ATT"]
    assert "threat_share" in gm.used or "xg_share" in gm.used or gm.used, gm.tests
    assert gm.used[0] in ("threat_share",), gm.used
    mids = [p for p in players.values() if p["element_type"] == 3]
    high = max(mids, key=lambda p: tac.player(p["id"])["threat_share"])
    low = min(mids, key=lambda p: tac.player(p["id"])["threat_share"])
    fx_h = {"opp": 1 if high["team"] != 1 else 2, "home": True}
    fx_l = {"opp": 1 if low["team"] != 1 else 2, "home": True}
    assert tac.multiplier(high, fx_h) > 1.0 > tac.multiplier(low, fx_l)
    lo, hi = 0.9, 1.1
    assert lo <= tac.multiplier(low, fx_l) and tac.multiplier(high, fx_h) <= hi
    summary = tac.summary()["ATT"]
    assert summary["used"] and summary["tested"][0]["used"]


def test_mid_season_transfer_is_not_counted_for_the_wrong_club():
    players, fixtures, live = make_season(None)
    mover = 5  # plays for team 1 in the data, but FPL now lists him at team 9
    players[mover] = {**players[mover], "team": 9}
    matches, apps = _team_matches(players, fixtures, live)
    fx_team = {f["id"]: (f["team_h"], f["team_a"]) for f in fixtures}
    for a in apps:
        if a["id"] == mover:
            assert 9 in fx_team[a["key"][0]]
    assert all(m["team"] in fx_team[m["fixture"]] for m in matches.values())


def test_matchup_notes_explain_the_fixture():
    players, fixtures, live = make_season("share")
    tac = Tactics(players, fixtures, live)
    star = max((p for p in players.values() if p["element_type"] >= 3 and p["team"] == N_TEAMS),
               key=lambda p: tac.player(p["id"])["threat_share"])
    good, bad = tac.matchup_notes(star, {"opp": 1, "home": True}, lambda t: f"T{t}")
    text = " ".join(good)
    assert "dangerous play" in text and f"T{N_TEAMS}" in text
    defender = next(p for p in players.values() if p["element_type"] == 2 and p["team"] == N_TEAMS)
    good_d, _ = tac.matchup_notes(defender, {"opp": 1, "home": True}, lambda t: f"T{t}")
    assert any("create little" in g for g in good_d)


def test_blank_stats_give_no_labels_or_reasons():
    """If FPL leaves the style stats empty, nothing should be ranked or labelled."""
    players, fixtures, live = make_season(None)
    for g in live.values():
        for e in g["elements"]:
            for k in ("threat", "creativity", "tackles", "clearances_blocks_interceptions", "recoveries", "saves"):
                e["stats"][k] = 0
    tac = Tactics(players, fixtures, live)
    assert all(not [lab for lab in r["labels"] if "chances" not in lab and "striker" not in lab]
               for r in tac.profiles(lambda t: f"T{t}"))
    p = next(q for q in players.values() if q["element_type"] == 3 and q["team"] == N_TEAMS)
    good, bad = tac.matchup_notes(p, {"opp": 1, "home": True}, lambda t: f"T{t}")
    assert good == [] and bad == []

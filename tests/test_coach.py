import json
from collections import Counter

import pytest

from fpl_coach import analysis as A
from fpl_coach.cli import main
from fpl_coach.coach import analyze_team

from .fake_data import BLANK_GW, BLANK_TEAMS, CURRENT_GW, DOUBLE_GW, FakeClient


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def game(client):
    return A.Game(client.bootstrap(), client.fixtures())


def test_game_context(game):
    assert game.current_gw == CURRENT_GW
    assert game.next_gw == CURRENT_GW + 1
    assert game.upcoming_gws(5) == [11, 12, 13, 14, 15]
    assert len(game.fixtures_for(1, DOUBLE_GW)) == 2
    assert game.fixtures_for(5, BLANK_GW) == []


def test_projection_respects_doubles_blanks_and_injuries(game):
    p = dict(game.players[1])  # ARS starting GK, ARS has two fixtures in the double
    single_gw = next(gw for gw in range(11, 20) if len(game.fixtures_for(1, gw)) == 1)
    dbl, single = A.project(p, game, [DOUBLE_GW, single_gw])
    assert dbl > single > 0
    blanker = next(x for x in game.players.values() if x["team"] == 5)
    assert A.project(blanker, game, [BLANK_GW]) == [0]

    injured = dict(p, chance_of_playing_next_round=0)
    inj = A.project(injured, game, [11, 12, 15])
    assert inj[0] == 0 and inj[1] > 0  # assumed to recover over time


def test_transfers_are_legal(game, client):
    squad = client.squad
    suggestions = A.suggest_transfers(game, squad, bank=1.5, free_transfers=1, gws=game.upcoming_gws(5), limit=15)
    assert suggestions, "fake squad has obvious weak links (benchwarmers)"
    names = {p["web_name"]: p for p in game.players.values()}
    club_counts = Counter(game.players[pid]["team"] for pid in squad)
    for t in suggestions:
        out, new = names[t.out], names[t.into]
        assert out["element_type"] == new["element_type"]
        assert new["now_cost"] <= out["now_cost"] + 15
        assert new["id"] not in squad
        after = club_counts[new["team"]] - (1 if new["team"] == out["team"] else 0) + 1
        assert after <= A.MAX_PER_CLUB
        assert not t.hit
    assert len({t.into for t in suggestions}) == len(suggestions)  # no duplicate targets
    gains = [t.gain for t in suggestions]
    assert gains == sorted(gains, reverse=True)


def test_hit_applied_without_free_transfers(game, client):
    s = A.suggest_transfers(game, client.squad, 1.5, 0, game.upcoming_gws(5))
    assert all(t.hit and t.net_gain == round(t.gain - 4, 1) for t in s)


def test_best_lineup_is_valid_formation(game, client):
    rows = A.squad_health(game, client.picks(123, 10)["picks"], game.upcoming_gws(5))
    lu = A.best_lineup(rows)
    d, m, f = map(int, lu["formation"].split("-"))
    assert d + m + f == 10 and 3 <= d <= 5 and 2 <= m <= 5 and 1 <= f <= 3
    assert len(lu["starting"]) == 11 and len(lu["bench"]) == 4
    assert lu["bench"][0].split("-")[1].startswith("G")  # backup keeper first on the bench
    assert lu["captain"] in lu["starting"]


def test_flags(game, client):
    rows = A.squad_health(game, client.picks(123, 10)["picks"], game.upcoming_gws(5))
    bench_mid = next(r for r in rows if r.name == "NEW-M5")
    assert not bench_mid.starting
    assert "rarely starts" in bench_mid.flags


def test_free_transfer_estimate(client):
    # transfers in GW3, 6, 9 (one each); wildcard in GW4 keeps transfers
    ft = A.estimate_free_transfers(client.history(123), CURRENT_GW)
    assert 1 <= ft <= 5
    history = {"current": [{"event": g, "event_transfers": 0} for g in range(1, 11)], "chips": []}
    assert A.estimate_free_transfers(history, 10) == 5  # capped
    history["current"][-1]["event_transfers"] = 3
    assert A.estimate_free_transfers(history, 10) == 3


def test_free_transfers_match_real_hits():
    # Real pattern: wildcard in GW4, then 3 transfers in GW8 cost -8, so only 1 FT was banked.
    made = {2: 1, 3: 1, 6: 2, 7: 1, 8: 3, 9: 1, 10: 1}
    history = {"current": [{"event": g, "event_transfers": made.get(g, 0)} for g in range(1, 12)],
               "chips": [{"name": "wildcard", "event": 4}]}
    assert A.estimate_free_transfers(history, 7) == 1  # FTs available for GW8: 3 transfers -> -8
    assert A.estimate_free_transfers(history, 11) == 2


def test_captain_is_never_a_goalkeeper(game, client):
    rows = A.squad_health(game, client.picks(123, 10)["picks"], game.upcoming_gws(5))
    for r in rows:
        if r.position == "GKP":
            r.next_gw = 99.0
    lu = A.best_lineup(rows)
    assert all(not n.split("-")[1].startswith("G") for n, _ in lu["captain_options"])


def test_chip_status(game, client):
    rows = A.squad_health(game, client.picks(123, 10)["picks"], game.upcoming_gws(8))
    chips = A.chip_status(game, client.history(123), rows)
    available = {c["chip"] for c in chips["available"]}
    # first-half wildcard/bboost used and the first window is over anyway: all second-half chips remain
    assert available == {"Wildcard", "Free Hit", "Bench Boost", "Triple Captain"}
    assert DOUBLE_GW in chips["doubles"] and BLANK_GW in chips["blanks"]
    assert any("Bench Boost" in t for t in chips["tips"])
    assert any("Free Hit" in t for t in chips["tips"])


def test_season_review(client):
    report = analyze_team(client, 123)
    rv = report["review"]
    assert rv["points_lost_to_hits"] == 4
    assert rv["bench_points_wasted"] == 5 * (CURRENT_GW - 1)  # bench boost week excluded
    assert rv["captain_weeks"] == CURRENT_GW
    assert rv["captain_points_missed"] >= 0
    assert rv["best_gw"]["gw"] == CURRENT_GW


def test_cli_text_and_json(client, capsys):
    assert main(["analyze", "123", "--free-transfers", "2"], client=client) == 0
    text = capsys.readouterr().out
    for section in ("Squad health", "Your plan for GW", "More transfer ideas", "Chip plan", "Season review"):
        assert section in text

    assert main(["analyze", "123", "--json", "--no-review"], client=client) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["team"]["bank"] == 1.5 and "review" not in data


def test_cli_bad_team(client, capsys):
    assert main(["analyze", "999"], client=client) == 1
    assert "error" in capsys.readouterr().err


# --- underlying-stats model -------------------------------------------------
def test_poisson_helpers():
    assert A._poisson_at_least(0, 3) == 0
    assert abs(A._poisson_at_least(10, 10) - 0.5421) < 1e-3
    assert abs(A._poisson_floor_half(2.0) - 0.7546) < 1e-3  # E[floor(X/2)], X~Poisson(2)


def test_xg_points_by_hand(client):
    b = client.bootstrap()
    fwd = dict(next(p for p in b["elements"] if p["element_type"] == 4), minutes=10**9)  # no shrinkage
    fwd.update(expected_goals_per_90=0.6, expected_assists_per_90=0.1, defensive_contribution_per_90=0,
               expected_goals_conceded_per_90=1.0, bonus=0, starts=10)
    game = A.Game(b, client.fixtures())
    # 2 (appearance) + 0.6*4 (goals) + 0.1*3 (assists) + 0 (no CS/DC points for forwards)
    assert abs(A.xg_points(fwd, game, 3) - 4.7) < 1e-6
    assert A.xg_points(fwd, game, 1) > A.xg_points(fwd, game, 5)


def test_defender_clean_sheet_value(client):
    b = client.bootstrap()
    d = dict(next(p for p in b["elements"] if p["element_type"] == 2), minutes=10**9)
    game = A.Game(b, client.fixtures())
    leaky = A.xg_points(dict(d, expected_goals_conceded_per_90=2.5), game, 3)
    tight = A.xg_points(dict(d, expected_goals_conceded_per_90=0.7), game, 3)
    assert tight - leaky > 1.5


def test_shrinkage_tames_small_samples(client):
    b = client.bootstrap()
    game = A.Game(b, client.fixtures())
    cameo = dict(next(p for p in b["elements"] if p["element_type"] == 4), minutes=45, expected_goals_per_90=2.0)
    assert game.shrunk(cameo, "expected_goals_per_90") < 0.4 * 2.0  # pulled most of the way to the average


def test_models_fall_back_without_xg(client):
    b = client.bootstrap()
    for p in b["elements"]:
        p.pop("expected_goals_per_90")
    game = A.Game(b, client.fixtures(), model="xg")
    p = b["elements"][0]
    assert A.fixture_points(p, game, 3) == A.base_rate(p, game)


def test_model_choice_changes_projection(client):
    b, f = client.bootstrap(), client.fixtures()
    p = b["elements"][3]
    results = {m: A.project(p, A.Game(b, f, model=m), [11, 12]) for m in A.MODELS}
    assert len({tuple(v) for v in results.values()}) == 3
    with pytest.raises(ValueError):
        A.Game(b, f, model="vibes")


def test_cli_model_flag(client, capsys):
    assert main(["analyze", "123", "--model", "xg", "--no-review"], client=client) == 0
    assert "model: xg" in capsys.readouterr().out


# --- gameweek planner -------------------------------------------------------
from fpl_coach import planner as P  # noqa: E402


def test_best_xi_picks_formation_and_doubles_captain():
    players = [(1, 5), (1, 1)] + [(2, x) for x in (6, 5, 4, 1, 1)] + [(3, x) for x in (8, 3, 3, 2, 2)] + [(4, x) for x in (7, 1, 1)]
    score, formation, bench = P._best_xi(players)
    # best: GK 5 + DEF 6,5,4 + MID 8,3,3,2 + FWD 7,1  -> 3-4-3 = 44, +8 captain
    # Best 10 outfielders within the rules: 8,7,6,5,4,3,3,2,2,1 = 41; + GK 5 + captain 8 (doubles the 8)
    assert sum(formation) == 10 and formation[0] >= 3
    assert score == 54
    assert bench == sum(p for _, p in players) - (54 - 8)


def _check_plan_is_legal(plan, game, squad, bank):
    ids_by_name = {p["web_name"]: p for p in game.players.values()}
    out = [ids_by_name[t.out] for t in plan.transfers]
    inn = [ids_by_name[t.into] for t in plan.transfers]
    final = [pid for pid in squad if pid not in {p["id"] for p in out}] + [p["id"] for p in inn]
    assert len(final) == 15 == len(set(final))
    assert sum(p["now_cost"] for p in inn) <= sum(p["now_cost"] for p in out) + round(bank * 10)
    assert Counter(game.players[pid]["element_type"] for pid in final) == {1: 2, 2: 5, 3: 5, 4: 3}
    assert max(Counter(game.players[pid]["team"] for pid in final).values()) <= 3
    assert len(plan.starting) == 11 and len(plan.bench) == 4
    d, m, f = map(int, plan.formation.split("-"))
    assert d + m + f == 10 and 3 <= d <= 5 and 2 <= m <= 5 and 1 <= f <= 3
    starters = {p["name"] for p in plan.starting}
    assert plan.captain in starters and plan.vice in starters and plan.captain != plan.vice
    assert all(p["position"] != "GKP" for p in plan.starting if p["name"] == plan.captain)
    assert {p["name"] for p in plan.starting + plan.bench} == {game.players[pid]["web_name"] for pid in final}


@pytest.mark.parametrize("fts,max_hits", [(0, 0), (1, 0), (1, 1), (2, 1), (3, 0)])
def test_plan_is_always_legal(game, client, fts, max_hits):
    plan = P.plan_gameweek(game, client.squad, 1.5, fts, game.upcoming_gws(5), max_hits=max_hits)
    _check_plan_is_legal(plan, game, client.squad, 1.5)
    assert len(plan.transfers) <= fts + max_hits
    assert plan.hits == max(0, len(plan.transfers) - fts)


def test_plan_never_hits_when_disallowed(game, client):
    plan = P.plan_gameweek(game, client.squad, 1.5, 0, game.upcoming_gws(5), max_hits=0)
    assert plan.transfers == [] and plan.hits == 0


def test_plan_rolls_transfer_when_nothing_is_better(client):
    b = client.bootstrap()
    squad = set(client.squad)
    for p in b["elements"]:
        if p["id"] not in squad:  # everyone outside the squad is useless
            p.update(form="0", points_per_game="0", starts=0, minutes=0, expected_goals_per_90=0,
                     expected_assists_per_90=0, expected_goals_conceded_per_90=3, bonus=0)
    game = A.Game(b, client.fixtures())
    plan = P.plan_gameweek(game, client.squad, 1.5, 1, game.upcoming_gws(5))
    assert plan.transfers == []
    assert any("save your free transfer" in r for r in plan.reasoning)


def test_plan_takes_worthwhile_hit_and_never_starts_injured(client):
    b = client.bootstrap()
    game = A.Game(b, client.fixtures())
    # Make the squad's best forward a long-term injury: replacing him should beat a -4.
    fwd = max((pid for pid in client.squad if game.players[pid]["element_type"] == 4),
              key=lambda pid: float(game.players[pid]["form"]))
    game.players[fwd].update(status="i", chance_of_playing_next_round=0, news="Knee injury - Unknown return date")
    hit = P.plan_gameweek(game, client.squad, 1.5, 0, game.upcoming_gws(5), max_hits=1)
    assert hit.hits == 1 and hit.horizon_gain > P.HIT_MARGIN  # the -4 is clearly worth it
    for plan in (hit, P.plan_gameweek(game, client.squad, 1.5, 3, game.upcoming_gws(5), max_hits=0)):
        assert game.players[fwd]["web_name"] not in {p["name"] for p in plan.starting}


def test_long_injuries_recover_slowly(game):
    p = dict(next(iter(game.players.values())), status="i", chance_of_playing_next_round=0)
    knock = A.project(dict(p, news="Hamstring injury - 25% chance of playing"), game, [11, 12, 13, 14])
    long = A.project(dict(p, news="Knee injury - Unknown return date"), game, [11, 12, 13, 14])
    gone = A.project(dict(p, status="u", news="Joined another club"), game, [11, 12, 13, 14])
    assert sum(gone) == 0 < sum(long) < sum(knock)


def test_report_has_plan_section(client, capsys):
    assert main(["analyze", "123", "--no-review"], client=client) == 0
    text = capsys.readouterr().out
    assert "Your plan for GW11" in text and "Start this XI" in text and "Captain" in text


# --- chip planner -------------------------------------------------------------
from fpl_coach import chips as C  # noqa: E402


@pytest.fixture
def chip_plan(game, client):
    return C.plan_chips(game, client.history(123), client.squad, 1.5)


def test_chip_plan_assigns_each_chip_to_a_distinct_week_before_expiry(chip_plan):
    weeks = [a.gw for a in chip_plan.advice if a.gw]
    assert len(weeks) == len(set(weeks))  # one chip per gameweek
    for a in chip_plan.advice:
        assert a.gw is None or a.gw <= a.window_end
    labels = {a.label for a in chip_plan.advice}
    assert labels == {"Wildcard", "Free Hit", "Bench Boost", "Triple Captain"}


def test_chip_values_follow_doubles_and_blanks(chip_plan):
    by_gw = {r["gw"]: r for r in chip_plan.weekly}
    # Fake squad has four players from teams with a double in DGW13: the bench and captain gain.
    assert by_gw[DOUBLE_GW]["3xc"] == max(r["3xc"] for r in chip_plan.weekly)
    assert by_gw[DOUBLE_GW]["bboost"] == max(r["bboost"] for r in chip_plan.weekly)
    # Blank GW14 hits several of the fake squad's teams: a Free Hit beats any normal week.
    normal = [r["freehit"] for r in chip_plan.weekly if r["gw"] not in (DOUBLE_GW, BLANK_GW)]
    assert by_gw[BLANK_GW]["freehit"] > max(normal)
    assert by_gw[BLANK_GW]["your_xi"] < min(r["your_xi"] for r in chip_plan.weekly if r["gw"] != BLANK_GW)
    # The Free Hit goes to one of the special weeks, and the double is used.
    fh = next(a for a in chip_plan.advice if a.chip == "freehit")
    assert fh.gw in (DOUBLE_GW, BLANK_GW)
    assert DOUBLE_GW in {a.gw for a in chip_plan.advice}
    assert DOUBLE_GW in chip_plan.doubles and BLANK_GW in chip_plan.blanks


def test_triple_captain_reason_uses_the_right_player_when_names_match():
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    before = C.plan_chips(game, client.history(123), client.squad, 1.5)
    tc = next(a for a in before.advice if a.chip == "3xc")
    row = next(r for r in before.weekly if r["gw"] == tc.gw)
    owned = game.players[row["3xc_id"]]
    # A namesake who comes first in FPL's list, at a club that isn't in the double gameweek.
    namesake = {**owned, "id": 9999, "team": BLANK_TEAMS[0], "removed": True}
    game.players = {9999: namesake, **game.players}
    after = C.plan_chips(game, client.history(123), client.squad, 1.5)
    assert next(a for a in after.advice if a.chip == "3xc").why == tc.why


def test_chip_plan_this_week_message(chip_plan):
    assert chip_plan.this_week.startswith(("Play your", "No chip this week"))


def test_free_hit_squad_is_legal(game, client):
    gws = game.upcoming_gws(1)
    budget = sum(game.players[p]["now_cost"] for p in client.squad) + 15
    pool = {}
    for p in game.players.values():
        if game.selectable(p):
            pool.setdefault(p["element_type"], []).append(p["id"])
    score = lambda s: P._best_xi([(game.players[p]["element_type"], A.project(game.players[p], game, gws)[0]) for p in s])[0]  # noqa: E731
    squad = C.build_squad(game, budget, score, pool, start=client.squad)
    assert len(squad) == 15 == len(set(squad))
    assert Counter(game.players[p]["element_type"] for p in squad) == {1: 2, 2: 5, 3: 5, 4: 3}
    assert max(Counter(game.players[p]["team"] for p in squad).values()) <= 3
    assert sum(game.players[p]["now_cost"] for p in squad) <= budget
    assert score(squad) >= score(client.squad)


def test_unscheduled_weeks_are_not_blanks(client):
    b, f = client.bootstrap(), [x for x in client.fixtures() if x["event"] != 18]
    game = A.Game(b, f)
    plan = C.plan_chips(game, client.history(123), client.squad, 1.5)
    assert 18 not in plan.blanks


def test_report_has_chip_plan(client, capsys):
    assert main(["analyze", "123", "--no-review"], client=client) == 0
    text = capsys.readouterr().out
    assert "Chip plan" in text and "Expected gain from each chip" in text


# --- consistency, explanations and colour -----------------------------------
from fpl_coach.report import render, table  # noqa: E402
from fpl_coach.style import Style, strip, visible_len  # noqa: E402


def test_confidence_prefers_proven_players(game):
    p = dict(next(x for x in game.players.values() if x["element_type"] == 3 and x["starts"] == 10))
    proven, _ = A.confidence(p, game)
    cameo, note = A.confidence(dict(p, minutes=120, starts=1), game)
    assert proven > cameo and "small sample" in note
    hot, note = A.confidence(dict(p, form="12.0", points_per_game="10.0"), game)
    assert hot < proven and "cool off" in note
    assert A.confidence_label(proven) in ("high", "medium")
    assert all(r <= x + 1e-9 for r, x in zip(A.risk_adjusted(p, game, [11, 12]), A.project(p, game, [11, 12])))


def test_plan_looks_far_enough_ahead_and_avoids_bad_weeks(game, client):
    plan = P.plan_gameweek(game, client.squad, 1.5, 2, game.upcoming_gws(3), max_hits=1)
    assert len(plan.impact) >= P.PLAN_MIN_HORIZON
    # after the first week (which carries any hit), no week should get clearly worse
    for week in plan.impact[1:]:
        assert week["after"] >= week["before"] - 1.0


def test_every_transfer_is_explained(game, client):
    plan = P.plan_gameweek(game, client.squad, 1.5, 2, game.upcoming_gws(5), max_hits=1)
    assert plan.transfers
    for t in plan.transfers:
        assert t.out_reasons and t.in_reasons and t.summary
        assert len(t.weekly) == len(plan.impact)
        assert t.confidence in ("high", "medium", "low")
        assert not any("cool off" in r for r in t.in_reasons)  # warnings live in cautions
    assert plan.captain_reason.startswith(plan.captain)


def test_downside_penalty_prefers_steady_over_boom_and_bust():
    class G:  # minimal stand-in for Game
        players = {i: {"element_type": et} for i, et in enumerate([1, 1] + [2] * 5 + [3] * 5 + [4] * 3)}
    squad = list(G.players)
    current = {i: [4.0, 4.0] for i in squad}   # what you have now
    steady = {i: [4.5, 4.5] for i in squad}    # a bit better every week
    spiky = {i: [5.5, 3.5] for i in squad}     # same total, but great next week and worse than now after
    base = P.weekly_xi(squad, G, current)
    # Without the penalty, the front-loaded plan looks better (later weeks are discounted)...
    assert P.squad_value(squad, G, spiky) > P.squad_value(squad, G, steady)
    # ...with it, the steady plan wins because the boom-and-bust one makes a week worse than now.
    assert P.squad_value(squad, G, spiky, base) < P.squad_value(squad, G, steady, base)


def test_colour_on_and_off(client):
    report = analyze_team(client, 123, review=False)
    coloured, plain = render(report, color=True), render(report, color=False)
    assert "\x1b[" in coloured and "\x1b[" not in plain
    assert strip(coloured) == plain  # colour never changes the text or the alignment


def test_table_aligns_coloured_cells():
    s = Style(True)
    out = table(["A", "B"], [[s("x", "bred"), "1"], ["yyy", s("22", "bgreen")]], "lr", s)
    widths = {visible_len(line) for line in out.split("\n")}
    assert len(widths) == 1


def test_cli_colour_flags(client, capsys, monkeypatch):
    assert main(["analyze", "123", "--no-review", "--color"], client=client) == 0
    assert "\x1b[" in capsys.readouterr().out
    assert main(["analyze", "123", "--no-review", "--no-color"], client=client) == 0
    assert "\x1b[" not in capsys.readouterr().out
    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["analyze", "123", "--no-review"], client=client) == 0
    assert "\x1b[" not in capsys.readouterr().out


# --- research layer -------------------------------------------------------------
from fpl_coach import research as R  # noqa: E402
from fpl_coach import target as T  # noqa: E402


def test_team_strength_rates_opponents_from_data(game):
    st = game.strength
    assert st.available
    leaky = max(st.defence, key=st.defence.get)   # concedes the most xG
    tight = min(st.defence, key=st.defence.get)
    assert st.attack_factor(leaky, True) > st.attack_factor(tight, True)
    assert st.attack_factor(leaky, True) > st.attack_factor(leaky, False)  # home advantage
    fx_easy = {"opp": leaky, "home": True, "fdr": 3}
    fx_hard = {"opp": tight, "home": False, "fdr": 3}
    fwd = next(p for p in game.players.values() if p["element_type"] == 4 and p["starts"] == 10)
    assert A.xg_points(fwd, game, fx_easy) > A.xg_points(fwd, game, fx_hard)


def test_recent_form_counts_only_data_that_exists():
    live = {1: {"elements": [{"id": 5, "stats": {"minutes": 90, "starts": 1, "expected_goals": 0.9}}]},
            2: {"elements": [{"id": 5, "stats": {"minutes": 90, "starts": 1, "expected_goals": 0.5}}]}}
    rec = R.recent_form(live)[5]
    assert R.recent_per90(rec, "expected_goals") == pytest.approx(0.7)
    assert R.recent_per90(rec, "expected_assists") is None  # missing, not zero


def test_recent_form_moves_projection(client):
    b, f = client.bootstrap(), client.fixtures()
    p = next(x for x in b["elements"] if x["element_type"] == 4 and x["starts"] == 10)
    hot = {p["id"]: {"gws": 4, "minutes": 360, "starts": 4, "expected_goals": 4.0, "has_expected_goals": 1,
                     "has_starts": 1, "has_minutes": 1}}
    benched = {p["id"]: {"gws": 4, "minutes": 30, "starts": 0, "has_starts": 1, "has_minutes": 1}}
    base = sum(A.project(p, A.Game(b, f), [11, 12]))
    assert sum(A.project(p, A.Game(b, f, recent=hot), [11, 12])) > base
    assert sum(A.project(p, A.Game(b, f, recent=benched), [11, 12])) < base  # lost his place


def test_yellow_card_ban_risk(game):
    p = dict(next(iter(game.players.values())), yellow_cards=4, starts=10)
    risk = R.ban_risk(p, team_played=12, weeks_ahead=4)
    assert risk[0] == 0 and all(r > 0 for r in risk[1:])
    assert R.ban_risk(p, team_played=19, weeks_ahead=4) == [0, 0, 0, 0]  # past the cut-off
    assert R.ban_risk(dict(p, yellow_cards=2), 12, 4) == [0, 0, 0, 0]
    safe = A.project(dict(p, yellow_cards=0), game, [11, 12, 13])
    risky = A.project(p, game, [11, 12, 13])
    assert risky[0] == safe[0] and sum(risky) < sum(safe)


def test_known_absence_removes_that_gameweek(game):
    p = dict(next(x for x in game.players.values() if x["element_type"] == 3 and x["starts"] == 10 and x["team"] == 5))
    p["scout_risks"] = [{"gameweek": 12, "property": "loan_ineligible", "notes": "Can't face parent club"}]
    proj = A.project(p, game, [11, 12])
    assert proj[1] == 0 and proj[0] > 0


def test_set_pieces_and_price_notes():
    p = {"penalties_order": 1, "corners_and_indirect_freekicks_order": 1,
         "price_change_projections": [{"offset": 0, "likelihood": 5}]}
    assert "first-choice penalty taker" in R.set_pieces(p) and "takes corners" in R.set_pieces(p)
    assert R.price_trend(p) == 5 and "rise tonight" in R.price_note(p)
    assert R.price_note({"price_change_projections": [{"offset": 0, "likelihood": -4}]}).endswith("fall tonight")
    assert R.price_note({"price_change_projections": [{"offset": 0, "likelihood": -3}]}) == "price may fall soon"
    assert R.price_note({"price_change_projections": [{"offset": 0, "likelihood": 2}]}) == ""  # noise
    assert R.fpl_expected({"ep_next": "4.5"}) == 4.5 and R.fpl_expected({}) is None


# --- target simulator -------------------------------------------------------------
def test_simulator_matches_projection_and_adds_spread(game, client):
    gw = game.upcoming_gws(1)[0]
    samples = T.simulate_players(game, client.squad, gw, n=2000)
    for pid in client.squad:
        mean = sum(samples[pid]) / len(samples[pid])
        assert mean == pytest.approx(A.project(game.players[pid], game, [gw])[0], abs=0.05)
    xi = client.lineup_order()[:11]
    totals = T.team_totals(samples, xi, xi[5])
    summ = T.summary(totals, 60)
    assert summ["p10"] < summ["median"] < summ["p90"]
    assert T.chance(totals, 40) >= T.chance(totals, 60) >= T.chance(totals, 90)


def test_clean_sheets_are_shared_by_teammates(game):
    gw = game.upcoming_gws(1)[0]
    defs = [p["id"] for p in game.players.values() if p["team"] == 1 and p["element_type"] == 2][:2]
    s = T.simulate_players(game, defs, gw, n=3000)
    a, b = s[defs[0]], s[defs[1]]
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / len(a)
    assert cov > 0  # they keep (or lose) clean sheets together


def test_plan_with_target(game, client):
    plan = P.plan_gameweek(game, client.squad, 1.5, 2, game.upcoming_gws(5), target=70)
    assert plan.target == 70 and 0 <= plan.target_outlook["chance"] <= 1
    assert all(0 <= r["chance_after"] <= 1 and 0 <= r["chance_before"] <= 1 for r in plan.impact)
    assert plan.captain in {p["name"] for p in plan.starting}
    _check_plan_is_legal(plan, game, client.squad, 1.5)


def test_cli_target(client, capsys):
    assert main(["analyze", "123", "--no-review", "--target", "70", "--no-color"], client=client) == 0
    out = capsys.readouterr().out
    assert "Target 70 pts:" in out and "70+ with plan" in out


def test_ceiling_is_at_least_the_current_team(game, client):
    ce = T.ceiling(game, client.squad, 1.5, game.upcoming_gws(6), 70)
    assert ce["best_avg"] >= ce["current_avg"]
    assert len(ce["best_squad"]) == 15 and 0 <= ce["best_chance_next"] <= 1


def test_report_shows_ceiling_with_target(client, capsys):
    assert main(["analyze", "123", "--no-review", "--target", "70", "--no-color"], client=client) == 0
    assert "best possible squad" in capsys.readouterr().out


# --- Team-of-the-Week patterns -------------------------------------------------------
import math  # noqa: E402
import random  # noqa: E402

from fpl_coach import patterns as PT  # noqa: E402


def _synthetic_season(client, gws=10, pattern=True, seed=1):
    """Per-GW live data with explain + TOTW flags. With pattern=True, attackers' hauls follow
    their xG and home advantage (a real, learnable pattern); otherwise TOTW is random."""
    rng = random.Random(seed)
    b = client.bootstrap()
    players = {p["id"]: p for p in b["elements"]}
    fixtures, fid = [], 1
    for f in client.fixtures():
        if f["event"] and f["event"] <= gws:
            fixtures.append(dict(f, id=fid))
            fid += 1
    live = {}
    for gw in range(1, gws + 1):
        elements = []
        for f in (x for x in fixtures if x["event"] == gw):
            for p in players.values():
                if p["team"] not in (f["team_h"], f["team_a"]):
                    continue
                starts = 1 if p["starts"] == 10 else 0
                home = p["team"] == f["team_h"]
                xg = p["expected_goals_per_90"] * (1.3 if home else 0.8) if starts else 0.0
                goals = sum(1 for _ in range(4) if rng.random() < xg / 4)
                pts = (2 + goals * {1: 10, 2: 6, 3: 5, 4: 4}[p["element_type"]] + (3 if goals else 0)) if starts else 0
                if not pattern:
                    pts = rng.randint(0, 12) if starts else 0
                elements.append({"id": p["id"], "stats": {
                    "minutes": 90 if starts else 0, "starts": starts, "total_points": pts, "expected_goals": round(xg, 2),
                    "expected_assists": 0.05, "expected_goals_conceded": 1.2, "defensive_contribution": 5,
                    "in_dreamteam": False},
                    "explain": [{"fixture": f["id"], "stats": [
                        {"identifier": "minutes", "points": 2 if starts else 0, "value": 90},
                        {"identifier": "goals_scored", "points": max(0, pts - 2 - (3 if goals else 0)), "value": goals},
                        {"identifier": "bonus", "points": 3 if goals else 0, "value": 3 if goals else 0}]}]})
        for e in sorted(elements, key=lambda e: -e["stats"]["total_points"])[:11]:
            e["stats"]["in_dreamteam"] = True
        live[gw] = {"elements": elements}
    return players, fixtures, live


def test_patterns_learn_a_real_pattern_and_validate_it(client):
    players, fixtures, live = _synthetic_season(client, pattern=True)
    pats = PT.Patterns(players, fixtures, live)
    att = pats.groups["ATT"]
    assert att.used and att.auc_test >= PT.MIN_AUC
    drivers = dict(att.importance)
    assert drivers["home"] > 0  # home advantage was built into the synthetic hauls
    summ = pats.summary()
    assert summ["appearances"] == 11 * 10 and 0 <= summ["got_bonus"] <= 100


def test_patterns_reject_pure_luck(client):
    players, fixtures, live = _synthetic_season(client, pattern=False, seed=3)
    pats = PT.Patterns(players, fixtures, live)
    assert not any(g.used and (g.auc_test or 0) < PT.MIN_AUC for g in pats.groups.values())
    # whatever happens, an unvalidated group never changes projections
    for g, gp in pats.groups.items():
        if not gp.used:
            p = next(x for x in players.values() if PT.GROUP[x["element_type"]] == g)
            assert pats.multiplier(p, {"opp": 2, "home": True, "fdr": 3}) == 1.0


def test_pattern_tilt_is_capped(client):
    players, fixtures, live = _synthetic_season(client, pattern=True)
    pats = PT.Patterns(players, fixtures, live)
    lo, hi = PT.PATTERN_CAP
    for p in players.values():
        for opp in (1, 5):
            m = pats.multiplier(p, {"opp": opp, "home": True, "fdr": 3})
            assert lo <= m <= hi


def test_logistic_fit_recovers_signal():
    rng = random.Random(0)
    rows = []
    for _ in range(600):
        x = rng.gauss(0, 1)
        rows.append({"a": x, "b": rng.gauss(0, 1), "totw": 1 if rng.random() < 1 / (1 + math.exp(-(-2 + 1.5 * x))) else 0})
    m = PT.fit(rows, ["a", "b"])
    w = dict(m.importance())
    assert w["a"] > 0.8 and abs(w["b"]) < 0.4
    assert PT.auc(rows, m.predict) > 0.75


def test_roles_and_styles(game):
    mid = dict(next(p for p in game.players.values() if p["element_type"] == 3),
               expected_goals_per_90=1.0, expected_assists_per_90=0.6)
    assert "attacking" in PT.player_role(mid, game)
    holder = dict(mid, expected_goals_per_90=0.01, expected_assists_per_90=0.01, defensive_contribution_per_90=20)
    assert PT.player_role(holder, game) == "holding midfielder"
    styles = PT.team_styles(game, None)
    labels = {"dominant", "open, high-scoring", "attack-minded", "defensive, low-scoring", "solid", "struggling", "balanced"}
    assert len(styles) == len(game.teams) and {r["style"] for r in styles} <= labels


def test_report_shows_patterns_and_teams(client, capsys, monkeypatch):
    players, fixtures, live = _synthetic_season(client, pattern=True)
    monkeypatch.setattr(client, "fixtures", lambda: fixtures + [f for f in client.f if (f["event"] or 99) > 10])
    monkeypatch.setattr(client, "live", lambda gw, finished=False: live.get(gw, {"elements": []}))
    assert main(["analyze", "123", "--no-review", "--teams", "--no-color"], client=client) == 0
    out = capsys.readouterr().out
    assert "What wins Team of the Week" in out and "How teams play" in out


def test_pattern_tilt_does_not_inflate_on_average(client):
    players, fixtures, live = _synthetic_season(client, pattern=True)
    pats = PT.Patterns(players, fixtures, live)
    gp = pats.groups["ATT"]
    tilts = [min(PT.PATTERN_CAP[1], max(PT.PATTERN_CAP[0],
                 PT._raw_tilt(gp.model.predict(r), gp.baseline.predict(r)) / gp.model.norm))
             for r in pats.rows if PT.GROUP[r["pos"]] == "ATT"]
    assert abs(sum(tilts) / len(tilts) - 1.0) < 0.03


def test_tilt_rewards_what_stats_miss(client):
    """Same player, same stats: the pattern prefers home games (built into the synthetic hauls)."""
    players, fixtures, live = _synthetic_season(client, pattern=True)
    pats = PT.Patterns(players, fixtures, live)
    p = next(x for x in players.values() if x["element_type"] == 4 and x["starts"] == 10)
    home = pats.multiplier(p, {"opp": 3 if p["team"] != 3 else 4, "home": True, "fdr": 3})
    away = pats.multiplier(p, {"opp": 3 if p["team"] != 3 else 4, "home": False, "fdr": 3})
    assert home > away


def test_an_empty_bank_before_a_free_hit_is_not_replaced_by_the_free_hit_bank(client):
    normal_picks = client.picks

    def picks(team_id, gw, finished=False):
        data = normal_picks(team_id, gw, finished)
        if gw == CURRENT_GW:
            data["active_chip"] = "freehit"
        else:
            data["entry_history"]["bank"] = 0
        return data

    client.picks = picks
    assert client.entry(123)["last_deadline_bank"] == 15  # left over from the Free Hit squad
    assert analyze_team(client, 123, review=False)["team"]["bank"] == 0

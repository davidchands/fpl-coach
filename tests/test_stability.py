"""Tests for v0.8: plan stability (memory), --doubt/--out, and the captain side-by-side view."""

import pytest

from fpl_coach import analysis as A
from fpl_coach import chips as C
from fpl_coach import planner as PL
from fpl_coach.api import FPLError
from fpl_coach.coach import analyze_team, resolve_players

from .fake_data import FakeClient


def _setup(client):
    game = A.Game(client.bootstrap(), client.fixtures())
    gw = game.current_gw
    picks = client.picks(123, gw)
    squad = [p["element"] for p in picks["picks"]]
    gws = game.upcoming_gws(5)
    return game, squad, gws


# --------------------------------------------------------------------------- plan stability
def test_no_prior_plan_means_no_stability_notes():
    game, squad, gws = _setup(FakeClient())
    plan = PL.plan_gameweek(game, squad, 1.0, 1, gws)
    assert plan.stability == []


def test_prior_plan_is_kept_when_new_plan_is_not_clearly_better(monkeypatch):
    game, squad, gws = _setup(FakeClient())
    best = PL.plan_gameweek(game, squad, 1.0, 1, gws)
    assert best.transfers, "fake data should suggest a transfer"
    monkeypatch.setattr(PL, "STICK_MARGIN", 1000.0)  # nothing can beat the prior plan
    kept = PL.plan_gameweek(game, squad, 1.0, 1, gws, prior_moves=[])
    assert kept.transfers == []
    assert kept.stability and kept.stability[0].startswith("Kept the plan from your last run")


def test_prior_plan_is_replaced_when_new_plan_is_clearly_better(monkeypatch):
    game, squad, gws = _setup(FakeClient())
    monkeypatch.setattr(PL, "STICK_MARGIN", 0.0)
    plan = PL.plan_gameweek(game, squad, 1.0, 1, gws, prior_moves=[])
    assert plan.transfers
    assert plan.stability[0].startswith("Plan changed since your last run")


def test_same_plan_as_last_run_is_reported():
    game, squad, gws = _setup(FakeClient())
    first = PL.plan_gameweek(game, squad, 1.0, 1, gws)
    moves = [(t.out_id, t.in_id) for t in first.transfers]
    again = PL.plan_gameweek(game, squad, 1.0, 1, gws, prior_moves=moves)
    assert [(t.out_id, t.in_id) for t in again.transfers] == moves
    assert again.stability == ["Same plan as your last run."]


def test_impossible_prior_plan_is_explained_and_ignored():
    game, squad, gws = _setup(FakeClient())
    best = PL.plan_gameweek(game, squad, 1.0, 1, gws)
    not_mine = next(pid for pid in game.players if pid not in squad and game.players[pid]["element_type"] == 3)
    other = next(pid for pid in game.players if pid not in squad and pid != not_mine
                 and game.players[pid]["element_type"] == 3)
    plan = PL.plan_gameweek(game, squad, 1.0, 1, gws, prior_moves=[(not_mine, other)])
    assert "isn't possible any more" in plan.stability[0]
    assert [(t.out_id, t.in_id) for t in plan.transfers] == [(t.out_id, t.in_id) for t in best.transfers]


def test_transfers_already_made_are_recognised():
    game, squad, gws = _setup(FakeClient())
    first = PL.plan_gameweek(game, squad, 1.0, 1, gws)
    o, i = first.transfers[0].out_id, first.transfers[0].in_id
    after = [i if pid == o else pid for pid in squad]  # the user made the transfer
    plan = PL.plan_gameweek(game, after, 1.0, 0, gws, prior_moves=[(o, i)])
    assert plan.stability[0].startswith("Already done from your last plan")


def test_chip_timing_sticks_unless_clearly_better(monkeypatch):
    client = FakeClient()
    game, squad, _ = _setup(client)
    history = client.history(123)
    best = C.plan_chips(game, history, squad, 1.0)
    timed = [a for a in best.advice if a.gw]
    assert timed
    chip = timed[0]
    other = next(r["gw"] for r in best.weekly if r["gw"] != chip.gw and r["gw"] <= chip.window_end
                 and all(a.gw != r["gw"] for a in best.advice))
    monkeypatch.setattr(C, "CHIP_STICK", 1000.0)
    kept = C.plan_chips(game, history, squad, 1.0, prior={chip.chip: other})
    assert next(a for a in kept.advice if a.chip == chip.chip).gw == other
    assert any(n.startswith("Kept your chip timing") for n in kept.notes)
    monkeypatch.setattr(C, "CHIP_STICK", 0.0)
    moved = C.plan_chips(game, history, squad, 1.0, prior={chip.chip: other})
    assert next(a for a in moved.advice if a.chip == chip.chip).gw == chip.gw
    assert any(n.startswith("Chip timing changed") for n in moved.notes)


def test_plan_is_saved_and_reused_between_runs(tmp_path):
    client = FakeClient()
    client.cache_dir = tmp_path
    first = analyze_team(client, 123, review=False)
    assert (tmp_path / "plans" / "123.json").exists()
    assert first["plan"]["stability"] == []
    second = analyze_team(client, 123, review=False)
    assert second["plan"]["stability"] == ["Same plan as your last run."]
    assert second["plan"]["transfers"] == first["plan"]["transfers"]
    fresh = analyze_team(client, 123, review=False, fresh=True)
    assert fresh["plan"]["stability"] == []


def test_without_a_cache_folder_nothing_is_saved(tmp_path):
    client = FakeClient()  # FakeClient has no cache_dir: tests never touch your real plan
    report = analyze_team(client, 123, review=False)
    assert report["plan"]["stability"] == []


# --------------------------------------------------------------------------- --doubt / --out
def test_names_resolve_ignoring_case_accents_and_clubs():
    game, squad, _ = _setup(FakeClient())
    p = game.players[squad[5]]
    assert resolve_players(game, [p["web_name"].upper()], squad) == [p["id"]]
    assert resolve_players(game, [f"{p['web_name']}:{game.team_short(p['team'])}"], squad) == [p["id"]]
    with pytest.raises(FPLError, match="No player called"):
        resolve_players(game, ["Nobody-At-All"], squad)


def test_ambiguous_name_asks_for_the_club():
    game, squad, _ = _setup(FakeClient())
    a, b = [pid for pid in game.players if pid not in squad][:2]
    game.players[a]["web_name"] = game.players[b]["web_name"] = "Twin"
    with pytest.raises(FPLError, match="Add the club"):
        resolve_players(game, ["Twin"], squad)
    game.players[squad[0]]["web_name"] = "Twin"  # one of them is yours: yours wins
    assert resolve_players(game, ["Twin"], squad) == [squad[0]]


@pytest.mark.parametrize("shown, typed", [
    ("Ødegaard", "odegaard"), ("Ødegaard", "ødegaard"), ("Šeško", "sesko"), ("Fabiański", "fabianski"),
    ("Łukasz", "lukasz"), ("Groß", "gross"),
])
def test_player_names_match_without_special_letters(shown, typed):
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    p = game.players[client.squad[2]]
    p["web_name"] = shown
    assert resolve_players(game, [typed], client.squad) == [p["id"]]


def test_doubt_halves_and_out_zeroes_next_gameweek_only():
    game, squad, gws = _setup(FakeClient())
    p = game.players[squad[6]]
    before = A.project(p, game, gws)
    game.overrides[p["id"]] = 0.5
    doubtful = A.project(p, game, gws)
    game.overrides[p["id"]] = 0.0
    out = A.project(p, game, gws)
    assert doubtful[0] == pytest.approx(before[0] * 0.5, abs=0.02)
    assert out[0] == 0
    assert doubtful[1:] == before[1:] and out[1:] == before[1:]


def test_marking_your_captain_out_changes_the_captain():
    client = FakeClient()
    base = analyze_team(client, 123, review=False)
    cap = base["plan"]["captain"]
    report = analyze_team(FakeClient(), 123, review=False, out=[cap])
    assert report["plan"]["captain"] != cap
    flagged = next(r for r in report["squad"] if r["name"] == cap)
    assert "you marked out" in flagged["flags"]
    assert any("Your team news" in n for n in report["notes"])


# --------------------------------------------------------------------------- captain views
def test_captain_views_only_when_stats_and_form_disagree():
    game, squad, gws = _setup(FakeClient())
    outfield = [pid for pid in squad if game.players[pid]["element_type"] != 1]
    views = PL._captain_views(game, outfield, gws[0])
    if views:
        assert views["stats"]["id"] != views["form"]["id"]
    a, b = outfield[0], outfield[1]
    pa, pb = game.players[a], game.players[b]
    pa.update(form="20.0", points_per_game="15.0", expected_goals_per_90=0.0, expected_assists_per_90=0.0)
    pb.update(form="0.0", points_per_game="1.0", expected_goals_per_90=2.0, expected_assists_per_90=1.0)
    views = PL._captain_views(game, [a, b], gws[0])
    assert views["form"]["id"] == a and views["stats"]["id"] == b
    assert game.model == "blend"  # the view check never leaves the model switched

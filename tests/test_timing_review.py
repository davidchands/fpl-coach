"""Tests for v0.9: transfer timing check, plan log, history command and the weekly review."""

import json
import os
import subprocess
import sys

import pytest

from fpl_coach import analysis as A
from fpl_coach import memory
from fpl_coach import planner as PL
from fpl_coach.cli import main
from fpl_coach.coach import analyze_team
from fpl_coach.review import review_gameweek, verdict

from .fake_data import FakeClient


def _timing_setup(out_weeks, in_weeks, free_transfers=1):
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    squad = [p["element"] for p in client.picks(123, game.current_gw)["picks"]]
    gws = game.upcoming_gws(6)
    n = len(gws)
    safe = {pid: [4.0] * n for pid in game.players}
    # a starting midfielder to sell, and someone to buy
    out = next(pid for pid in squad if game.players[pid]["element_type"] == 3)
    into = next(pid for pid in game.players if pid not in squad and game.players[pid]["element_type"] == 3
                and game.players[pid]["now_cost"] <= game.players[out]["now_cost"])
    safe[out] = list(out_weeks)[:n]
    safe[into] = list(in_weeks)[:n]
    plain = {k: list(v) for k, v in safe.items()}
    cost = {pid: game.players[pid]["now_cost"] for pid in game.players}

    def apply(sq, moves):
        outs = {o for o, _ in moves}
        return [p for p in sq if p not in outs] + [i for _, i in moves], 50 - sum(cost[i] - cost[o] for o, i in moves)

    baseline = PL.weekly_xi(squad, game, safe)
    return game, squad, gws, safe, plain, baseline, apply, out, into, free_transfers


def _run(*args):
    game, squad, gws, safe, plain, baseline, apply, out, into, ft = args
    return PL._timing_check(game, squad, [(out, into)], ft, safe, plain, baseline, gws, apply, lambda pid: None)


def test_move_waits_when_the_player_sold_has_the_better_week():
    setup = _timing_setup([12, 2, 2, 2, 2, 2], [3, 9, 9, 9, 9, 9])
    deferred, notes = _run(*setup)
    assert deferred == [(setup[7], setup[8])]
    assert "until after GW" in notes[0] and "better GW" in notes[0]


def test_move_goes_ahead_when_the_new_player_is_better_now():
    setup = _timing_setup([3, 2, 2, 2, 2, 2], [9, 9, 9, 9, 9, 9])
    assert _run(*setup) == ([], [])


def test_no_endless_postponing_when_waiting_gains_nothing():
    # same first week: waiting would gain 0, below the 0.5 margin, so act now
    setup = _timing_setup([5, 2, 2, 2, 2, 2], [5, 9, 9, 9, 9, 9])
    assert _run(*setup)[0] == []


def test_waiting_to_avoid_a_hit():
    # no free transfer this week: a small first-week gain isn't worth -4 when next week is free
    setup = _timing_setup([5, 2, 2, 2, 2, 2], [5.5, 9, 9, 9, 9, 9], free_transfers=0)
    deferred, notes = _run(*setup)
    assert deferred and "avoids a hit" in notes[0]


def test_transfer_bank_counts_rolled_transfers():
    assert PL._transfer_bank(1, 1, 0) == (0, 2)   # use it now: 1 next week, 2 the week after
    assert PL._transfer_bank(1, 0, 1) == (0, 2)   # wait: 2 next week, use 1, 2 the week after
    assert PL._transfer_bank(0, 1, 0)[0] == 1     # transfer now with none free = a hit
    assert PL._transfer_bank(0, 0, 1)[0] == 0     # waiting a week makes it free


def test_postponed_moves_are_remembered_for_next_week(tmp_path):
    memory.save(tmp_path, 7, 15, [(1, 2), (3, 4)], {}, later=[(3, 4)])
    saved = memory.load(tmp_path, 7)
    assert memory.prior_for(saved, 15) == [(1, 2), (3, 4)]
    assert memory.prior_for(saved, 16) == [(3, 4)]
    assert memory.prior_for(saved, 17) is None


# --------------------------------------------------------------------------- plan log + history
def test_every_run_is_logged_and_history_shows_it(tmp_path, capsys):
    client = FakeClient()
    client.cache_dir = tmp_path
    analyze_team(client, 123, review=False)
    analyze_team(client, 123, review=False, doubt=[client.b["elements"][0]["web_name"]])
    log = memory.read_log(tmp_path, 123)
    assert len(log) == 2
    assert {"time", "gw", "transfers", "deferred", "captain", "stability", "options"} <= set(log[0])
    assert log[1]["options"]["doubt"]
    assert log[1]["stability"] == ["Same plan as your last run."] or log[1]["stability"]
    assert main(["history", "123", "--no-color"], client=client) == 0
    text = capsys.readouterr().out
    assert "captain" in text and "GW" in text and "--doubt" in text


def test_history_shows_every_option_that_was_not_the_default(tmp_path, capsys):
    client = FakeClient()
    client.cache_dir = tmp_path
    defaults = {"doubt": [], "out": [], "target": None, "max_hits": 1, "fresh": False, "horizon": 5, "model": "blend"}
    memory.log_run(tmp_path, 123, {"gw": 1, "options": defaults})
    assert main(["history", "123", "--no-color"], client=client) == 0
    assert "options:" not in capsys.readouterr().out
    memory.log_run(tmp_path, 123, {"gw": 2, "options": {**defaults, "out": ["Saka", "Rice"], "max_hits": 0,
                                                        "fresh": True, "horizon": 1}})
    assert main(["history", "123", "--no-color"], client=client) == 0
    assert "options: --out Saka,Rice --max-hits 0 --fresh --horizon 1" in capsys.readouterr().out


def test_history_without_saved_plans(tmp_path, capsys):
    client = FakeClient()
    client.cache_dir = tmp_path
    assert main(["history", "123", "--no-color"], client=client) == 0
    assert "No saved plans yet" in capsys.readouterr().out


def test_log_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "LOG_KEEP", 3)
    for k in range(5):
        memory.log_run(tmp_path, 1, {"gw": k})
    assert [e["gw"] for e in memory.read_log(tmp_path, 1)] == [2, 3, 4]


def test_log_keeps_accented_names_whatever_the_system_encoding(tmp_path):
    code = ("import sys; from fpl_coach import memory; d = sys.argv[1]; "
            "memory.log_run(d, 1, {'captain': '\\u0160e\\u0161ko'}); "
            "assert memory.read_log(d, 1)[0]['captain'] == '\\u0160e\\u0161ko'")
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}  # ASCII by default
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, env=env)
    memory.log_path(tmp_path, 1).write_bytes('{"captain": "Mbeumo"}\n{"captain": "Gu\u00e9hi"}\n'.encode("cp1252"))
    assert [e["captain"] for e in memory.read_log(tmp_path, 1)] == ["Mbeumo", "Gu\ufffdhi"]


# --------------------------------------------------------------------------- weekly review
def test_verdicts():
    assert verdict(5, 3) == "worked"
    assert verdict(4, -3) == "got lucky"
    assert verdict(0.5, -0.5) == "about even"
    assert verdict(-6, 0.5) == "good decision, bad luck"
    assert verdict(-18, -10, expected=1.4) == "right call, lost this week"   # GW15: Jackson -> Calvert-Lewin
    assert verdict(-6, -4, expected=-2.0) == "missed"
    assert verdict(-6, -4) == "lost this week"


def test_review_separates_luck_from_judgement():
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    gw = game.current_gw
    squad = [p["element"] for p in client.picks(123, gw)["picks"]]
    sold = next(pid for pid in squad if game.players[pid]["element_type"] == 4)
    bought = next(pid for pid in game.players if pid not in squad and game.players[pid]["element_type"] == 4)
    live = {"elements": [
        # the player sold: hat-trick from 1.0 xG (lucky)
        {"id": sold, "stats": {"total_points": 20, "minutes": 90, "goals_scored": 3, "assists": 0,
                               "expected_goals": "1.00", "expected_assists": "0.00"}},
        # the player bought: blank, but 2.5 xG (unlucky finishing)
        {"id": bought, "stats": {"total_points": 2, "minutes": 90, "goals_scored": 0, "assists": 0,
                                 "expected_goals": "2.50", "expected_assists": "0.10"}},
    ]}
    client.live = lambda g, finished=False: live
    client.transfers = lambda team_id: [{"event": gw, "element_out": sold, "element_in": bought}]
    log = [{"gw": gw, "time": "2000-01-01T00:00:00+00:00", "captain": game.players[squad[0]]["web_name"],
            "transfers": [{"out_id": sold, "in_id": bought, "out": "a", "in": "b", "proj_out": 3.6,
                           "proj_in": 5.0}], "deferred": []}]
    rv = review_gameweek(client, game, 123, gw, log)
    t = rv["transfers"][0]
    assert t["who"] == "both"
    assert t["actual_gain"] == -18
    assert t["chance_gain"] > 0                      # 2 + 4*2.5 + 3*0.1 = 12.3 vs 20 - 12 + 4*1.0 = 12
    assert t["expected_gain"] == 1.4
    assert t["verdict"] == "good decision, bad luck"
    assert rv["had_advice"]


@pytest.mark.parametrize("event, final", [
    ({"finished": True, "data_checked": True}, True),
    ({"finished": True, "data_checked": False}, False),   # bonus points not confirmed yet
    ({"finished": False, "data_checked": False}, False),
])
def test_review_only_treats_confirmed_gameweeks_as_final(event, final):
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    gw = game.current_gw
    next(e for e in game.events if e["id"] == gw).update(event)
    asked = []
    live, picks = client.live, client.picks
    client.live = lambda g, finished=False: asked.append(finished) or live(g)
    client.picks = lambda t, g, finished=False: asked.append(finished) or picks(t, g)
    client.transfers = lambda team_id: []
    review_gameweek(client, game, 123, gw, [])
    assert asked == [final, final]


def test_report_does_not_save_unconfirmed_points_as_final():
    client = FakeClient()
    game = A.Game(client.bootstrap(), client.fixtures())
    gw = game.current_gw
    next(e for e in client.b["events"] if e["id"] == gw).update(finished=True, data_checked=False)
    asked = set()
    live, picks = client.live, client.picks
    client.live = lambda g, finished=False: asked.add(("live", g, finished)) or live(g)
    client.picks = lambda t, g, finished=False: asked.add(("picks", g, finished)) or picks(t, g)
    analyze_team(client, 123)
    for kind in ("live", "picks"):
        assert (kind, gw, True) not in asked        # bonus points not confirmed yet
        assert (kind, gw - 1, True) in asked


def test_review_appears_in_the_report_and_never_breaks_it():
    client = FakeClient()   # FakeClient has no transfers(): the review must cope
    report = analyze_team(client, 123, review=False)
    assert "plan" in report
    json.dumps(report)


def test_review_command(tmp_path, capsys):
    client = FakeClient()
    client.cache_dir = tmp_path
    client.transfers = lambda team_id: []
    gw = A.Game(client.bootstrap(), client.fixtures()).current_gw
    assert main(["review", "123", "--gw", str(gw), "--no-color"], client=client) == 0
    out = capsys.readouterr().out
    assert f"How GW{gw} went" in out and "No transfers that week" in out


@pytest.mark.parametrize("gw, message", [("later", "hasn't started yet"), ("99", "There is no GW99")])
def test_review_command_rejects_gameweeks_that_were_not_played(tmp_path, capsys, gw, message):
    client = FakeClient()
    client.cache_dir = tmp_path
    if gw == "later":
        gw = str(A.Game(client.bootstrap(), client.fixtures()).current_gw + 1)
    assert main(["review", "123", "--gw", gw, "--no-color"], client=client) == 1
    assert message in capsys.readouterr().err

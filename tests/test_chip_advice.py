"""Tests for `fpl-coach chips` (v0.10)."""

from collections import Counter

import pytest

from fpl_coach.api import FPLError
from fpl_coach.chip_advice import chip_advice
from fpl_coach.cli import main

from .fake_data import FakeClient


def _all_players(lineup):
    return lineup["starting"] + lineup["bench"]


def test_overview_lists_every_available_chip(capsys):
    r = chip_advice(FakeClient(), 123)
    assert {a["label"] for a in r["overview"]["advice"]} >= {"Bench Boost", "Triple Captain", "Free Hit"}
    assert main(["chips", "123", "--no-color"], client=FakeClient()) == 0
    assert "Chip plan for" in capsys.readouterr().out


def test_free_hit_team_is_legal_affordable_and_never_worse():
    r = chip_advice(FakeClient(), 123, chip="free-hit")
    squad = _all_players(r["squad"])
    assert len(squad) == 15
    assert Counter(p["pos"] for p in squad) == {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
    assert max(Counter(p["team"] for p in squad).values()) <= 3
    assert r["cost"] <= r["budget"] + 1e-9
    assert r["gain"] >= 0
    assert r["squad"]["captain"] in {p["name"] for p in r["squad"]["starting"]}
    assert r["changes"]["kept"] + len(r["changes"]["in"]) == 15


def test_budget_option_is_respected():
    tight = chip_advice(FakeClient(), 123, chip="free-hit", budget=96.0)
    assert tight["budget"] == 96.0 and tight["cost"] <= 96.0
    with pytest.raises(FPLError, match="No legal 15-player squad fits"):
        chip_advice(FakeClient(), 123, chip="free-hit", budget=90.0)   # cheapest possible squad is £93.7m


def test_wildcard_plans_six_weeks():
    r = chip_advice(FakeClient(), 123, chip="wildcard")
    assert len(r["per_week"]) == 6
    assert r["gain"] == pytest.approx(sum(w["wildcard"] - w["current"] for w in r["per_week"]), abs=0.2)
    assert r["cost"] <= r["budget"] + 1e-9


def test_bench_boost_shows_bench_risks_and_sensible_transfers():
    client = FakeClient()
    r = chip_advice(client, 123, chip="bench-boost")
    assert len(r["current"]["bench"]) == 4
    assert r["by_week"] and all("bench_points" in w for w in r["by_week"])
    assert r["risks"]  # the fake bench rarely starts
    bank = client.picks(123, 10)["entry_history"]["bank"] / 10
    by_name = {p["web_name"]: p for p in client.b["elements"]}
    for t in r["transfers"]:
        out_p = by_name[t["out"].split(" (")[0]]
        in_p = by_name[t["in"].split(" (")[0]]
        assert in_p["element_type"] == out_p["element_type"]
        assert in_p["now_cost"] <= out_p["now_cost"] + round(bank * 10)
        assert t["bench_boost_gain"] > 0.5 and t["next_weeks"] > -1.0
    assert len({t["out"] for t in r["transfers"]}) == len(r["transfers"])


def test_triple_captain_ranks_outfield_players_week_by_week():
    r = chip_advice(FakeClient(), 123, chip="triple-captain")
    assert r["best"]["options"][0]["points"] == max(w["options"][0]["points"] for w in r["by_week"])
    assert all(o["pos"] != "GKP" for w in r["by_week"] for o in w["options"])
    assert all(o["name"] not in {p["name"] for p in _all_players(r["current"])} for o in r["not_owned"])


def test_used_chip_is_reported():
    client = FakeClient()
    history = client.history(123)
    history["chips"] = history.get("chips", []) + [{"name": "freehit", "event": 12}]   # second-half Free Hit
    client.history = lambda team_id: history
    r = chip_advice(client, 123, chip="free-hit")
    assert "already used" in r["unavailable"]


def test_first_half_chip_does_not_use_up_the_second_half_one():
    client = FakeClient()
    history = client.history(123)
    history["chips"] = history.get("chips", []) + [{"name": "freehit", "event": 5}]   # first-half Free Hit
    client.history = lambda team_id: history
    assert "unavailable" not in chip_advice(client, 123, chip="free-hit")


def test_gameweek_outside_the_chip_window_is_refused():
    with pytest.raises(FPLError, match="can be played from"):
        chip_advice(FakeClient(), 123, chip="free-hit", gw=99)
    with pytest.raises(FPLError, match="Unknown chip"):
        chip_advice(FakeClient(), 123, chip="super-sub")


@pytest.mark.parametrize("chip", ["free-hit", "wildcard", "bench-boost", "triple-captain"])
def test_every_chip_renders(chip, capsys):
    assert main(["chips", "123", "--chip", chip, "--no-color"], client=FakeClient()) == 0
    out = capsys.readouterr().out
    assert "for GW" in out and "Traceback" not in out


def test_json_output(capsys):
    import json
    assert main(["chips", "123", "--chip", "free-hit", "--json"], client=FakeClient()) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["chip"] == "Free Hit" and "squad" in data

import http.client
import io
import json
import urllib.request

import pytest

from fpl_coach.api import FPLClient, FPLError


def _answer(monkeypatch, body):
    """Make every request return `body` (bytes), or raise it if it's an exception."""
    def urlopen(req, timeout=None):
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("body, message", [
    (b"<html>The game is being updated.</html>", "isn't valid data"),
    (b"\xff\xfe\xfa", "isn't valid data"),
    (http.client.IncompleteRead(b"{"), "Could not reach"),
    (ConnectionResetError("reset by peer"), "Could not reach"),
])
def test_bad_answers_become_fpl_errors(monkeypatch, tmp_path, body, message):
    _answer(monkeypatch, body)
    with pytest.raises(FPLError, match=message):
        FPLClient(cache_dir=tmp_path).bootstrap()
    assert not list(tmp_path.iterdir())  # nothing bad is cached


def test_points_saved_during_a_gameweek_are_not_reused_as_final(monkeypatch, tmp_path):
    client = FPLClient(cache_dir=tmp_path)
    for call in (client.live, lambda gw, finished=False: client.picks(123, gw, finished=finished)):
        _answer(monkeypatch, json.dumps({"points": 20}).encode())
        assert call(5)["points"] == 20                     # half-way through the gameweek
        _answer(monkeypatch, json.dumps({"points": 64}).encode())
        assert call(5, finished=True)["points"] == 64      # over: fetched again
        _answer(monkeypatch, AssertionError("should have come from the cache"))
        assert call(5, finished=True)["points"] == 64

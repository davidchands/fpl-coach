"""Remembers the plan from your last run, so advice doesn't flip-flop between runs.

The plan is saved on your own computer only, next to the download cache
(~/.cache/fpl-coach/plans/<team id>.json). Next run, the planner keeps that plan
unless a new one is clearly better (see planner.STICK_MARGIN and chips.CHIP_STICK).
Use --fresh to ignore it.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1


def plan_path(cache_dir: Path | str, team_id: int) -> Path:
    return Path(cache_dir) / "plans" / f"{int(team_id)}.json"


def load(cache_dir: Path | str | None, team_id: int) -> dict | None:
    if not cache_dir:
        return None
    path = plan_path(cache_dir, team_id)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    return data


def save(cache_dir: Path | str | None, team_id: int, gw: int, moves: list[tuple[int, int]],
         chips: dict[str, int]) -> None:
    if not cache_dir:
        return
    path = plan_path(cache_dir, team_id)
    data = {
        "version": VERSION,
        "gw": gw,
        "transfers": [[int(o), int(i)] for o, i in moves],
        "chips": {c: int(g) for c, g in chips.items() if g},
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, path)
    except OSError:
        pass  # memory is a convenience: never fail a run because it can't be written

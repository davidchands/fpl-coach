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


def prior_for(saved: dict | None, gw: int) -> list[tuple[int, int]] | None:
    """The transfers your last run planned for gameweek `gw` (None if it planned nothing for it)."""
    if not saved:
        return None
    if saved.get("gw") == gw:
        return [tuple(m) for m in saved.get("transfers", [])]
    later = saved.get("next") or {}
    if later.get("gw") == gw:
        return [tuple(m) for m in later.get("transfers", [])]
    return None


def save(cache_dir: Path | str | None, team_id: int, gw: int, moves: list[tuple[int, int]],
         chips: dict[str, int], later: list[tuple[int, int]] | None = None) -> None:
    """moves: the full plan for `gw` (including moves postponed by the timing check);
    later: the postponed moves, remembered as the plan for gw + 1."""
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
    if later:
        data["next"] = {"gw": gw + 1, "transfers": [[int(o), int(i)] for o, i in later]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, path)
    except OSError:
        pass  # memory is a convenience: never fail a run because it can't be written


# ---------------------------------------------------------------------------
# Plan log: every run's advice, so any change of mind can be traced later
# ---------------------------------------------------------------------------
LOG_KEEP = 500  # newest entries kept per team


def log_path(cache_dir: Path | str, team_id: int) -> Path:
    return Path(cache_dir) / "plans" / f"{int(team_id)}.log.jsonl"


def _read_lines(path: Path) -> list[str]:
    """The log holds names like Šeško as they are, so always use UTF-8, whatever the system default
    (Windows' can't store them). Lines saved in another encoding keep everything but those letters."""
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def log_run(cache_dir: Path | str | None, team_id: int, entry: dict) -> None:
    if not cache_dir:
        return
    path = log_path(cache_dir, team_id)
    entry = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = _read_lines(path) if path.exists() else []
        lines.append(json.dumps(entry, ensure_ascii=False))
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines[-LOG_KEEP:]) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def read_log(cache_dir: Path | str | None, team_id: int) -> list[dict]:
    if not cache_dir:
        return []
    try:
        lines = _read_lines(log_path(cache_dir, team_id))
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out

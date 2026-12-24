"""Turn a report dict into readable terminal text, with colour when it helps.

Colour guide (when enabled):
  green = good (gains, easy fixtures, strong form)   red = bad (losses, hard fixtures, injuries)
  yellow = warnings                                   magenta = captaincy
"""

from __future__ import annotations

from .style import Style, visible_len

_plain = Style(False)


def table(headers: list[str], rows: list[list], align: str | None = None, s: Style = _plain) -> str:
    """Rows may contain coloured cells: widths are computed on visible characters."""
    cells = [[str(h) for h in headers]] + [[str(c) for c in r] for r in rows]
    widths = [max(visible_len(row[i]) for row in cells) for i in range(len(headers))]
    align = align or "l" * len(headers)

    def pad(c: str, w: int, a: str) -> str:
        gap = " " * (w - visible_len(c))
        return gap + c if a == "r" else c + gap

    def fmt(row):
        return "  ".join(pad(c, w, a) for c, w, a in zip(row, widths, align)).rstrip()

    head = "  ".join(pad(s(h, "bold"), w, a) for h, w, a in zip(cells[0], widths, align)).rstrip()
    lines = [head, s("  ".join("-" * w for w in widths), "dim")]
    lines += [fmt(r) for r in cells[1:]]
    return "\n".join(lines)


def _rank(n) -> str:
    return f"{n:,}" if isinstance(n, int) else "-"


VERDICT_COLOUR = {"worked": "bgreen", "about even": "white", "good decision, bad luck": "bgreen",
                  "right call, lost this week": "bgreen", "lost this week": "byellow", "got lucky": "byellow",
                  "missed": "bred"}
WHO = {"you": "You made", "both": "You and the tool made", "tool only": "The tool advised (you didn't make it)",
       "tool said wait": "The tool said to wait with"}


def render_chip_plan(cp: dict, s: Style = _plain) -> list[str]:
    """Lines for the chip plan (used by `analyze` and `chips`)."""
    out: list[str] = []

    def bullet(text: str, mark: str = "*", colour: str = "dim") -> str:
        return f"  {s(mark, colour)} {text}"

    out.append(s(cp["this_week"], "bold", "bgreen" if cp["this_week"].startswith("Play") else "white"))
    if cp["advice"]:
        rows = []
        for a in cp["advice"]:
            when = f"GW{a['gw']}" if a["gw"] else "hold"
            rows.append([s(a["label"], "bold"),
                         s(when, "bgreen", "bold") + (s("  <- this week", "bgreen") if a["play_now"] else ""),
                         s.signed(a["expected_gain"]), s(f"after GW{a['window_end']}", "dim")])
        out.append(table(["Chip", "Play in", "xPts gain", "Expires"], rows, "llrl", s))
        for a in cp["advice"]:
            out.append(bullet(f"{s(a['label'], 'bold')}: {a['why']}."))
    if cp["weekly"]:
        keys = ["bboost", "3xc"] + [k for k in ("freehit", "wildcard") if any(k in r for r in cp["weekly"])]
        names = {"bboost": "Bench Boost", "3xc": "Triple Captain", "freehit": "Free Hit", "wildcard": "Wildcard"}
        chosen = {a["chip"]: a["gw"] for a in cp["advice"]}
        rows = []
        for r in cp["weekly"]:
            row = [s(f"GW{r['gw']}", "dim"), f"{r['your_xi']:.1f}"]
            for k in keys:
                v = r.get(k, 0.0)
                cell = f"+{v:.1f}" + (f" {r.get('3xc_player', '')}" if k == "3xc" else "")
                row.append(s(cell + " <", "bgreen", "bold") if chosen.get(k) == r["gw"] else cell)
            rows.append(row)
        out.append("")
        out.append(s("Expected gain from each chip, week by week ", "bold")
                   + s("(", "dim") + s("< = chosen week", "bgreen", "bold") + s("):", "dim"))
        out.append(table(["GW", "Your XI"] + [names[k] for k in keys], rows, "lr" + "r" * len(keys), s))
    for gw, teams in cp["doubles"].items():
        out.append(s(f"Double GW{gw}: ", "bgreen", "bold") + ", ".join(teams))
    for gw, teams in cp["blanks"].items():
        out.append(s(f"Blank GW{gw}: ", "bred", "bold") + ", ".join(teams))
    for n in cp["notes"]:
        out.append(bullet(s(n, "dim")))
    return out


def _squad_table(lineup: dict, s: Style) -> str:
    rows = []
    for tag, group in (("", lineup["starting"]), ("bench", lineup["bench"])):
        for p in group:
            name = p["name"] + (" (C)" if p["name"] == lineup["captain"] and not tag else "")
            rows.append([p["pos"], s(name, "bold") if not tag else s(name, "dim"), p["team"], f"{p['price']:.1f}",
                         s.fixtures(p["fixture"]),
                         f"{p['points']:.1f}", s(tag, "dim")])
    return table(["Pos", "Player", "Club", "£m", "Fixture", "xPts", ""], rows, "lllrlrl", s)


def render_chip_advice(r: dict, color: bool = False) -> str:
    """Screen output for `fpl-coach chips`."""
    s = Style(color)
    out = []

    def heading(text: str) -> None:
        out.append(f"\n{s(text, 'bold', 'bcyan')}\n{s('=' * len(text), 'dim')}")

    if "overview" in r:
        heading(f"Chip plan for {r.get('team') or 'your team'}")
        out.extend(render_chip_plan({**r["overview"], "this_week": _this_week(r["overview"]), "doubles": {},
                                     "blanks": {}}, s))
        out.append("")
        out.append(s("Details for one chip: --chip free-hit | wildcard | bench-boost | triple-captain "
                     "(add --gw N for another week).", "dim"))
        return "\n".join(out).strip("\n")
    if r.get("unavailable"):
        return r["unavailable"]
    chip, gw = r["chip"], r["gw"]
    heading(f"{chip} for GW{gw}" + (f" (playable GW{r['window'][0]}–{r['window'][1]})" if r.get("window") else ""))
    cur = r["current"]
    if "squad" in r:
        sq = r["squad"]
        if chip == "Wildcard":
            out.append(f"Best squad for GW{r['per_week'][0]['gw']}–{r['per_week'][-1]['gw']} "
                       f"(£{r['cost']:.1f}m of £{r['budget']:.1f}m): {s.signed(r['gain'])} points over those weeks "
                       "compared with your current squad.")
        else:
            fh_points = s(f"{sq['points']:.1f}", "bold")
            out.append(f"Best one-week team (£{r['cost']:.1f}m of £{r['budget']:.1f}m): {fh_points} "
                       f"projected points vs {cur['points']:.1f} for your team ({s.signed(r['gain'])}).")
        out.append(f"Formation {sq['formation']}, captain {s(sq['captain'], 'bold')}.")
        out.append(_squad_table(sq, s))
        ch = r["changes"]
        out.append(f"Keeps {ch['kept']} of your 15. "
                   + (s("In: ", "bgreen", "bold") + ", ".join(ch["in"]) if ch["in"] else "No changes needed."))
        if ch["out"]:
            out.append(s("Out: ", "bred", "bold") + ", ".join(ch["out"]))
        if chip == "Wildcard":
            out.append(table(["GW", "Your squad", "Wildcard squad"],
                             [[f"GW{w['gw']}", f"{w['current']:.1f}", f"{w['wildcard']:.1f}"] for w in r["per_week"]],
                             "lrr", s))
        if chip == "Free Hit" and r["gain"] < 5:
            out.append(s(f"Only {r['gain']:+.1f} points: your team already suits GW{gw}. A Free Hit is worth most "
                         "when several of your players blank, are injured or face hard fixtures.", "byellow"))
        out.append(s("Budget uses current prices; FPL may sell your players for slightly less. Use --budget to set "
                     "your exact Free Hit/Wildcard budget.", "dim"))
    elif chip == "Bench Boost":
        bench_points = s(f"{cur['bench_points']:.1f}", "bold")
        out.append(f"Your bench is projected {bench_points} points in GW{gw}:")
        out.append(_squad_table({**cur, "starting": [], "captain": ""}, s))
        out.append(table(["GW", "Bench points"], [[f"GW{w['gw']}", f"{w['bench_points']:.1f}"] for w in r["by_week"]],
                         "lr", s))
        for risk in r["risks"]:
            out.append(s("⚠ " + risk, "byellow"))
        if r["transfers"]:
            out.append(s("Transfers that make the Bench Boost stronger (and don't hurt later weeks):", "bold"))
            out.append(table(["Out", "In", "Fixture", f"GW{gw} gain", "Next weeks"],
                             [[t["out"], t["in"], t["fixture"], s.signed(t["bench_boost_gain"]),
                               s.signed(t["next_weeks"])] for t in r["transfers"]], "lllrr", s))
        else:
            out.append("No single transfer clearly improves it.")
    elif chip == "Triple Captain":
        best = r.get("best")
        if best:
            top = best["options"][0]
            extra = s(f"+{top['points']:.1f}", "bgreen", "bold")
            out.append(f"Best: {s(top['name'], 'bold')} in GW{best['gw']} ({top['fixture']}), {extra} extra points.")
        out.append(table(["GW", "Your best options (extra points from the chip)"],
                         [[f"GW{w['gw']}", ", ".join(f"{o['name']} {o['fixture']} +{o['points']:.1f}"
                                                   for o in w["options"])] for w in r["by_week"]], "ll", s))
        if r.get("not_owned"):
            out.append(s(f"Not in your team but strong for GW{gw}: ", "dim")
                       + ", ".join(f"{o['name']} ({o['team']}, £{o['price']:.1f}m) +{o['points']:.1f}"
                                   for o in r["not_owned"]))
        out.append(s("Ranked on underlying stats (xG/xA), which predicts big hauls better than short hot streaks.",
                     "dim"))
    for n in r.get("notes", []):
        out.append(s("* " + n, "dim"))
    return "\n".join(out).strip("\n")


def _this_week(ov: dict) -> str:
    now = [a for a in ov["advice"] if a.get("play_now")]
    return f"Play {now[0]['label']} this week." if now else "No chip this week."


def render_review(rv: dict, s: Style = _plain) -> list[str]:
    """Lines for 'how last gameweek's decisions turned out'."""
    out = []
    pts = rv.get("your_points")
    avg = rv.get("average")
    if pts is not None:
        head = f"You scored {s(pts, 'bold')}"
        if rv.get("hit_cost"):
            head += s(f" (after a -{rv['hit_cost']} hit)", "dim")
        if avg:
            head += f"; average {avg}"
        out.append("  " + head + ".")
    if not rv.get("had_advice"):
        out.append(s("  No saved advice from before that deadline (the plan log started with v0.9), so only your "
                     "own decisions are reviewed.", "dim"))
    items = rv.get("transfers", []) + rv.get("tool_only", []) + rv.get("tool_waited", [])
    for d in items:
        colour = VERDICT_COLOUR.get(d["verdict"], "white")
        out.append(f"  {s(WHO.get(d['who'], d['who']), 'bold')}: {d['out']} → {d['into']}   "
                   + s(d["verdict"].upper(), colour, "bold"))
        out.append(s(f"     {d['into']}: {d['in_line']}  |  {d['out']}: {d['out_line']}", "dim"))
        exp = "" if d.get("expected_gain") is None else f"Projected before the deadline {s.signed(d['expected_gain'])}, "
        out.append(f"     {exp}points from chances {s.signed(d['chance_gain'])}, actual points {s.signed(d['actual_gain'])}")
    if not items:
        out.append("  No transfers that week.")
    c = rv.get("captain") or {}
    if c.get("yours"):
        line = f"  Captain: you picked {s(c['yours'], 'bold')} ({c['yours_points']:.0f} pts)"
        if c.get("tool") and c["tool"] != c["yours"] and c.get("tool_points") is not None:
            line += f", the tool advised {c['tool']} ({c['tool_points']:.0f})"
        if c.get("best") and c["best"] not in (c["yours"], c.get("tool")):
            line += s(f"; best in your XI was {c['best']} ({c['best_points']:.0f})", "dim")
        out.append(line + ".")
    out.append(s("  Each figure is player bought minus player sold. Points from chances = goals and assists "
                 "replaced by what the chances were worth (xG, xA). 'Bad luck' = the chances were there but "
                 "weren't finished; 'right call, lost this week' = the data favoured the move but the other "
                 "player got the better chances. Judge transfers over several weeks.", "dim"))
    return out


def render(report: dict, color: bool = False, teams: bool = False) -> str:
    s = Style(color)

    def heading(text: str) -> str:
        return f"\n{s(text, 'bold', 'bcyan')}\n{s('=' * len(text), 'dim')}"

    def bullet(text: str, mark: str = "*", colour: str = "dim") -> str:
        return f"  {s(mark, colour)} {text}"

    t = report["team"]
    gws = report["horizon"]
    out = [s(f"{t['name']}", "bold") + s(f"  ({t['manager']})", "dim")]
    bank = f"£{t['bank']}m"
    out.append(
        f"GW{t['current_gw']}: {s(t['gw_points'], 'bold')} pts | Total {s(t['overall_points'], 'bold')} | "
        f"Rank {s(_rank(t['overall_rank']), 'bold')} | Bank {s(bank, 'bold')} | "
        f"Value £{t['team_value']}m | Free transfers: {s(t['free_transfers'], 'bold', 'bgreen')}"
    )
    if gws:
        out.append(s(f"Looking ahead at GW{gws[0]}–GW{gws[-1]} (model: {report.get('model', 'blend')}).", "dim"))

    # ------------------------------------------------------------------ last gameweek
    if report.get("last_gw"):
        out.append(heading(f"How GW{report['last_gw']['gw']} went"))
        out.extend(render_review(report["last_gw"], s))

    # ------------------------------------------------------------------ squad
    out.append(heading("Squad health"))
    rows = []
    weeks = max(len(gws), 1)
    for p in report["squad"]:
        role = s(" (C)", "bmagenta", "bold") if p["captain"] else s(" (V)", "magenta") if p["vice"] else ""
        pens = s(" P", "bcyan", "bold") if any("penalty taker" in r and "first" in r for r in p.get("set_pieces", [])) else ""
        name = p["name"] + role + pens + ("" if p["starting"] else s(" [bench]", "dim"))
        rows.append([
            s(p["position"], "dim"), name, p["team"], s(f"{p['price']:.1f}", "dim"),
            s.form(p["form"]), s.per_gw(p["projected"], weeks),
            s.fixtures(p["fixtures"]), ", ".join(s.flag(f) for f in p["flags"]),
        ])
    out.append(table(["Pos", "Player", "Club", "£m", "Form", "xPts", "Fixtures (difficulty)", "Flags"],
                     rows, "llrrrrll", s))
    out.append(s("Fixtures: CAPS = home, lower case = away; ", "dim") + s("easy", "bgreen") + s(" · ", "dim")
               + "average" + s(" · ", "dim") + s("hard", "bred") + s(". xPts = projected points over the horizon;", "dim"))
    out.append(s("P", "bcyan", "bold") + s(" = first-choice penalty taker.", "dim"))
    news = [bullet(f"{s(p['name'], 'bold')}: {s(p['news'], 'byellow')}", "!", "byellow")
            for p in report["squad"] if p["news"]]
    if news:
        out.append("News:\n" + "\n".join(news))

    # ------------------------------------------------------------------- plan
    pl = report.get("plan")
    if pl and pl.get("formation"):
        out.append(heading(f"Your plan for GW{pl['gw']}"))
        for line in pl.get("stability") or []:
            colour = "byellow" if line.startswith(("Plan changed", "Last run's plan")) else "bcyan"
            out.append(s("↻ " + line, colour))
        if pl.get("stability"):
            out.append("")
        if pl["transfers"]:
            out.append(s("1. Make these transfers:", "bold", "bblue"))
            for tr in pl["transfers"]:
                out.append("")
                out.append(
                    f"   {s('OUT', 'bred', 'bold')} {s(tr['out'], 'bold')} ({tr['out_team']}, £{tr['price_out']:.1f}m)"
                    f"  {s('->', 'dim')}  {s('IN', 'bgreen', 'bold')} {s(tr['into'], 'bold')} "
                    f"({tr['into_team']}, £{tr['price_in']:.1f}m)   confidence: {s.confidence(tr['confidence'])}")
                out.append(f"      {s('Why sell ' + tr['out'] + ':', 'bold')}")
                out += [f"        {s('✗', 'bred', 'bold')} {r}" for r in tr["out_reasons"]]
                out.append(f"      {s('Why buy ' + tr['into'] + ':', 'bold')}")
                out += [f"        {s('✓', 'bgreen', 'bold')} {r}" for r in tr["in_reasons"]]
                out += [f"        {s('⚠', 'byellow', 'bold')} {s(r, 'byellow')}" for r in tr.get("cautions", [])]
                weekly = "  ".join(
                    f"{s('GW' + str(w['gw']), 'dim')} {s.signed(w['in'] - w['out'])}" for w in tr["weekly"])
                out.append(f"      {s('Week by week:', 'bold')} {weekly}")
                out.append(f"      {s(tr['summary'], 'dim')}")
                if tr["warning"]:
                    out.append(f"      {s('! ' + tr['warning'], 'byellow')}")
            cost = s(f"-{pl['hit_cost']} hit", "bred", "bold") if pl["hits"] else s("no hit", "bgreen")
            out.append("")
            out.append(f"   Uses {pl['free_transfers_used']} free transfer(s), {cost}, "
                       f"£{pl['bank_after']:.1f}m left in the bank.")
        elif pl.get("deferred"):
            out.append(s("1. No transfers this week: wait (see below).", "bold", "bblue"))
        else:
            out.append(s("1. No transfers: save your free transfer.", "bold", "bblue"))
        if pl.get("deferred"):
            out.append("")
            out.append(s(f"   ⏳ Good move, but make it after GW{pl['gw']}:", "bold", "byellow"))
            for tr, why in zip(pl["deferred"], pl.get("timing") or []):
                out.append(f"   {s('OUT', 'bred', 'bold')} {s(tr['out'], 'bold')} ({tr['out_team']})  {s('->', 'dim')}  "
                           f"{s('IN', 'bgreen', 'bold')} {s(tr['into'], 'bold')} ({tr['into_team']})")
                out.append(f"      {s(why, 'dim')}")
            out.append(s("      The tool remembers this and will check it again next week.", "dim"))
            out.append("")

        out.append(s(f"2. Start this XI ({pl['formation']}):", "bold", "bblue"))
        by_pos: dict = {}
        for p in pl["starting"]:
            by_pos.setdefault(p["position"], []).append(p)
        for pos in ("GKP", "DEF", "MID", "FWD"):
            names = []
            for p in by_pos.get(pos, []):
                if p["name"] == pl["captain"]:
                    nm = s(p["name"] + " (C)", "bmagenta", "bold")
                elif p["name"] == pl["vice"]:
                    nm = s(p["name"] + " (V)", "magenta")
                else:
                    nm = p["name"]
                names.append(f"{nm} {s.per_gw(p['xpts'])}")
            out.append(f"     {s(pos, 'dim')}  " + s("  ·  ", "dim").join(names))
        out.append(f"   {s('Bench (in order):', 'dim')} " + ", ".join(p["name"] for p in pl["bench"]))
        out.append(s(f"3. Captain {pl['captain']}, vice {pl['vice']}.", "bold", "bblue"))
        if pl.get("captain_reason"):
            out.append(f"   {s(pl['captain_reason'], 'dim')}")
        delta = pl["expected_points"] - pl["expected_points_no_transfers"]
        exp = f"{pl['expected_points']:.1f}"
        out.append(f"{s('Expected GW' + str(pl['gw']) + ' points:', 'bold')} {s(exp, 'bgreen', 'bold')} "
                   f"({s.signed(delta)} vs your best XI without transfers, after hits).")

        tgt = pl.get("target")
        ol = pl.get("target_outlook") or {}
        if tgt and ol:
            ch = ol["chance"] * 100
            colour = "bgreen" if ch >= 40 else "byellow" if ch >= 20 else "bred"
            out.append(f"{s(f'Target {tgt:.0f} pts:', 'bold')} {s(f'{ch:.0f}% chance', colour, 'bold')} this gameweek. "
                       f"Likely range {ol['p10']:.0f}–{ol['p90']:.0f} pts (median {ol['median']:.0f}).")
            ce = report.get("ceiling") or {}
            if ce:
                out.append("   Your team projects " + s(f"{ce['current_avg']:.1f}", "bold") + " a week. The best possible squad "
                           "for your budget projects " + s(f"{ce['best_avg']:.1f}", "bold")
                           + f" ({ce['best_chance_next'] * 100:.0f}% chance of {tgt:.0f}+ next week).")
                if ce["best_avg"] < tgt:
                    out.append(s(f"   So no squad averages {tgt:.0f}: every team has blank weeks. The realistic goal is more "
                                 f"{tgt:.0f}+ weeks, which this plan maximises.", "byellow"))
            out.append(s(f"   For context: the average manager scores ~50 a week and top-10k managers ~60.", "dim"))

        if pl.get("impact") and (pl["transfers"] or tgt):
            out.append("")
            out.append(s("How the plan changes each upcoming gameweek (best XI + captain):", "bold"))
            has_chance = tgt and "chance_after" in pl["impact"][0]
            rows = []
            for r in pl["impact"]:
                row = [s(f"GW{r['gw']}", "dim"), f"{r['before']:.1f}", f"{r['after']:.1f}", s.signed(r["after"] - r["before"])]
                if has_chance:
                    row += [f"{r['chance_before'] * 100:.0f}%", s.signed((r["chance_after"]) * 100, "{:.0f}%", 0.5)
                            if r["chance_after"] >= r["chance_before"] else s(f"{r['chance_after'] * 100:.0f}%", "bred")]
                rows.append(row)
            cols = ["GW", "Now", "With plan", "Change"] + ([f"{tgt:.0f}+ now", f"{tgt:.0f}+ with plan"] if has_chance else [])
            out.append(table(cols, rows, "lrrr" + ("rr" if has_chance else ""), s))
        for r in pl["reasoning"]:
            out.append(bullet(r))

    # -------------------------------------------------------------- transfers
    out.append(heading("More transfer ideas"))
    if report["transfers"]:
        rows = [
            [
                s(tr["position"], "dim"),
                f"{tr['out']} ({tr['out_team']}, {tr['price_out']:.1f})",
                f"{tr['into']} ({tr['into_team']}, {tr['price_in']:.1f})",
                s.signed(tr["gain"]),
                s.signed(tr["net_gain"]) + (s(" after -4", "bred") if tr["hit"] else ""),
            ]
            for tr in report["transfers"]
        ]
        out.append(table(["Pos", "Out", "In", "xPts gain", "Net"], rows, "lllrr", s))
        out.append(s("Other single transfers worth considering, each on its own within your budget.", "dim"))
    else:
        out.append("No single transfer clearly improves your squad. Rolling the transfer is fine.")

    # ------------------------------------------------------------- patterns
    tp = report.get("totw_patterns") or {}
    if tp:
        out.append(heading("What wins Team of the Week"))
        pf = tp["points_from"]
        out.append(f"From {tp['appearances']} Team-of-the-Week appearances in {tp['gameweeks']} gameweeks "
                   f"(average {tp['avg_points']} pts):")
        out.append(bullet(f"their points came from goals {s(str(pf['goals']) + '%', 'bold')}, bonus "
                          f"{s(str(pf['bonus']) + '%', 'bold')}, appearance {pf['appearance']}%, clean sheets "
                          f"{pf['clean_sheets']}%, assists {pf['assists']}%"))
        out.append(bullet(f"{s(str(tp['got_bonus']) + '%', 'bold')} got bonus points, "
                          f"{s(str(tp['scored_or_assisted']) + '%', 'bold')} scored or assisted"))
        out.append(bullet(f"defenders: {tp['defenders_clean_sheet']}% kept a clean sheet, {tp['defenders_home']}% "
                          f"played at home; forwards: {tp['forwards_home']}% at home"))
        for g, name in (("ATT", "Midfielders & forwards"), ("DEF", "Defenders & goalkeepers")):
            gp = tp["groups"].get(g)
            if not gp:
                continue
            if gp["used"]:
                drivers = ", ".join((s("+", "bgreen") if w > 0 else s("-", "bred")) + " " + f for f, w in gp["drivers"])
                out.append(bullet(f"{s(name, 'bold')}: pattern {s('used', 'bgreen')} (tested on recent weeks, "
                                  f"AUC {gp['auc']:.2f}). Strongest signals: {drivers}"))
            else:
                auc_txt = f", AUC {gp['auc']:.2f}" if gp["auc"] is not None else ""
                out.append(bullet(f"{s(name, 'bold')}: pattern {s('not used', 'byellow')} ({gp['reason']}{auc_txt}); "
                                  "projections rely on the stats model"))

    # ------------------------------------------------------------ team play
    tpl = report.get("team_play") or []
    sf = report.get("style_factors") or {}
    if tpl:
        out.append(heading("How teams play"))
        by_ctrl = sorted(tpl, key=lambda r: r["control"], reverse=True)
        by_sot = sorted(tpl, key=lambda r: r["shots_on_target_against"], reverse=True)
        names = lambda rows: ", ".join(f"{r['team']} {r['control'] * 100:.0f}%" for r in rows)  # noqa: E731
        if by_ctrl[0]["control"] - by_ctrl[-1]["control"] >= 0.05:
            out.append(bullet(f"{s('Control the game most', 'bold')} (share of the dangerous play): "
                              + s(names(by_ctrl[:4]), "bgreen")))
            out.append(bullet(f"{s('Pinned back most', 'bold')}: " + s(names(by_ctrl[-4:][::-1]), "bred")))
        if by_sot[0]["shots_on_target_against"] > 0:
            out.append(bullet(f"{s('Let opponents test the keeper most', 'bold')}: "
                              + s(", ".join(f"{r['team']} {r['shots_on_target_against']:.1f}" for r in by_sot[:4]),
                                  "bgreen")
                              + s(" shots on target a match: good targets for your attackers", "dim")))
        for g, name in (("ATT", "Midfielders & forwards"), ("DEF", "Defenders & goalkeepers")):
            info = sf.get(g)
            if not info:
                continue
            if info["used"]:
                out.append(bullet(f"{s(name, 'bold')}: style factors {s('used', 'bgreen')} in projections: "
                                  + ", ".join(info["used"])))
            else:
                out.append(bullet(f"{s(name, 'bold')}: style shown for context, {s('not used', 'byellow')} in "
                                  f"projections ({info['reason']})"))
        if not teams:
            out.append(s("Add --teams for every club's profile.", "dim"))
        else:
            styles = {r["team"]: r["style"] for r in report.get("team_styles") or []}
            gives = {r["team"]: ", ".join(r["concedes_most_to"]) for r in report.get("team_styles") or []}
            rows = []
            for r in by_ctrl:
                lately = r["recent_control"]
                trend = ""
                if lately is not None:
                    d = lately - r["control"]
                    trend = s(f"{lately * 100:.0f}%", "bgreen" if d >= 0.04 else "bred" if d <= -0.04 else "white")
                sh = r["xg_share"]
                rows.append([s(r["team"], "bold"), f"{r['control'] * 100:.0f}%", trend or s("-", "dim"),
                             f"{r['xg_for']:.2f}", f"{r['xg_against']:.2f}", f"{r['shots_on_target_against']:.1f}",
                             f"{sh.get('FWD', 0) * 100:.0f}/{sh.get('MID', 0) * 100:.0f}/{sh.get('DEF', 0) * 100:.0f}",
                             styles.get(r["team"], ""),
                             "; ".join(r["labels"]) or s("-", "dim"), gives.get(r["team"]) or s("-", "dim")])
            out.append(table(["Club", "Control", "Lately", "xG for", "xG ag", "SoT ag", "Chances F/M/D", "Style",
                              "How they play", "Gives points to"], rows, "lrrrrrrlll", s))
            out.append(s("Per match. Control = share of the match's dangerous play (FPL threat), a proxy for who "
                         "spends the game in the other half. Lately = last 4 matches. SoT ag = shots on target "
                         "allowed. Chances F/M/D = how the team's xG splits between forwards, midfielders and "
                         "defenders.", "dim"))

    # ------------------------------------------------------------------ chips
    cp = report.get("chip_plan")
    out.append(heading("Chip plan"))
    if cp:
        out.extend(render_chip_plan(cp, s))
        out.append(s("For the team or transfers behind a chip: fpl-coach chips <team id> --chip free-hit "
                     "(or wildcard, bench-boost, triple-captain).", "dim"))

    # ----------------------------------------------------------------- review
    rv = report.get("review")
    if rv:
        out.append(heading("Season review"))
        out.append(f"Points lost to hits:        {s(rv['points_lost_to_hits'], 'bred' if rv['points_lost_to_hits'] else 'bgreen', 'bold')}")
        out.append(f"Points left on your bench:  {s(rv['bench_points_wasted'], 'byellow', 'bold')}")
        out.append(
            f"Captaincy points missed:    {s(rv['captain_points_missed'], 'bred', 'bold')} "
            f"(best pick in your XI {rv['captain_correct']}/{rv['captain_weeks']} weeks)"
        )
        if rv["avg_vs_average"] is not None:
            out.append(
                f"Vs the average manager:     {s.signed(rv['avg_vs_average'])} pts/GW, "
                f"above average in {rv['weeks_above_average']}/{rv['gameweeks']} weeks"
            )
        if rv["best_gw"]:
            out.append(f"Best / worst GW:            {s('GW' + str(rv['best_gw']['gw']), 'bgreen')} "
                       f"({rv['best_gw']['points']}) / {s('GW' + str(rv['worst_gw']['gw']), 'bred')} "
                       f"({rv['worst_gw']['points']})")
        worst = [r for r in rv["worst_captain_calls"] if r["lost"] > 0]
        if worst:
            out.append("Costliest captain calls:")
            for r in worst:
                lost = f"-{r['lost']} pts"
                out.append(f"  GW{r['gw']}: {r['captain']} ({r['captain_points']}) vs "
                           f"{r['best']} ({r['best_points']}), {s(lost, 'bred')}")
        trend = [f"GW{gw} {_rank(rk)}" for gw, rk in rv["rank_trend"]]
        if trend:
            out.append("Rank trend: " + " → ".join(trend))

    if report["notes"]:
        out.append(heading("Notes"))
        out += [s(f"- {n}", "dim") for n in report["notes"]]
    return "\n".join(out) + "\n"

<p align="center">
  <img src="docs/images/banner.svg" alt="fpl-coach: free, open-source analysis for your Fantasy Premier League team" width="100%">
</p>

<p align="center">
  <a href="https://github.com/davidchands/fpl-coach/actions/workflows/tests.yml"><img src="https://github.com/davidchands/fpl-coach/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776ab" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="no dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

<p align="center">
  <b>Type in your team ID and get a full report:</b> which transfers to make, who to start and captain, when to play each chip, and where you've been losing points.<br>
  Built on real FPL data, including how each team plays, to find the players most likely to score.<br>
  No login. No password. No sign-up.
</p>

---

## Contents

- [What you get](#what-you-get)
- [Getting better every week](#getting-better-every-week): plan memory, transfer timing, weekly review
- [Quick start](#quick-start)
- [Options](#options)
- [How it works](#how-it-works)
- [How accurate is it?](#how-accurate-is-it)
- [Use it in your own code](#use-it-in-your-own-code)
- [FAQ](#faq)
- [Roadmap](#roadmap) · [Contributing](#contributing) · [License](#license)

---

## What you get

### 1. Your plan for next gameweek, with reasons
A complete, ready-to-copy plan: **which transfers to make, who to start, the bench order and who to captain**, and **why**.

Every transfer comes with:
- ✗ **why to sell** (injury, rarely starting, poor form, tough fixtures, points running ahead of his stats…)
- ✓ **why to buy** (form, minutes, xG/xA compared with others in his position, clean-sheet odds, fixtures, price…)
- ⚠ **anything to watch out for** (a hot streak that may cool off, a small sample, a knock)
- a **week-by-week comparison** and a **confidence** rating (high / medium / low)

It's built for **consistent points, not one lucky week**:
- It plans **at least 6 gameweeks ahead**, so a move that helps next week but costs you later is seen for what it is.
- It **penalises any plan that makes a week worse** than your current team, and shows you a gameweek-by-gameweek "now vs with plan" table to prove it.
- Decisions use **confidence-adjusted** projections. Proven starters whose points are backed by underlying stats beat hot streaks and players with few minutes, and the same goes for picking the captain.
- It searches every single transfer *and every pair* (so it finds "sell an injured £7.6m striker for a £5.7m one and use the money to upgrade a defender"), takes a **-4 only when the gain clearly beats it**, and saves your free transfer when nothing is worth making.

<img src="docs/images/v5-plan.png" alt="Gameweek plan with explained transfers, week-by-week gains, starting XI, captain and per-gameweek impact" width="100%">

### Points-target mode: `--target 70`
Want 70+ points a week? `fpl-coach analyze <id> --target 70` **plays every upcoming gameweek out 3,000 times** and tells you:
- your **chance of reaching the target** this week, and the likely range (for example, "34% chance, likely 47–84, median 64");
- the chance **week by week, now vs with the plan**;
- the **ceiling**: what the best possible squad for your budget would average. That shows whether a target is realistic. Every team has blank weeks, so even a perfect squad rarely *averages* 70. The realistic goal is more 70+ weeks, and that's what the plan maximises.

In target mode, the captain is the player who gives your team the best chance of reaching the target (often a higher-ceiling pick). The plan also uses that chance to break ties between plans with similar expected points.

The simulator treats clean sheets as a team event, so a defence keeps or concedes together. It also models players starting, being benched or coming off the bench, and bookings. Each player's simulated average is matched to his projection.

### What wins Team of the Week (learned from this season)
Every run, the tool studies **every Team of the Week so far** and compares those players with every other starter. It only uses what was known *before* kick-off:
- the player's xG, xA and defensive actions per 90, his start rate and points per start;
- home or away;
- his own team's attacking output;
- how many chances his opponent concedes, and how many FPL points it gives away to his position;
- penalty duties.

It learns a pattern for each position group on the earlier weeks, then **tests it on the most recent weeks before trusting it**. A pattern is only used if it predicts those unseen weeks well (AUC ≥ 0.65), and then only as a gentle tilt of ±15% at most. That tilt adds **only what the pattern knows beyond xG, xA and points per start**, so player quality is never counted twice.

Findings from GW1–11 of 2026/27 (119 Team-of-the-Week appearances):

| | |
|---|---|
| How they scored | goals 35%, **bonus 20%**, appearance 16%, clean sheets 14%, assists 11% |
| Bonus | **98%** got bonus points; **85%** scored or assisted (100% of midfielders and forwards) |
| Defenders | **81%** kept a clean sheet; 62% played at home |
| Forwards | **68%** played at home |
| Midfielders & forwards | Pattern **passes** its test (AUC 0.80 on unseen weeks, against 0.69 for xG alone). Ball-winning midfielders almost never make it; playing at home, starting every week and playing for a team that creates a lot all help. |
| Defenders & goalkeepers | Pattern **fails** its test (AUC 0.46): clean sheets are too random to predict this way, so the tool relies on its clean-sheet model instead |

### How teams play (measured, not guessed)

fpl-coach measures how every club plays from FPL's own match-by-match stats, then uses that to explain each transfer. For every player in every match, FPL's live data records threat (shots and touches in dangerous areas), creativity, xG, xA, tackles, clearances/blocks/interceptions, recoveries and saves.

| Measure | What it tells you |
|---|---|
| **Control** | The team's share of the match's dangerous play: who spends the game in the other half |
| **Deep defending** | Clearances, blocks and interceptions per match: high means pinned back |
| **Shots on target allowed** | How often opponents test the keeper: good targets for your attackers |
| **Chance channel** | How the team's xG splits between forwards, midfielders and defenders |
| **Player share** | Each player's share of his team's dangerous play, chances created and xG |

This season after GW12:

| Club | Control | Lately | Shots on target allowed | How they play |
|---|---|---|---|---|
| ARS | 62% | 59% | 2.8 | controls games; rarely defends its box; keeper rarely tested |
| MCI | 62% | 60% | 4.0 | controls games; rarely defends its box |
| TOT | 60% | **77%** | 3.1 | controls games; keeper rarely tested; more control lately |
| EVE | 48% | 47% | 4.0 | attack runs through the striker (52% of xG) |
| MUN | 50% | **42%** | 5.6 | wins the ball back a lot; lets opponents test the keeper; less control lately |
| CRY | 36% | 35% | **6.2** | often pinned back; defends deep; lets opponents test the keeper |

Transfer reasons then read like: *"creates 23% of LIV's chances · LIV control games (59% of the dangerous play, 4th) · next opponent SUN let teams into dangerous areas (3rd most)"*, with cautions such as *"next opponent BHA create a lot"* for a defender.

**Does style actually predict points?** The tool tests it on every run. Each style factor is added to the stats model and must beat it on later gameweeks it hasn't seen, by at least 2.5 standard errors (since 7 factors are tried). On simulated seasons this never switched on a factor for pure noise (0 of 20) and found a real effect in most seasons (13 of 20).

After GW12 the honest answer is **not yet**. A player's share of his team's dangerous play is the most promising factor for attackers, but it doesn't clear the bar. For clean sheets, "the opponent rarely controls games" is just under it (2.48 against 2.5). So style is shown for every club and in every transfer reason, but it only changes projected points once the data proves it, which the tool re-checks automatically each week.

Run `--teams` for every club's full profile, including **which positions it gives points away to**. Transfer reasons also name each player's **role** (penalty-box striker, creator, ball-winning defender…).

### 2. Squad health check
Every player in your 15 rated: form, the next five fixtures with difficulty, projected points, and a warning for anything that should worry you (injuries, players who rarely start, poor form, tough runs, blank gameweeks).

The terminal output is **colour-coded** so it's quick to read. Fixtures are coloured like on the FPL website (**green** = easy, white = average, **red** = hard), along with gains and losses, form, injuries and your captain. Colour switches off automatically when you save the output to a file. Use `--no-color` to turn it off, or set `NO_COLOR=1`.

<img src="docs/images/v5-squad.png" alt="Squad health table with projected points, fixtures and warning flags" width="100%">

### 3. Chip plan (and season review)
Tells you **when to play each chip**, worked out in expected points instead of guesswork. For every gameweek a chip could still be played in, it calculates:

| Chip | What it's worth in a given week |
|---|---|
| **Bench Boost** | Your four bench players' expected points |
| **Triple Captain** | Your best captain's expected points (the extra 1×), ranked on underlying stats so it favours high-ceiling premiums over short hot streaks |
| **Free Hit** | How much a squad built for that week alone (same budget) beats yours |
| **Wildcard** | How much a fully rebuilt squad beats yours over the next 6 weeks |

It then picks the best week for each chip, one chip per week, before each chip expires. It tells you whether to play one **this week**, and shows the full week-by-week table so you can see why. Below that is an honest look back at your season: points lost to hits, points left on your bench, and your costliest captain calls.

<img src="docs/images/v5-chips.png" alt="Chip plan with recommended weeks, week-by-week chip values and season review" width="100%">

<details>
<summary><b>The research behind the chip planner</b></summary>

The planner puts widely shared FPL strategy into numbers:

- **Bench Boost and Triple Captain are worth most in double gameweeks**, when players get two matches. That's where they score highest in the planner too, because doubles count twice.
- **Free Hit is the tool for blank gameweeks**, when several clubs don't play, or any week when many of your players face tough opponents at the same time. Analysts also endorse playing it aggressively in a big double, which the planner does when that's worth more.
- **A first-half Triple Captain works best on a premium at home to a weak or newly promoted side.** For 2026/27, the official FPL site points to Haaland at home to promoted clubs. On a real squad the planner independently picked Haaland v Hull in GW16.
- **Wildcard when the squad needs an overhaul**, or the week before a Bench Boost so all 15 players are set up for it.
- **Rules:** one chip per gameweek. First-half chips must be played by the GW19 deadline or they're lost. A first Free Hit in GW19 rules out the second one in GW20.
- Benchmark for flagging a "modest" chip week: a good Bench Boost or Triple Captain is worth roughly 15–25 points in a double gameweek.

Sources: [premierleague.com: chips in 2026/27](https://www.premierleague.com/en/news/4679879/whats-happening-with-fpl-chips-in-202627) · [premierleague.com: two sets of chips](https://www.premierleague.com/en/news/4362027) · [Fantasy Football Scout: chip strategy](https://www.fantasyfootballscout.co.uk/2026/04/09/the-ultimate-fpl-chip-strategy-guide-for-all-16-scenarios) · [Fantasy Football Scout: quantifying chip impact](https://www.fantasyfootballscout.co.uk/2019/11/28/quantifying-the-impact-of-fpl-decisions-with-chip-season-arriving-earlier)
</details>

> Screenshots are from a real 2026/27 team after Gameweek 11, anonymised.

---

## Getting better every week

These features keep the advice consistent and show you whether it's working.

### Chip advice you can act on: `fpl-coach chips`

The chip plan tells you *when*; `fpl-coach chips` tells you *what to do*:

| Command | What you get |
|---|---|
| `fpl-coach chips 8863604` | Every chip you still have: which week each is worth most, and the best order to play them |
| `--chip free-hit` | The best 15-player team for that gameweek within your budget, with captain, players in/out, and how much it beats your current team |
| `--chip wildcard` | The best squad for the next 6 gameweeks, with week-by-week points against your current squad |
| `--chip bench-boost` | Your bench's projected points each week, players who might not play, and transfers that make the boost stronger without hurting later weeks |
| `--chip triple-captain` | The best player and week to triple (ranked on underlying stats), plus strong options you don't own |

Add `--gw 18` to plan for a later week, `--budget 102.8` to set your exact Free Hit or Wildcard budget, and `--doubt`/`--out` for team news. If a Free Hit would only gain a few points, it says so: that usually means your team already suits the week and the chip is worth more later.

### Plans that don't flip-flop

fpl-coach remembers the plan it gave you last time, on your own computer only (`~/.cache/fpl-coach/plans/`). On the next run it keeps that plan unless a new one is **at least 2 points better** over the coming weeks (3 points for chip timing). When it changes its mind it tells you why:

```
↻ Kept the plan from your last run (Rogers → Barnes). Today's best alternative (Palmer → Gibbs-White) is only +0.8 points better over the coming weeks, below the 2-point bar for changing plans.
↻ Chip timing changed since your last run: Free Hit GW14 → Free Hit GW17 (+6.2 points better).
```

Transfers you've already made are recognised, and a saved plan that's no longer possible (a player sold, injured or unaffordable) is explained and replaced.

### Transfer timing: now, or after this gameweek?

A transfer can be right and still badly timed: if the player you're selling has the better fixture *this* week, it can pay to wait. For every suggested transfer the tool compares making it now with making it next week. It counts the free transfer you'd roll, any hit you'd avoid, and the risk of a price change. It postpones the move only when waiting is at least 0.5 points better, so moves never get postponed forever:

```
⏳ Good move, but make it after GW15:
   OUT Jackson (AVL)  ->  IN Calvert-Lewin (LEE)
      Wait with Jackson → Calvert-Lewin until after GW15: Jackson has the better GW15 (cov(2): 4.6 vs 3.3 projected).
      It's still the right move for GW16 onwards.
```

The postponed move is remembered and checked again next week. In a replay of 2026/27 GW5–14 it fired rarely: 51 of about 26,000 good-on-paper transfers, saving a little each time. It's a safety net, not a big source of points.

### Weekly review: was it the decision or the luck?

At the top of each report (and with `fpl-coach review`), the last finished gameweek is reviewed. Each transfer is judged on three numbers, each "player bought minus player sold":

| Number | Meaning |
|---|---|
| Projected | What the tool expected before the deadline (from the plan log) |
| Points from chances | Real points with goals and assists replaced by the xG and xA of the chances |
| Actual | Real points |

Lost on points but not on chances means **good decision, bad luck**: the chances were there but weren't finished. Lost on both while the projection favoured the move means **right call, lost this week**: the other player genuinely got better chances, which the data didn't predict. Lost on both with a poor projection means **missed**. Every run is also saved in a plan log on your computer (`~/.cache/fpl-coach/plans/`), so you can always trace why advice changed.

### Captain: stats vs form, tested

Projections blend underlying stats (60%) with recent form (40%). We replayed 2026/27 GW4–13 using only the data available before each week, and checked which mix best predicted the points players actually scored (1,574 player-gameweeks):

| Mix (stats / form) | Correlation with real points |
|---|---|
| 100 / 0 | 0.207 |
| 80 / 20 | 0.222 |
| **60 / 40 (used)** | **0.225** |
| 40 / 60 | 0.222 |
| 0 / 100 | 0.212 |

When the stats-only and form-only views would pick different captains, the report shows both, so you can see the trade-off.

---

## Quick start

**1. Install** (Python 3.10 or newer, nothing else needed):

```bash
pip install git+https://github.com/davidchands/fpl-coach.git
```

**2. Find your team ID.** Log in at [fantasy.premierleague.com](https://fantasy.premierleague.com), click **Points**, and look at the address bar:

```
https://fantasy.premierleague.com/entry/1234567/event/11
                                        ^^^^^^^
                                        your team ID
```

**3. Run it:**

```bash
fpl-coach analyze 1234567
```

That's it. The first run takes a few seconds while it downloads your season. After that, data is cached for 10 minutes.

---

## Options

| Option | What it does |
|---|---|
| `--horizon 6` | How many gameweeks to look ahead (default **5**) |
| `--free-transfers 2` | Your free transfers. Estimated from your history if you leave it out |
| `--bank 1.5` | Money in the bank in £m. Read from FPL if you leave it out |
| `--target 70` | Points target per gameweek: shows your chance of reaching it, the realistic ceiling for your budget, and picks the captain and plan that give the best chance |
| `--max-hits 0` | Most -4 hits the plan may take (default **1**; `0` = never take a hit) |
| `--model xg` | Projection model: `blend` (default), `xg` or `form`. See [How it works](#how-it-works) |
| `--no-review` | Skip the season review (much faster, fewer requests) |
| `--json` | Print everything as JSON, to feed your own tools |
| `--teams` | Also show every club's full playing profile: control, shots allowed, where its chances come from, and the positions it gives points away to |
| `--no-color` | Plain text, no colours (also when output goes to a file, or with `NO_COLOR=1`) |
| `--no-cache` | Ignore the cache and fetch fresh data |
| `--doubt "Rogers,Calafiori"` | Your own team news: players you've heard are doubtful next gameweek are planned as 50% to play (captain, lineup and transfers adjust) |
| `--out "Rogers"` | Players you've heard will miss next gameweek. Add the club if a name is shared: `--out "Barnes:NEW"` |
| `--fresh` | Ignore the plan saved by your last run and plan from scratch |

Two more commands:

| Command | What it does |
|---|---|
| `fpl-coach review 8863604` | How the last finished gameweek's decisions turned out (`--gw 15` for another week) |
| `fpl-coach chips 8863604` | Which chip to play and when; add `--chip free-hit`, `wildcard`, `bench-boost` or `triple-captain` for the team or transfers behind it (`--gw 18` for another week) |
| `fpl-coach history 8863604` | Every plan the tool has given you, with times, captains and any change of mind (`--last 20`) |

Examples:

```bash
fpl-coach analyze 1234567 --horizon 8          # plan further ahead
fpl-coach analyze 1234567 --free-transfers 3   # you know better than the estimate
fpl-coach analyze 1234567 --max-hits 0         # a plan that never costs you points
fpl-coach analyze 1234567 --target 70          # chase 70+ point weeks
fpl-coach analyze 1234567 --json > report.json # save the full report
```

---

## How it works

<img src="docs/images/how-it-works.svg" alt="FPL API → api.py → analysis.py → terminal, JSON or Python library" width="100%">

fpl-coach only **reads** public data from the official FPL API: the same data the FPL website shows you. It never asks for a login and can't change your team.

### Projected points

Every upcoming fixture is scored by two models, blended **60% / 40%**:

1. **Underlying stats.** What a player *should* score based on his expected goals (xG), expected assists (xA), his team's chance of a clean sheet, saves and defensive contributions, scored with FPL's own scoring rules. This sees through luck: a striker with lots of chances but no goals is rated as dangerous, not out of form.
2. **Recent output.** What he *has* been scoring: form and points per game.

Both are adjusted for the opponent's real strength (home or away) and for how often the player actually starts. Double gameweeks count twice and blank gameweeks score zero. Injured players come back gradually: quickly for knocks and suspensions, slowly when FPL lists the return date as unknown, and never for players who have left the club.

### The research behind every projection

The tool uses every useful detail in the official FPL data, not just form:

| Detail | How it's used |
|---|---|
| **Opponent strength from real data** | Each club's expected goals for and against per match, with home advantage. FPL's own strength ratings are blank this season and its 1–5 difficulty scale is coarse, so fixtures are rated on what teams actually create and concede (blended 65/35 with FPL's difficulty). |
| **Recent form** | Minutes, starts, xG, xA, goals conceded and defensive actions over the **last 4 gameweeks**, blended with the season. This catches players who've lost or won their place. |
| **Set pieces** | First-choice penalty takers (marked **P**), corner and free-kick takers. |
| **Suspension risk** | Five Premier League yellow cards within a club's first 19 league games means a one-match ban, so players on 4 bookings have their projections reduced in the weeks a ban could land. |
| **Known absences** | FPL's "scout risks", for example loan players who can't face their parent club in a specific gameweek. |
| **Price changes** | FPL's overnight price-change projections: "buy before it rises" and "sell before it falls". Only strong signals count, because most players sit in the middle of the scale. |
| **Injuries and minutes** | Chance of playing, injury news, and slower recovery when the return date is unknown. |

One thing the tool deliberately **ignores**: FPL's own `ep_next` "expected points". This season it's identical to each player's form, so it adds no independent information.

<details>
<summary><b>Show the exact formula</b></summary>

For one start against an opponent with difficulty rating `FDR`:

```
  2                                              appearance
+ xG/90  × goal points (GK 10 · DEF 6 · MID 5 · FWD 4) × attack factor(FDR)
+ xA/90  × 3                                     × attack factor(FDR)
+ clean-sheet points × P(0 goals conceded)       conceded ~ Poisson(xGC/90 × defence factor(FDR))
− E[goals conceded ÷ 2]                          GK and DEF
+ (saves/90 − 1) ÷ 3                             GK
+ 2 × P(defensive actions ≥ 10 DEF / 12 MID·FWD) actions ~ Poisson(per-90 rate)
+ bonus points per start
```

| FDR | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| attack factor | 1.25 | 1.12 | 1.00 | 0.85 | 0.70 |
| defence factor | 0.75 | 0.88 | 1.00 | 1.15 | 1.30 |

Two corrections keep it honest:
- **Small samples are shrunk** towards the average for the position (worth about 5 full games), so one lucky cameo doesn't top the rankings.
- **Rates are scaled by real minutes per start**, because attackers are often subbed off around the hour mark.

The scoring values are read from the game itself, so if FPL changes the rules the model follows automatically.
</details>

---

## How accurate is it?

<img src="docs/images/model-accuracy.png" alt="Scatter plot of projected vs actual points per game for 166 starters, correlation 0.79" width="100%">

For the 166 players who have started at least 8 games this season, the underlying-stats model's prediction lines up with what they actually scored with a **correlation of 0.79**. Points above the dashed line are players outscoring their underlying numbers (often because of a hot streak that may not last). Points below it are players who've been unlucky.

It's a solid baseline, not a crystal ball:
- It runs about **0.3 points high for midfielders and forwards**, because yellow cards and early substitutions aren't modelled yet.
- It runs slightly **low for goalkeepers**, because penalty saves aren't modelled.
- Team strength is measured from this season's xG (blended with FPL's 1–5 difficulty ratings), so early in a season it leans more on FPL's ratings.

Use it as a second opinion, not a replacement for watching the games.

---

## Use it in your own code

Everything the CLI shows is available as plain Python dicts, so you can build a web app, Discord bot or AI assistant on top:

```python
from fpl_coach import FPLClient, analyze_team

report = analyze_team(FPLClient(), 1234567, horizon=5)

plan = report["plan"]
for t in plan["transfers"]:
    print("OUT", t["out"], "→ IN", t["into"])
print("Captain:", plan["captain"], "| expected points:", plan["expected_points"])
```

Or from the command line: `fpl-coach analyze 1234567 --json`.

---

## FAQ

**Is it safe? Does it need my password?**
No password, no login, nothing to sign in to. Your team ID is public: anyone can already see your team on the FPL website with it. fpl-coach can only read data and cannot make transfers for you.

**Why does the free-transfer number look wrong?**
FPL doesn't publish it without a login, so fpl-coach works it out from your transfer history (+1 per week, up to 5 saved, no new one in a Wildcard or Free Hit week). Special cases like extra transfers handed out mid-season can throw it off, so pass `--free-transfers` to set it yourself.

**Why are selling prices sometimes off?**
Your real selling price (after price rises) also needs a login, so current prices are used. You may have slightly less money than the tool thinks.

**Why not use Understat, FBref or Opta for tactics?**
Understat, the main free source of shot data, has been offline since 2 November 2026. FBref lost its advanced stats in January 2026 when Opta ended the data agreement, and sites like SofaScore and FotMob don't allow scraping. FPL's own match stats are free, official and live, and they turn out to be detailed enough to measure how teams play.

**It says "The FPL API is unavailable".**
FPL switches off its API while it updates between gameweeks. Try again in an hour or two.

---

## Roadmap

- [x] Squad health, lineup, captaincy, transfers, chips, season review
- [x] Gameweek planner: best combination of transfers + starting XI + captain, hits only when worth it
- [x] Chip planner: expected-points value of every chip in every week, best week for each
- [x] Explained transfers, confidence ratings, consistency-first planning, colour output
- [x] Underlying-stats model (xG, xA, clean sheets, saves, defensive contributions)
- [x] Research layer: opponent strength from data, recent form, set pieces, suspension risk, absences, price changes
- [x] Points-target mode with simulation and budget ceiling
- [x] Team-of-the-Week pattern learning (self-validating), team styles, player roles
- [x] How teams play: control, deep defending, shots allowed, chance channels, player shares, matchup reasons (self-validating)
- [x] Plan memory (no flip-flopping), your own team news (`--doubt`, `--out`), captain stats-vs-form view
- [x] Transfer timing check, plan log (`history`), weekly decision review (`review`)
- [x] Chip advice (`chips`): best Free Hit and Wildcard teams, Bench Boost transfers, Triple Captain pick
- [ ] Free lineup-prediction model trained on FPL start/minutes history, scored every gameweek
- [ ] Show the full Wildcard / Free Hit squad, not just its value
- [ ] Chip planning that combines chips (e.g. Wildcard → Bench Boost)
- [ ] Mini-league comparison and effective ownership
- [ ] Web app: paste your ID, get the report in your browser
- [ ] MCP server, so Claude and other AI assistants can analyse your team

Ideas and requests are welcome in [Issues](https://github.com/davidchands/fpl-coach/issues).

---

## Contributing

Pull requests are very welcome, especially better projection models.

```bash
git clone https://github.com/davidchands/fpl-coach.git
cd fpl-coach
pip install -e ".[dev]"
pytest
```

The project is small on purpose:

| File | What's in it |
|---|---|
| `fpl_coach/api.py` | The only code that touches the network: fetching and caching |
| `fpl_coach/analysis.py` | All the football logic, as pure functions: easy to test |
| `fpl_coach/planner.py` | The gameweek planner: transfer search, lineup and captain |
| `fpl_coach/chips.py` | The chip planner: chip values per week, squad builder, best timing |
| `fpl_coach/research.py` | Every extra piece of evidence: team strength, recent form, set pieces, bans, prices |
| `fpl_coach/target.py` | The points-target simulator and the budget ceiling |
| `fpl_coach/patterns.py` | Team-of-the-Week pattern learning and validation, team styles, player roles |
| `fpl_coach/memory.py` | Saves the last plan and a log of every run on your computer |
| `fpl_coach/chip_advice.py` | `fpl-coach chips`: the teams and transfers behind each chip |
| `fpl_coach/review.py` | Weekly decision review: projected vs chances vs actual points |
| `fpl_coach/tactics.py` | How teams play (control, deep defending, shots allowed, chance channels), player shares, matchup reasons and the significance test for style factors |
| `fpl_coach/coach.py` | Glues them together into one report |
| `fpl_coach/report.py` · `style.py` · `cli.py` | Terminal output, colours and command-line options |
| `tests/` | A fake season that never calls the real API |

To refresh the README screenshots: `fpl-coach analyze <id> --color | python docs/render_terminal.py docs/images/report.png`.

---

## License

[MIT](LICENSE), free to use, change and share.

fpl-coach is a fan project and is not affiliated with the Premier League or Fantasy Premier League. The FPL API is unofficial and may change without notice.

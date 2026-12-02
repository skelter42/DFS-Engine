# NFL Pick'em Model — Handoff to Claude Code

**Paste this whole file into Claude Code as the opening prompt** (or save it as `CLAUDE.md` at the repo root). The repo should contain:

```
CLAUDE.md / HANDOFF.md            this file
pickem_model.py                   ownership model + board builder + Monte Carlo sim (runs as-is for Week 13)
data/ownership_training_data.csv  every game Weeks 1-12: Vegas favorite, de-vig p, actual pool pick rate
data/nfelo_2026-12-02.csv         latest nfelo power-ratings export (Rhye uploads a new one each week)
```

---

## Your job

You're taking over a weekly modeling workflow for Rhye's NFL moneyline pick'em pool. Each week:

1. Rhye sends last week's **pick rates** (share of the pool on each team), the **standings** (his record/rank, 14th place, 1st place) and usually a new **nfelo CSV**.
2. You append the pick rates to `data/ownership_training_data.csv`, update team records, pull the new week's **moneylines + QB injury news**, build the board, run the sim, and return the **pick sheet** (fades bolded) + **tiebreaker**.
3. Rerun Thursday (before TNF lock) and Sunday morning (before the 1:00 PM ET lock) for line moves and inactives.

How Rhye wants answers: **direct and concise, concrete recommendations, short tables (he reads on his phone).** Never just agree — push back with math when he's wrong. Always end with the explicit list: "Fades: X, Y, Z. Everything else is the favorite. Tiebreaker: N."

---

## Pool rules

- Splash Sports, **92 entrants**, $75 entry, Weeks 1–18. Pick the straight-up winner (moneyline) of **every** game.
- **Each game locks at its own kickoff** (Thursday games lock Thursday, Sunday games editable until 1 PM ET, etc.). Watch odd weeks: Week 12 started *Wednesday* (GB@LAR) with three Thanksgiving games and a Black Friday game.
- **Weekly prize:** $135 to the most correct picks that week. Tiebreaker = guess the total points of the week's final game (usually MNF). Rhye's convention: **floor of the MNF over/under** (e.g., 51.5 → 51).
- **Season:** top 14 cumulative make a playoff "draft" (each picks an NFL playoff team; payouts $135–$1,110 depending on how far the team goes). A bottom-of-top-14 slot is worth roughly **$170** in expectation. Season tiebreak for 14th is cumulative O/U miss.
- Organizer: BSchamper. Playoff draft is a ranked 1–14 team list emailed in.

## Current state (after Week 12)

| | Record | Rank |
|---|---|---|
| Rhye | **113-66** | **70th of 92** |
| 14th place | 122-57 | 14th |
| Leader | 125-54 | 1st |

- **9 games back of 14th with 6 weeks left (Weeks 13–18).** The sim gives under 1% for the top 14 with any strategy.
- **Strategy (decided Dec 2): maximize weekly-prize EV.** That means roughly **3–5 fades per week**. Expected value is about $20–23 for the rest of the season, against about $2 for all-chalk. Re-check the fade count each week with the sim.
- Season history: all-chalk through Week 10 (Rhye was 1–2 back of 14th). He fell to 6 back after Week 10 and moved to adaptive fades. Weeks 11–12 fades went 2-4 (the Raiders and Panthers hit in Week 12).

## Week 13 recommendation (already given to Rhye, Dec 2)

Lines from bet365 on Dec 1. **Fades:** Rams vs KC (Thu; nfelo has LAR 60%), Steelers vs HOU (SNF), Jaguars @ CHI, Cardinals vs PHI, Falcons vs DET. **Everything else is the favorite:** Bengals, Packers, Buccaneers, 49ers, Commanders, Broncos, Bills, Vikings, Seahawks. **Tiebreaker 51** (DAL@SEA, 51.5).
Watch items: **Caleb Williams (abdomen).** If he's out, CHI–JAX may flip. **Purdy** has a regular ankle sprain and might return. **Herbert** is still in concussion protocol. **Maye** is out (fibula), possibly for the season. **Watson** (CLE) is out for the season. **Lamar** is on IR.

---

## Methodology (agreed rules — keep them)

### 1. Win probabilities
- **De-vig** moneylines proportionally: p = imp(fav) / (imp(fav)+imp(dog)).
- **nfelo blend rule:** only when the Vegas favorite is **under 53%** AND the line move is **not injury-driven**, use **75% Vegas / 25% nfelo**. Otherwise Vegas alone (Rhye wants injury/QB moves to override the ratings model). nfelo win prob = 1/(1+10^(-(elo_fav − elo_dog ± 48)/400)), +48 for the home team. **Raiders are "OAK" in the nfelo file.**
- Don't switch to nfelo-only: it misses QB injuries (e.g., it had NYG 47% when Vegas had 72%).
- Sagarin (sagarin.com/sports/nflsend.htm) was checked once. It's a usable cross-check, but its full-season ratings lag QB changes (use the RECENT column for teams with QB changes). It isn't part of the model.

### 2. Field ownership model (share of pool on the Vegas favorite)
```
own = 0.95 * inv_logit( a + b*logit(p) + c*logit(p)^2 + d*rd )
```
- `rd` = favorite win% − underdog win% entering the week (ties count 0.5).
- Fit by least squares on logit(own/0.95), **recency half-life 3 weeks**, **p capped at 0.83** (the quadratic bends down above that).
- 0.95 cap: since Week 10 no favorite has topped ~92–96%, because some entrants go blank or stale.
- Walk-forward tests: curvature + records beat linear, spread-only, and the old "3-point spread step" (dropped once all data was in). A typical miss is **5–7 points per game**.
- **Known bias:** the model overprojects the favorite on **close games (52–60%)**. In Week 12 it was off by 14–17 points on LAR/GB, NE/LAC, SEA/SF and TB/CAR. A lot of entrants lock early in the week and don't update after line flips or QB news. Consider adding a "line moved after Tuesday" feature or shrinking close-game projections toward 50%.
- Other field behavior: the field picks off **records and brand** more than the line. Examples: SEA 46% vs a 5-0 KC; WAS 51% at 63.5%; NYJ 35% at 55%. Midweek QB injuries are under-reacted to (CIN 56% after Lamar was ruled out).

### 3. Fade selection
Score each game: **score = (1 − p) × own − 0.5 × (2p − 1)**, only where own > 0.5. If the favorite is already the less-picked side, picking it *is* the contrarian play (e.g., SEA in Week 12). Fade the top-k scores.

### 4. Monte Carlo
- 92 entrants built around the real standings: leader, 12 between 14th and the leader, 14th, the people between 14th and Rhye, and the rest below.
- Each entrant picks the favorite with prob = inv_logit(logit(own) + entrant chalkiness), chalkiness ~ N(0, 0.6). Scenarios: "equal field" (corr 0) and "leaders chalkier" (corr 0.4 with standing); earlier runs also used "+0.08 logit/week tightening".
- Future weeks: ~15 games, p ~ U(0.51, 0.90), ownership from the model.
- Outputs per fade count: P(top 14), expected weekly wins (ties split), **EV = $170·P(top14) + $135·E[weekly wins]**.
- Adaptive rule used before the weekly-prize pivot: fades = ceil((gap_to_14th + 1)/weeks_left × 2), clipped 0–4.

---

## Data sources that work
- **Lines:** Fox Sports `https://www.foxsports.com/stories/nfl/2026-nfl-odds-week-{N}-lines-spreads-results-all-{G}-games` (G = number of games that week; search first if the URL 404s). Backups: Sportsbook Review weekly odds page, VegasInsider, CBS Sports odds, LewLew Sports (mirrors Fox).
- **Injuries/inactives:** NFL.com/injuries, ESPN "Sunday inactives" fantasy story, CBS inactives tracker, Yahoo/NBC injury reports.
- **Scores/standings:** any scores API or ESPN. Confirm results before refitting.

## Weekly checklist
1. Append last week's rows to the CSV (`wk,fav,dog,p,own,sp,rd`). Use the **pre-lock** Vegas p you used for the board, and own = share on the Vegas favorite. If Rhye reports a share on the underdog, use 1 − that.
2. Update `records` and `standings` in `CONFIG`, then drop in the new nfelo CSV.
3. Pull lines → fill `board` (favorite, dog, fav ML, dog ML, day, fav_is_home, injury_driven).
4. `python pickem_model.py` → choose the fade count with the best EV → output the sheet.
5. Thursday and Sunday: re-pull lines and inactives, flip any pick whose favorite changed, re-score fades on games that haven't locked yet, and update the tiebreaker.
6. Week 18 ends the season. If Rhye ever gets back within ~3 of 14th, rerun with the top-14 objective; fewer fades may win again.

## Pick-rate history Rhye supplied (raw, for reference — already in the CSV)
- **Wk1:** reported as counts of 101 (see CSV). **Wk2:** SF 96, TB 97, BAL 96, PHI 95, LAR 91, LAC 92, KC 95, NE 86, BUF 94, CHI 88, SEA 93, DAL 92, GB 84, CAR 71, DEN 62, HOU 61.
- **Wk3–5:** see CSV.
- **Wk6:** SEA 69, JAX 88, IND 97, PIT 83, BAL 80, CAR 66, CHI 60, NE 97, NYG 70, LAR 98, KC 97, BUF 94, GB 75, SF 97.
- **Wk7:** CHI 73, PIT 78, CIN 56, NYJ 97, CLE 86, CAR 93, HOU 94, SF 87, MIN 94, DEN 93, DET 73, LAR 77, KC 54 (so SEA 46), DAL 92.
- **Wk8:** GB 96, TB 61, DET 81, JAX 99, DAL 96, CIN 100, LV 64 (NYJ 36), BUF 94, PIT 85, LAR 97, NE 95, KC 58, WAS 92, SEA 86.
- **Wk9:** JAX 87, CIN 83, DEN 85, LAR 95, NO 63, DAL 92, KC 100, NYG 92, DET 96, HOU 82, SEA 100, NE 66, SF 99, CHI 96, BUF 79.
- **Wk10:** NYG 82, DET 86, NO 54, HOU 79, GB 77, IND 83, KC 91, JAX 94, BUF 94, LAR 92, SEA 92, SF 91, CIN 82, BAL 84.
- **Wk11:** HOU 88, CHI 92, CAR 77, DAL 91, PIT 87, BUF 92, DET 89, KC 92, LAC 72, DEN 92, JAX 84, SF 61, CIN 90.
- **Wk12:** LAR 56, DET 56 (CHI 44), DAL 93, BUF 72, DEN 81, JAX 96, CIN 96, NYG 98, HOU 94, NYJ 85, MIN 95, NE 64, WAS 89, SF 75 (SEA 25), CLE 87, TB 56.

Standings history: after Wk5 48-31 (47th; 14th 51-28) → Wk6 56-37 (46th) → Wk8 76-45 (14th 78-43) → Wk10 96-54 (54th; 14th 102-48) → Wk11 103-60 (64th; 14th 111-52) → Wk12 113-66 (70th; 14th 122-57).

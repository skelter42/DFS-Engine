# NFL Moneyline Pick'em

Rhye's Splash Sports pick'em pool. Pick the straight-up winner of every NFL game, every week. This is separate from the DFS engine. It only shares the repo.

- Rules and prizes: `pool.json`
- Data: `data/<season>/`
- Code: `src/dfs_engine/pickem/`
- The original chat handoff (Dec 2, 2026) is archived as `HANDOFF_2026.md`. **This file supersedes it.**

## Pool

| | |
|---|---|
| Entrants | 92 ($75 entry) |
| Weekly prize | $135 for the most correct picks. Tiebreaker: total points of the week's last game. We enter floor(O/U). |
| Season | Top 14 cumulative make a playoff "draft" worth $135–$1,110. A bottom-of-top-14 slot is worth about $170. Season tiebreak: cumulative O/U miss. |
| Locks | Each game locks at its own kickoff. Watch Wednesday, Thanksgiving, Black Friday, Saturday and international games. |

## Weekly run

```bash
pip install -e '.[pickem]'          # once (numpy, pandas)
python -m dfs_engine.pickem sheet --week 14
```

1. **Monday/Tuesday: close last week.** In `data/2026/boards/weekN.csv`, fill in:
   - `result` (FAV/DOG/TIE)
   - `own_actual`: the pool's share on the **Vegas favorite**. If Rhye gives the share on the dog, use 1 − that.
   - `moved`: 1 if the line or QB news changed after Tuesday, otherwise 0.

   Then run `python -m dfs_engine.pickem close --week N`. It appends the ownership rows, rolls team records forward to Week N+1 and prints our score. Add a row to `standings.csv` with Rhye's W-L and rank, plus 14th and the leader.
2. **Drop the new nfelo export** into `data/2026/nfelo/`. The newest file is used.
3. **Build the board** in `boards/weekN+1.csv`, one row per game:

   | column | meaning |
   |---|---|
   | `kickoff` | `YYYY-MM-DD HH:MM` ET |
   | `fav`, `dog` | team codes. If the moneylines say the other team is favored, the loader swaps them. |
   | `fav_ml`, `dog_ml` | American moneylines |
   | `fav_site` | H = favorite at home, A = away, N = neutral |
   | `injury` | 1 if the line is QB/injury-driven. Keeps nfelo out of the blend. |
   | `ou` | needed for the last game (tiebreaker); optional elsewhere |
   | `result`, `my_pick` | FAV/DOG; fill once known/locked |
   | `own_actual` | pick rate on the favorite once Splash shows it |
   | `notes` | free text |
4. `python -m dfs_engine.pickem sheet --week N+1` prints the sheet and saves `sheets/weekN+1.md` and `.csv`.
5. **Thursday (before TNF) and Sunday (before 1 PM ET): rerun.**
   - Re-pull the lines. A flipped favorite is handled automatically.
   - For games already locked, set `my_pick`, and set `result` if they've been played. Add `own_actual` if Splash shows it.
   - The optimizer conditions on all of that and re-plans the games that are still open.
6. Answer Rhye in this format: short table, fades **bolded**, then exactly: "Fades: X, Y. Everything else is the favorite. Tiebreaker: N."

Lines and injuries come from the sources listed in `HANDOFF_2026.md` (Fox Sports weekly odds story, SBR, VegasInsider, NFL.com/injuries, ESPN inactives). This cloud environment's network policy currently blocks ESPN and Fox. Until those hosts are allowed, lines are typed in. A scraper is the obvious next upgrade.

## Model

### 1. Win probability (unchanged, agreed rules)
- **De-vig:** proportional, p = imp(fav) / (imp(fav) + imp(dog)).
- **nfelo blend:** 75% Vegas / 25% nfelo, only when the Vegas favorite is under 53% *and* the move isn't injury-driven. Otherwise Vegas alone.
  - nfelo: 1 / (1 + 10^(−(Δelo ± 48)/400)), with +48 for the home team.
  - The Raiders are `OAK` in the nfelo file.
  - Never go nfelo-only: it misses QB injuries.
- The blend can push a game below 50%. The optimizer then treats the dog as the higher-probability side automatically.

### 2. Field ownership (unchanged form, now with its error carried into the sim)
`own = 0.95 · inv_logit(a + b·z + c·z² + d·rd)`
- z = logit(min(p, .83))
- rd = favorite win% − dog win% entering the week

Fit on logit(own/.95) with a 3-week recency half-life.

**Re-tested Dec 2 (walk-forward, Weeks 6–12, 100 games):** MAE 6.3 pts, RMSE 9.0 pts. On close games (p < .60) MAE is 10.3 pts.

| variant | MAE | close-game MAE |
|---|---|---|
| **shipped (quad + records)** | **6.3** | **10.3** |
| no recency weighting | 6.4 | 10.7 |
| half-life 2 / 5 | 6.2 / 6.3 | 10.2 / 10.5 |
| linear in logit(p) | 6.9 | 12.5 |
| no records term | 6.9 | 12.4 |
| hinge at 60% | 6.6 | 10.9 |
| + records × close-game interaction | 6.2 | 10.0 |
| + week trend | 6.0 | 9.5 (RMSE worse) |
| ridge-shrunk | 6.9–7.3 | 12–14 |

No variant beats the shipped model by enough to justify another parameter on 179 rows, so the model is kept.

**What changed:** the miss size (logit sd ≈ 0.66) is now **drawn in the simulation**. The old sim treated projected ownership as exact. That overrates fades on games where we are unsure the field is really lopsided.

The close-game bias is real: the field locks early and doesn't update on line flips or QB news. The `moved` column now collects the data to test a "line moved after Tuesday" feature. Re-test with `python -m dfs_engine.pickem backtest` once about 15 moved games exist.

### 3. Picks: weekly-prize optimizer (new; replaces the fade score)
The old rule had two parts:
- It ranked games by `(1−p)·own − 0.5·(2p−1)`.
- It took the top k, with k from a separate season sim.

That can't say how many fades to take. It ignores that fades compound (two fades only pay if both hit) and ignores ownership uncertainty.

The new method scores whole pick sheets directly on the thing that pays: **P(we have the outright most correct picks this week)**, with ties split. It uses common random numbers, so every candidate sheet is judged on the same simulated worlds:

1. Simulate 30k weeks. In each one:
   - Draw game results from p.
   - Draw true ownership from projection + model error.
   - Each of the 91 opponents picks with their own chalkiness ~ N(0, 0.6) on the logit scale.
2. Record the best opponent score and the number of opponents tied at it.
3. Start from the higher-probability side of every game. Flip one game at a time, best flip first. Keep a flip only if the paired gain beats 1 standard error. Then try 1-for-1 swaps.
4. Locked picks stay fixed. Finished games keep their real result.

Sheet output:
- the picks
- P(win) against all-chalk
- the fade-count curve
- close calls (flips worth less than 0.15 pts, left to Rhye's judgment)
- a robustness table (tight/loose field, exact/noisier ownership)

**Week 13 (Dec 2 lines):**
- All-chalk wins the week about 0.3% of the time. It needs every favorite to hit, and then it ties a pile of other chalk entries.
- The best sheet fades **ATL** (field 8% on them) and **JAX** (14%), for about 2.9%.
- The curve is flat from 2 to 4 fades (2.8–3.0%). The 2nd–4th fades (JAX/ARI/PIT/TEN) are nearly interchangeable, and the second fade varies by random seed.
- The chat's 5-fade sheet included LAR. LAR scores worse because 38% of the field is already on the Rams, so that fade buys little separation.

### 4. Season objective
`python -m dfs_engine.pickem season --week N` runs the old top-14 Monte Carlo, ported. Its output is $170·P(top 14) + $135·E[weekly wins] by fade count, under "equal field" and "leaders chalkier" scenarios.

After Week 12 (9 back with 6 left), P(top 14) rounds to 0. Weekly EV is about $20–23 for the rest of the season with fades, versus about $3 all-chalk, which matches the chat's numbers.

**Switch `strategy` in `pool.json` back to season mode if Rhye is within about 3 games of 14th.** That will be the default early next season. Through Week 10 this year, all-chalk was the right season play.

## Known limits / next upgrades
- The tiebreaker is treated as a coin flip among tied entries. Modeling everyone's guesses around the O/U would add a little.
- Field chalkiness sd (0.6) is assumed. Pick rates alone can't identify it, but the robustness table shows the sheet holds from 0.35 to 0.9. Entry-level pick exports (if Splash has them) would let us fit it.
- Games are simulated as independent.
- Automate lines, results and records (ESPN scoreboard API or the Fox odds story) once the network allows it.
- **2027:** start a fresh `data/2027/`, but keep fitting ownership on 2026 data until about Week 4. Early weeks have no records (rd = 0), and the pool was near-unanimous chalk.

## Data notes
- `ownership.csv`, Week 1: rates came as counts out of 101 (the pool size then).
- Week 6: underdogs weren't recorded.
- Week 7: one underdog is unknown.
- These don't matter to the model, which only uses p, own and rd.
- `standings.csv` has gaps where Rhye didn't report the line.

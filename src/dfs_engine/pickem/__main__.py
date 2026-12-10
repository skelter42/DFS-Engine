"""NFL moneyline pick'em.

    python -m dfs_engine.pickem lines    --week 13          # pull lines/results/records from ESPN
    python -m dfs_engine.pickem sheet    --week 13 --pull   # pick sheet (rerun Thu + Sun)
    python -m dfs_engine.pickem rates    --week 12 "LAR 56, DET 56 (CHI 44), ..."  # paste pool pick rates
    python -m dfs_engine.pickem backtest                    # ownership model walk-forward check
    python -m dfs_engine.pickem close    --week 13          # after the week: log pick rates + records
    python -m dfs_engine.pickem season   --week 13          # top-14 objective by fade count

Add --season YYYY for another season (default from pickem/pool.json).
"""

from __future__ import annotations

import argparse
import math

import numpy as np
import pandas as pd

from dfs_engine.pickem import fetch, ownership, season as season_mod, store, weekly

NAMES = {"ARI": "Cardinals", "ATL": "Falcons", "BAL": "Ravens", "BUF": "Bills", "CAR": "Panthers",
         "CHI": "Bears", "CIN": "Bengals", "CLE": "Browns", "DAL": "Cowboys", "DEN": "Broncos",
         "DET": "Lions", "GB": "Packers", "HOU": "Texans", "IND": "Colts", "JAX": "Jaguars",
         "KC": "Chiefs", "LAC": "Chargers", "LAR": "Rams", "LV": "Raiders", "MIA": "Dolphins",
         "MIN": "Vikings", "NE": "Patriots", "NO": "Saints", "NYG": "Giants", "NYJ": "Jets",
         "PHI": "Eagles", "PIT": "Steelers", "SEA": "Seahawks", "SF": "49ers", "TB": "Buccaneers",
         "TEN": "Titans", "WAS": "Commanders"}


def _matchup(r) -> str:
    if r.fav_site == "H":
        return f"{r.dog} @ {r.fav}"
    if r.fav_site == "A":
        return f"{r.fav} @ {r.dog}"
    return f"{r.fav} v {r.dog}"


def _prepare(season: int, week: int):
    pool = store.pool()
    model = ownership.fit(store.load_ownership(season))
    board = store.load_board(season, week)
    g = store.build_board(board, store.load_records(season, week), store.load_nfelo(season), model,
                          store.field_lines(season, week))
    return pool, model, g.sort_values("kickoff").reset_index(drop=True)


def _locks(g: pd.DataFrame):
    pick = g.my_pick.map({"FAV": 1.0, "DOG": 0.0}).astype(float).to_numpy()
    res = g.result.map({"FAV": 1.0, "DOG": 0.0}).astype(float).to_numpy()
    return pick, res, g.own_actual.notna().to_numpy()


def cmd_lines(a):
    b, notes = fetch.update_board(a.season, a.week)
    print(f"Week {a.week}: {len(b)} games -> {store.board_path(a.season, a.week)}")
    for n in notes:
        print("  " + n)
    show = b.assign(p=[f"{store.odds.devig(f, d)*100:.0f}%" if f != "" else "" for f, d in zip(b.fav_ml, b.dog_ml)])
    print(show[["kickoff", "fav", "dog", "fav_ml", "dog_ml", "p", "ou", "result"]].to_string(index=False))


def _strategy_line(a, pool) -> str:
    """Top-14 check from the latest standings row: weekly-prize mode unless we're close."""
    try:
        st = pd.read_csv(store.season_dir(a.season) / "standings.csv").dropna(subset=["me_w", "t14_w"]).iloc[-1]
    except (FileNotFoundError, IndexError):
        return "Standings unknown: playing for the weekly prize."
    gap = int(st.t14_w - st.me_w)
    left = pool["weeks"][1] - a.week + 1
    if gap <= 3:
        return (f"**{gap} back of 14th with {left} weeks left: run `season --week {a.week}` and compare "
                f"before using this weekly-prize sheet.**")
    return f"{gap} games back of 14th with {left} weeks left: top 14 is out of reach, so this sheet maximizes P(win the week's ${pool['weekly_prize']})."


def cmd_sheet(a):
    if a.pull:
        cmd_lines(a)
        print()
    pool, model, g = _prepare(a.season, a.week)
    locked_pick, result_known, own_known = _locks(g)
    n_opp = pool["entrants"] - 1
    sim = lambda n, seed: weekly.simulate_field(g.p, g.own, n_opp, n, a.chalk_sd, model.resid_sd,
                                                own_known, result_known, seed)
    # Search on a few independent sim runs, then judge every finalist (each run's pick plus
    # each step of its fade curve) on one fresh, larger run. Fixes early stopping on the
    # flat 2-4 fade plateau, where single-run gains are inside the noise.
    finalists, plan = {}, None
    for k in range(a.restarts):
        fs_k = sim(a.sims, a.seed + 1000 * k)
        pl = weekly.optimize(fs_k, locked_pick, min_z=a.min_z)
        plan = plan or pl
        finalists[pl.picks.tobytes()] = pl.picks
        x_path = fs_k.p >= 0.5
        fixed0 = ~np.isnan(locked_pick); x_path[fixed0] = locked_pick[fixed0].astype(bool)
        for _, _, j in pl.path[1:]:
            x_path = x_path.copy(); x_path[j] = ~x_path[j]
            finalists[x_path.tobytes()] = x_path
    fs = sim(a.sims * 2, a.seed + 7)
    scored = sorted(((weekly.p_win(fs, x), x) for x in finalists.values()), key=lambda s: -s[0])
    plan.picks, plan.p_win = scored[0][1], scored[0][0]
    plan.chalk_p_win = weekly.p_win(fs, np.where(np.isnan(locked_pick), g.p.to_numpy() >= 0.5, locked_pick == 1))
    x = plan.picks
    base = g.p.to_numpy() >= 0.5
    fixed = ~np.isnan(locked_pick); base[fixed] = locked_pick[fixed].astype(bool)
    marg = weekly.marginal_table(fs, x)

    g["pick"] = np.where(x, g.fav, g.dog)
    g["fade"] = x != (g.p.to_numpy() >= 0.5)
    g["win"] = np.where(x, g.p, 1 - g.p)
    g["field_on_pick"] = np.where(x, g.own, 1 - g.own)
    g["flip_cost"] = marg                     # change in P(win) if this game alone were flipped
    g["status"] = np.where(g.result != "", "final", np.where(fixed, "locked", ""))

    last = g.iloc[-1]
    tb = int(math.floor(last.ou)) if pd.notna(last.ou) else None
    fades = [NAMES.get(t, t) for t in g.loc[g.fade & (g.status == ""), "pick"]]
    favs = [NAMES.get(t, t) for t in g.loc[~g.fade & (g.status == ""), "pick"]]

    lines = [f"# Week {a.week} pick sheet", "", _strategy_line(a, pool), ""]
    lines += ["| Game | Pick | Win | Field | Note |", "|---|---|---|---|---|"]
    for r in g.itertuples():
        pick = f"**{r.pick}**" if r.fade else r.pick
        note = "FADE" if r.fade else ""
        if r.status:
            note = (note + " " + r.status).strip()
        if r.p_vegas < 0.53 and not np.isnan(r.p_nfelo):
            note = (note + f" nfelo {r.fav} {r.p_nfelo*100:.0f}%").strip()
        lines.append(f"| {_matchup(r)} | {pick} | {r.win*100:.0f}% | {r.field_on_pick*100:.0f}% | {note} |")
    ev = plan.p_win * pool["weekly_prize"]
    lines += ["", f"P(win week): **{plan.p_win*100:.1f}%** (all chalk {plan.chalk_p_win*100:.1f}%) "
                  f"= ${ev:.0f} EV vs ${plan.chalk_p_win*pool['weekly_prize']:.0f}", ""]
    lines += ["Fade count curve (best next fade added each step):", "",
              "| Fades | P(win) | Added |", "|---|---|---|"]
    for k, pw, j in plan.path[:9]:
        added = "" if j is None else g.dog[j] if base[j] else g.fav[j]
        lines.append(f"| {k} | {pw*100:.1f}% | {added} |")
    rob = weekly.robustness(g, x, n_opp, max(a.sims // 2, 5000), model.resid_sd, a.seed,
                            own_known, result_known)
    rob_base = weekly.robustness(g, base, n_opp, max(a.sims // 2, 5000), model.resid_sd, a.seed,
                                 own_known, result_known)
    close = g[(g.status == "") & (g.flip_cost > -a.close_call)]
    if len(close):
        lines += ["", "Close calls (flipping one alone moves P(win) less than "
                      f"{a.close_call*100:.2f} pts; your call): "
                  + ", ".join(f"{r.dog if r.pick == r.fav else r.fav} instead of {r.pick}" for r in close.itertuples())]
    lines += ["", "Robustness (same sheet, different field assumptions):", "",
              "| Field | Sheet | Chalk |", "|---|---|---|"]
    for r, rb in zip(rob.itertuples(), rob_base.itertuples()):
        lines.append(f"| {r.scenario} | {r.sheet*100:.1f}% | {rb.sheet*100:.1f}% |")
    lines += ["", f"Fades: {', '.join(fades) if fades else 'none'}. Everything else is the favorite"
                  f"{' (' + ', '.join(favs) + ')' if favs else ''}. Tiebreaker: {tb if tb is not None else 'need MNF O/U'}."]
    text = "\n".join(lines)
    print(text)

    out = store.season_dir(a.season) / "sheets"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"week{a.week}.md").write_text(text + "\n")
    cols = ["kickoff", "fav", "dog", "fav_ml", "dog_ml", "p_vegas", "p_nfelo", "p", "rd", "own_proj", "own",
            "pick", "fade", "win", "field_on_pick", "flip_cost", "status"]
    g[cols].assign(kickoff=g.kickoff.dt.strftime("%Y-%m-%d %H:%M")).round(4).to_csv(out / f"week{a.week}.csv", index=False)
    if a.verbose:
        print("\n" + g[["fav", "dog", "p_vegas", "p_nfelo", "p", "rd", "own_proj", "own", "flip_cost"]].round(3).to_string())
        print(f"\nownership coef {np.round(model.coef, 3)}  resid_sd(logit) {model.resid_sd:.2f}  n={model.n}")


def parse_rates(text: str) -> dict[str, float]:
    """'LAR 56, DET 56 (CHI 44), Rams 61%, SF: 75' -> {team: share}. Codes or nicknames; % or fraction."""
    import re
    alias = {v.upper(): k for k, v in NAMES.items()} | {"NINERS": "SF", "WSH": "WAS", "OAK": "LV", "JAC": "JAX"}
    out = {}
    for name, num in re.findall(r"([A-Za-z0-9]{2,12})\s*[:=]?\s*(\d*\.?\d+)\s*%?", text):
        key = name.upper()
        team = key if key in NAMES else alias.get(key)
        if team:
            v = float(num)
            out[team] = v / 100 if v > 1 else v
    return out


def cmd_rates(a):
    """Paste the pool's pick rates; stores own_actual = share on the Vegas favorite."""
    text = a.text if a.text else open(a.file).read()
    rates = parse_rates(text)
    path = store.board_path(a.season, a.week)
    b = pd.read_csv(path, dtype=str).fillna("")
    done, missing = [], []
    for i, r in b.iterrows():
        if r.fav in rates:
            own = rates[r.fav]
        elif r.dog in rates:
            own = 1 - rates[r.dog]
        else:
            missing.append(f"{r.fav}-{r.dog}"); continue
        b.loc[i, "own_actual"] = f"{own:.3f}"
        done.append(f"{r.fav} {own*100:.0f}%")
    b.to_csv(path, index=False)
    print(f"Week {a.week}: stored field share on the favorite for {len(done)} games: " + ", ".join(done))
    if missing:
        print("No rate given for: " + ", ".join(missing))
    extra = set(rates) - set(b.fav) - set(b.dog)
    if extra:
        print("Ignored (not on this week's board): " + ", ".join(sorted(extra)))


def cmd_backtest(a):
    df = store.load_ownership(a.season)
    print(ownership.backtest_report(df))
    m = ownership.fit(df)
    print(f"current fit (through W{m.through_week}, n={m.n}): coef {np.round(m.coef, 3)}")


def cmd_close(a):
    """Log the finished week: ownership rows (pre-lock Vegas p + actual share on the favorite),
    records entering next week, and our score."""
    _, model, g = _prepare(a.season, a.week)
    missing = g[(g.result == "") | g.own_actual.isna()]
    if len(missing):
        raise SystemExit("Fill result (FAV/DOG/TIE) and own_actual for: "
                         + ", ".join(f"{r.fav}-{r.dog}" for r in missing.itertuples()))
    d = store.season_dir(a.season)
    own = store.load_ownership(a.season)
    own = own[own.wk != a.week]
    moved = g["moved"] if "moved" in g else pd.Series([""] * len(g))
    # Training rows are from the MIDWEEK favorite's view (that's the line the pool picked off).
    flip = (g.p_field < 0.5).to_numpy()
    fav = np.where(flip, g.dog, g.fav); dog = np.where(flip, g.fav, g.dog)
    pf = np.where(flip, 1 - g.p_field, g.p_field)
    own_mid = np.where(flip, 1 - g.own_actual, g.own_actual)
    p_close = np.where(flip, 1 - g.p_vegas, g.p_vegas)
    res = g.result.to_numpy().copy()
    res[flip] = pd.Series(res[flip]).map({"FAV": "DOG", "DOG": "FAV", "TIE": "TIE"}).to_numpy()
    new = pd.DataFrame(dict(wk=a.week, fav=fav, dog=dog, p=np.round(pf, 3), own=np.round(own_mid, 3),
                            sp=[round(store.odds.implied_spread(x), 1) for x in pf],
                            rd=np.round(np.where(flip, -g.rd, g.rd), 3), moved=moved.fillna("").to_numpy(),
                            p_close=np.round(p_close, 3), result=res))
    pd.concat([own, new], ignore_index=True).to_csv(d / "ownership.csv", index=False)

    rec = store.load_records(a.season, a.week + 1)
    r = pd.read_csv(d / "records.csv")
    r = r[r.week != a.week + 1]
    add = pd.DataFrame([dict(week=a.week + 1, team=t, w=w, l=l, t=tt) for t, (w, l, tt) in sorted(rec.items())])
    pd.concat([r, add], ignore_index=True).to_csv(d / "records.csv", index=False)

    sheet = d / "sheets" / f"week{a.week}.csv"
    picks = g.my_pick.where(g.my_pick != "")
    if picks.isna().any() and sheet.exists():
        s = pd.read_csv(sheet)
        by_game = {frozenset((r.fav, r.dog)): ("FAV" if r.pick == r.fav else "DOG") for r in s.itertuples()}
        # sheets store picks relative to that sheet's favorite; re-express vs the board's favorite
        sheet_fav = {frozenset((r.fav, r.dog)): r.fav for r in s.itertuples()}
        alt = []
        for r in g.itertuples():
            k = frozenset((r.fav, r.dog)); v = by_game.get(k)
            if v is not None and sheet_fav[k] != r.fav:
                v = "DOG" if v == "FAV" else "FAV"
            alt.append(v)
        picks = picks.fillna(pd.Series(alt, index=g.index))
    if picks.notna().all():
        right = int((picks == g.result).sum())
        print(f"Week {a.week}: our sheet went {right}-{len(g) - right}")
    print(f"Logged {len(new)} ownership rows and records entering Week {a.week + 1}. "
          f"Add the standings row to standings.csv.")


def cmd_season(a):
    pool, model, g = _prepare(a.season, a.week)
    st = pd.read_csv(store.season_dir(a.season) / "standings.csv").dropna(subset=["lead_w"]).iloc[-1].to_dict()
    st = {k: int(v) for k, v in st.items() if k != "week"}
    weeks_left = pool["weeks"][1] - a.week + 1
    print(f"Gap to 14th: {st['t14_w'] - st['me_w']} with {weeks_left} weeks left")
    for name, corr in [("equal field", 0.0), ("leaders chalkier", 0.4)]:
        rows = [season_mod.simulate(g, model, st, weeks_left, k, pool, a.sims, leader_corr=corr, seed=a.seed)
                for k in a.fades]
        print(f"\n{name}\n" + pd.DataFrame(rows).to_string(index=False))


def main(argv=None):
    pool = store.pool()
    ap = argparse.ArgumentParser(prog="python -m dfs_engine.pickem")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("lines", "rates", "sheet", "backtest", "close", "season"):
        p = sub.add_parser(name)
        p.add_argument("--season", type=int, default=pool["season"])
        p.add_argument("--seed", type=int, default=1313)
        if name != "backtest":
            p.add_argument("--week", type=int, required=True)
        if name == "rates":
            p.add_argument("text", nargs="?", help="pasted pick rates, e.g. 'LAR 56, DET 56 (CHI 44)'")
            p.add_argument("--file")
        if name == "sheet":
            p.add_argument("--pull", action="store_true", help="refresh lines/results from ESPN first")
            p.add_argument("--sims", type=int, default=40000)
            p.add_argument("--chalk-sd", type=float, default=0.6)
            p.add_argument("--min-z", type=float, default=1.0,
                           help="a fade must beat chalk by this many paired standard errors")
            p.add_argument("--restarts", type=int, default=3)
            p.add_argument("--close-call", type=float, default=0.0015)
            p.add_argument("-v", "--verbose", action="store_true")
        if name == "season":
            p.add_argument("--sims", type=int, default=1500)
            p.add_argument("--fades", type=int, nargs="+", default=[0, 2, 3, 4, 5, 6])
    a = ap.parse_args(argv)
    {"lines": cmd_lines, "rates": cmd_rates, "sheet": cmd_sheet, "backtest": cmd_backtest, "close": cmd_close, "season": cmd_season}[a.cmd](a)


if __name__ == "__main__":
    main()

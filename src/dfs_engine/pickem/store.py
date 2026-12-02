"""File layout and loaders. Everything lives under pickem/ at the repo root.

pickem/pool.json                       pool rules and prize values
pickem/data/<season>/ownership.csv     one row per past game: wk,fav,dog,p,own,sp,rd,moved
pickem/data/<season>/standings.csv     Rhye, 14th, leader after each week
pickem/data/<season>/records.csv       team W-L-T entering each week
pickem/data/<season>/boards/weekN.csv  the week's games (lines, locks, results, pick rates)
pickem/data/<season>/nfelo/*.csv       nfelo exports; the newest file is used
pickem/data/<season>/sheets/weekN.*    generated pick sheets
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from dfs_engine.pickem import odds

ROOT = Path(__file__).resolve().parents[3] / "pickem"

BOARD_COLUMNS = ["kickoff", "fav", "dog", "fav_ml", "dog_ml", "fav_site", "injury", "ou",
                 "result", "my_pick", "own_actual", "moved", "notes"]


def pool(root: Path = ROOT) -> dict:
    return json.loads((root / "pool.json").read_text())


def season_dir(season: int, root: Path = ROOT) -> Path:
    return root / "data" / str(season)


def board_path(season: int, week: int, root: Path = ROOT) -> Path:
    return season_dir(season, root) / "boards" / f"week{week}.csv"


def load_board(season: int, week: int, root: Path = ROOT) -> pd.DataFrame:
    b = pd.read_csv(board_path(season, week, root), dtype={"result": str, "my_pick": str, "notes": str})
    for c in BOARD_COLUMNS:
        if c not in b:
            b[c] = np.nan
    b["kickoff"] = pd.to_datetime(b["kickoff"])
    b["injury"] = b["injury"].fillna(0).astype(int)
    b["fav_site"] = b["fav_site"].fillna("N").str.upper()
    # The "fav" column must be the Vegas favorite. Swap if a line flipped.
    flip = b.fav_ml.astype(float) > b.dog_ml.astype(float)
    if flip.any():
        b.loc[flip, ["fav", "dog"]] = b.loc[flip, ["dog", "fav"]].to_numpy()
        b.loc[flip, ["fav_ml", "dog_ml"]] = b.loc[flip, ["dog_ml", "fav_ml"]].to_numpy()
        b.loc[flip, "fav_site"] = b.loc[flip, "fav_site"].map({"H": "A", "A": "H", "N": "N"})
        b.loc[flip, "own_actual"] = 1 - b.loc[flip, "own_actual"]
    for c in ("result", "my_pick"):
        b[c] = b[c].fillna("").str.strip().str.upper()
    return b


def load_ownership(season: int, root: Path = ROOT) -> pd.DataFrame:
    return pd.read_csv(season_dir(season, root) / "ownership.csv")


def load_nfelo(season: int, root: Path = ROOT) -> dict[str, float] | None:
    files = sorted((season_dir(season, root) / "nfelo").glob("*.csv"))
    if not files:
        return None
    e = pd.read_csv(files[-1]).set_index("Team")["nfelo"].to_dict()
    if "OAK" in e:                    # nfelo still calls the Raiders OAK
        e.setdefault("LV", e["OAK"])
    return e


def load_records(season: int, week: int, root: Path = ROOT) -> dict[str, tuple[int, int, int]]:
    """Records entering `week`. If that week is missing, roll forward from the latest
    stored week using the result column of each board in between."""
    r = pd.read_csv(season_dir(season, root) / "records.csv")
    have = r[r.week <= week]
    if have.empty:
        return {}
    base_wk = int(have.week.max())
    rec = {t.team: [int(t.w), int(t.l), int(t.t)] for t in have[have.week == base_wk].itertuples()}
    for wk in range(base_wk, week):
        b = load_board(season, wk, root)
        for g in b.itertuples():
            res = g.result
            if res not in ("FAV", "DOG", "TIE"):
                raise ValueError(f"Week {wk} {g.fav}-{g.dog}: result missing; fill the board first")
            for team in (g.fav, g.dog):
                rec.setdefault(team, [0, 0, 0])
            if res == "TIE":
                rec[g.fav][2] += 1; rec[g.dog][2] += 1
            else:
                win, lose = (g.fav, g.dog) if res == "FAV" else (g.dog, g.fav)
                rec[win][0] += 1; rec[lose][1] += 1
    return {k: tuple(v) for k, v in rec.items()}


def win_pct(rec: tuple[int, int, int]) -> float:
    w, l, t = rec
    return (w + 0.5 * t) / max(w + l + t, 1)


def field_lines(season: int, week: int, root: Path = ROOT) -> dict[frozenset, tuple[str, float]]:
    """The line the pool picks off: the week's FIRST pull in line_history.csv (midweek).
    Backtest, Weeks 6-12: projecting pick rates from the midweek line misses by 6.3 pts,
    from the kickoff line 7.7, from the opener 8.9. Returns {teams: (favorite, p_fav)}."""
    hp = season_dir(season, root) / "line_history.csv"
    if not hp.exists():
        return {}
    h = pd.read_csv(hp)
    h = h[h.week == week].sort_values("fetched")
    out = {}
    for r in h.itertuples():
        key = frozenset((r.fav, r.dog))
        if key not in out and pd.notna(r.fav_ml) and pd.notna(r.dog_ml):
            out[key] = (r.fav, odds.devig(r.fav_ml, r.dog_ml))
    return out


def build_board(board: pd.DataFrame, records: dict, nfelo: dict | None, model,
                field: dict | None = None) -> pd.DataFrame:
    """Adds p_vegas (latest line), p_field (midweek line the pool picks off), p_nfelo,
    p (true win prob for the sim), rd, own_proj, own (all relative to the CURRENT favorite)."""
    g = board.copy()
    g["p_vegas"] = [odds.devig(a, b) for a, b in zip(g.fav_ml, g.dog_ml)]
    pf = []
    for f, d, pv in zip(g.fav, g.dog, g.p_vegas):
        fav0, p0 = (field or {}).get(frozenset((f, d)), (f, pv))
        pf.append(p0 if fav0 == f else 1 - p0)
    g["p_field"] = pf
    if nfelo:
        g["p_nfelo"] = [odds.nfelo_prob(nfelo[f], nfelo[d], s) for f, d, s in zip(g.fav, g.dog, g.fav_site)]
    else:
        g["p_nfelo"] = np.nan
    g["p"] = [odds.blend(pv, pn, bool(inj)) for pv, pn, inj in zip(g.p_vegas, g.p_nfelo, g.injury)]
    g["rd"] = [win_pct(records.get(f, (0, 0, 0))) - win_pct(records.get(d, (0, 0, 0))) for f, d in zip(g.fav, g.dog)]
    g["sp"] = [round(odds.implied_spread(p), 1) for p in g.p_vegas]
    # The pool picks off the midweek line. The model is fit on share-on-favorite, so project
    # from the midweek favorite's view, then express it relative to the current favorite.
    fav_now = np.asarray(g.p_field) >= 0.5
    pf_fav = np.where(fav_now, g.p_field, 1 - np.asarray(g.p_field))
    rd_fav = np.where(fav_now, g.rd, -np.asarray(g.rd))
    own_mid = model.predict(pf_fav, rd_fav)
    g["own_proj"] = np.where(fav_now, own_mid, 1 - own_mid)
    g["own"] = g.own_actual.where(g.own_actual.notna(), g.own_proj).astype(float)
    return g

"""Pull the week's games from ESPN's public scoreboard API (no key).

ESPN's odds block carries DraftKings moneylines ("close" = current pre-game price,
"open" = opener), the total, kickoff, neutral-site flag, current team records and,
once played, the final score. One call per week:

    https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week=N&dates=YYYY

Every pull is also appended to data/<season>/line_history.csv so line moves
(the `moved` feature for the ownership model) can be measured later.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from dfs_engine.pickem import odds, store

URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype={st}&week={wk}&dates={yr}"
ESPN_TO_CODE = {"WSH": "WAS", "LA": "LAR", "OAK": "LV"}
ET = ZoneInfo("America/New_York")
MANUAL = ["injury", "my_pick", "own_actual", "moved", "notes"]


def _code(abbr: str) -> str:
    return ESPN_TO_CODE.get(abbr, abbr)


def _ml(x) -> float:
    if not x:
        return np.nan
    x = str(x).strip().upper()
    if x in ("EVEN", "EV", "PK"):
        return 100.0
    try:
        return float(x.replace("+", ""))
    except ValueError:
        return np.nan


def get_json(season: int, week: int, seasontype: int = 2) -> dict:
    req = urllib.request.Request(URL.format(st=seasontype, wk=week, yr=season),
                                 headers={"User-Agent": "pickem-model/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def parse(data: dict) -> pd.DataFrame:
    rows = []
    for e in data.get("events", []):
        c = e["competitions"][0]
        side = {t["homeAway"]: t for t in c["competitors"]}
        h, a = side["home"], side["away"]
        o = (c.get("odds") or [{}])[0]
        ml = o.get("moneyline") or {}
        price = lambda s, k: _ml(((ml.get(s) or {}).get(k) or {}).get("odds"))
        rec = lambda t: next((r["summary"] for r in t.get("records", []) if r.get("type") in ("total", None)), "")
        status = c["status"]["type"]
        final = status.get("completed", False)
        rows.append(dict(
            kickoff=datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(ET).strftime("%Y-%m-%d %H:%M"),
            home=_code(h["team"]["abbreviation"]), away=_code(a["team"]["abbreviation"]),
            home_ml=price("home", "close"), away_ml=price("away", "close"),
            home_ml_open=price("home", "open"), away_ml_open=price("away", "open"),
            ou=o.get("overUnder"), book=(o.get("provider") or {}).get("name", ""),
            neutral=bool(c.get("neutralSite")), state=status.get("state", ""), final=final,
            home_score=float(h.get("score") or 0), away_score=float(a.get("score") or 0),
            home_rec=rec(h), away_rec=rec(a)))
    return pd.DataFrame(rows)


def _rec_tuple(s: str):
    parts = [int(x) for x in s.split("-")] if s else []
    return tuple((parts + [0, 0, 0])[:3]) if parts else None


def update_board(season: int, week: int, data: dict | None = None, root=store.ROOT) -> tuple[pd.DataFrame, list[str]]:
    """Write/refresh boards/week{N}.csv from ESPN. Keeps manual columns. Returns (board, change notes)."""
    espn = parse(data if data is not None else get_json(season, week))
    if espn.empty:
        raise SystemExit(f"ESPN has no games for {season} week {week}")
    path = store.board_path(season, week, root)
    old = pd.read_csv(path, dtype=str).fillna("") if path.exists() else pd.DataFrame()
    keep = {}
    if not old.empty:
        for r in old.to_dict("records"):
            keep[frozenset((r["fav"], r["dog"]))] = r

    rows, notes, hist = [], [], []
    for g in espn.itertuples():
        prev = keep.get(frozenset((g.home, g.away)), {})
        locked_ml = g.state != "pre" and prev.get("fav_ml")         # never overwrite the pre-lock price
        if locked_ml:
            fav, dog = prev["fav"], prev["dog"]
            fav_ml, dog_ml, site = float(prev["fav_ml"]), float(prev["dog_ml"]), prev["fav_site"]
        else:
            hm, am = g.home_ml, g.away_ml
            if np.isnan(hm) or np.isnan(am):
                if prev:
                    notes.append(f"{g.away}@{g.home}: no ESPN moneyline, kept the old one")
                    fav, dog, fav_ml, dog_ml, site = prev["fav"], prev["dog"], float(prev["fav_ml"]), float(prev["dog_ml"]), prev["fav_site"]
                else:
                    notes.append(f"{g.away}@{g.home}: no moneyline posted yet, fill fav_ml/dog_ml by hand")
                    fav, dog, fav_ml, dog_ml, site = g.home, g.away, np.nan, np.nan, "H"
            else:
                home_fav = odds.devig(hm, am) >= 0.5
                fav, dog = (g.home, g.away) if home_fav else (g.away, g.home)
                fav_ml, dog_ml = (hm, am) if home_fav else (am, hm)
                site = "N" if g.neutral else ("H" if home_fav else "A")
                hist.append(dict(fetched=datetime.now(ET).strftime("%Y-%m-%d %H:%M"), week=week, fav=fav, dog=dog,
                                 fav_ml=fav_ml, dog_ml=dog_ml, ou=g.ou, book=g.book))
                if prev.get("fav_ml"):
                    p_old = odds.devig(float(prev["fav_ml"]), float(prev["dog_ml"]))
                    p_old = p_old if prev["fav"] == fav else 1 - p_old
                    p_new = odds.devig(fav_ml, dog_ml)
                    if prev["fav"] != fav:
                        notes.append(f"FAVORITE FLIPPED: {fav} now over {dog} ({p_new*100:.0f}%)")
                    elif abs(p_new - p_old) >= 0.03:
                        notes.append(f"{fav} {p_old*100:.0f}% -> {p_new*100:.0f}% vs {dog}")
        result = ""
        if g.final:
            fs, ds = (g.home_score, g.away_score) if fav == g.home else (g.away_score, g.home_score)
            result = "FAV" if fs > ds else "DOG" if ds > fs else "TIE"
        row = dict(kickoff=g.kickoff, fav=fav, dog=dog, fav_ml=fav_ml, dog_ml=dog_ml, fav_site=site,
                   ou=g.ou if g.ou is not None else prev.get("ou", ""), result=result or prev.get("result", ""))
        for c in MANUAL:
            row[c] = prev.get(c, "")
        if row["injury"] == "":
            row["injury"] = 0
        rows.append(row)

    b = pd.DataFrame(rows)[["kickoff", "fav", "dog", "fav_ml", "dog_ml", "fav_site", "injury", "ou",
                            "result", "my_pick", "own_actual", "moved", "notes"]].sort_values("kickoff")
    for c in ("fav_ml", "dog_ml"):
        b[c] = b[c].map(lambda v: "" if pd.isna(v) else int(v))
    path.parent.mkdir(parents=True, exist_ok=True)
    b.to_csv(path, index=False)

    if hist:
        hp = store.season_dir(season, root) / "line_history.csv"
        h = pd.DataFrame(hist)
        h.to_csv(hp, mode="a", header=not hp.exists(), index=False)

    # Records entering the week, straight from ESPN, for games not yet played.
    rp = store.season_dir(season, root) / "records.csv"
    recs = pd.read_csv(rp) if rp.exists() else pd.DataFrame(columns=["week", "team", "w", "l", "t"])
    have = set(recs.loc[recs.week == week, "team"])
    add = []
    for g in espn[espn.state == "pre"].itertuples():
        for team, s in ((g.home, g.home_rec), (g.away, g.away_rec)):
            t = _rec_tuple(s)
            if t and team not in have:
                add.append(dict(week=week, team=team, w=t[0], l=t[1], t=t[2]))
    if add:
        pd.concat([recs, pd.DataFrame(add)], ignore_index=True).sort_values(["week", "team"]).to_csv(rp, index=False)
        notes.append(f"records for {len(add)} teams entering week {week} saved from ESPN")
    return b, notes

import numpy as np
import pandas as pd

from dfs_engine.pickem import odds, ownership, store, weekly


def test_devig_and_blend():
    p = odds.devig(-133, 113)
    assert 0.54 < p < 0.56
    assert odds.blend(0.60, 0.40, False) == 0.60          # not a coin flip: Vegas only
    assert odds.blend(0.52, 0.40, True) == 0.52           # injury-driven: Vegas only
    assert abs(odds.blend(0.52, 0.40, False) - 0.49) < 1e-9
    assert odds.nfelo_prob(1500, 1500, "H") > 0.5 > odds.nfelo_prob(1500, 1500, "A")


def test_ownership_fit_matches_shipped_model():
    df = store.load_ownership(2026)
    m = ownership.fit(df[df.wk <= 12])
    assert np.allclose(m.coef, [-0.674, 6.657, -2.557, 1.227], atol=0.01)
    own = m.predict([0.55, 0.75, 0.90], [0, 0, 0])
    assert own[0] < own[1] <= ownership.CAP


def test_optimizer_respects_locks_and_results():
    p = np.array([0.7] * 6); own = np.array([0.9] * 6)
    locked = np.array([0.0, np.nan, np.nan, np.nan, np.nan, np.nan])     # game 0 locked on the dog
    result = np.array([1.0, np.nan, np.nan, np.nan, np.nan, np.nan])     # ...and the favorite won
    fs = weekly.simulate_field(p, own, 50, sims=4000, result_known=result, seed=1)
    assert fs.results[:, 0].all()
    plan = weekly.optimize(fs, locked)
    assert plan.picks[0] == False


def test_no_fades_when_field_is_split():
    # Field already 50/50 on every game: fading the favorite buys no leverage.
    p = np.array([0.75] * 8); own = np.array([0.5] * 8)
    fs = weekly.simulate_field(p, own, 60, sims=6000, own_sd=0.0, seed=2)
    plan = weekly.optimize(fs, min_z=2.0)
    assert plan.picks.all()


def test_week13_board_builds():
    m = ownership.fit(store.load_ownership(2026))
    g = store.build_board(store.load_board(2026, 13), store.load_records(2026, 13), store.load_nfelo(2026), m)
    assert len(g) == 14 and g.p_vegas.between(0.5, 1).all() and g.own.between(0, 1).all()


def _espn_event(date, home, away, hml, aml, ou=44.5, final=False, hs=0, as_=0):
    team = lambda ab, ha, s, rec: {"homeAway": ha, "team": {"abbreviation": ab}, "score": str(s),
                                    "records": [{"type": "total", "summary": rec}]}
    return {"date": date, "competitions": [{
        "competitors": [team(home, "home", hs, "5-5"), team(away, "away", as_, "6-4-1")],
        "status": {"type": {"state": "post" if final else "pre", "completed": final}},
        "neutralSite": False,
        "odds": [{"provider": {"name": "DraftKings"}, "overUnder": ou,
                  "moneyline": {"home": {"close": {"odds": hml}}, "away": {"close": {"odds": aml}}}}]}]}


def test_espn_board_pull(tmp_path):
    import json, shutil
    from dfs_engine.pickem import fetch
    root = tmp_path / "pickem"
    (root / "data" / "2026").mkdir(parents=True)
    data = {"events": [_espn_event("2026-12-04T01:15Z", "LAR", "KC", "+109", "-129"),
                       _espn_event("2026-12-07T18:00Z", "TEN", "WSH", "-150", "+130")]}
    b, notes = fetch.update_board(2026, 13, data, root=root)
    assert list(b.fav) == ["KC", "TEN"] and list(b.fav_site) == ["A", "H"]
    assert b.kickoff.iloc[0] == "2026-12-03 20:15"                    # UTC -> ET
    recs = pd.read_csv(root / "data" / "2026" / "records.csv")
    assert set(recs.team) == {"LAR", "KC", "TEN", "WAS"}
    # line moves keep manual columns; a finished game gets its result and keeps the pre-lock price
    bd = pd.read_csv(root / "data" / "2026" / "boards" / "week13.csv", dtype=str)
    bd.loc[0, "notes"] = "keep me"; bd.to_csv(root / "data" / "2026" / "boards" / "week13.csv", index=False)
    data["events"][0] = _espn_event("2026-12-04T01:15Z", "LAR", "KC", None, None, final=True, hs=20, as_=24)
    b, _ = fetch.update_board(2026, 13, data, root=root)
    r = b.iloc[0]
    assert r.result == "FAV" and r.notes == "keep me" and int(r.fav_ml) == -129


def test_parse_rates():
    from dfs_engine.pickem.__main__ import parse_rates
    r = parse_rates("LAR 56, DET 56 (CHI 44), Rams: 61%, Niners 75, foo 12, BUF .72")
    assert r["DET"] == 0.56 and r["CHI"] == 0.44 and r["LAR"] == 0.61 and r["SF"] == 0.75 and r["BUF"] == 0.72
    assert "FOO" not in r


def test_ownership_uses_midweek_line_even_after_flip():
    m = ownership.fit(store.load_ownership(2026))
    b = pd.DataFrame(dict(fav=["KC"], dog=["LAR"], fav_ml=[-129], dog_ml=[109], fav_site=["A"],
                          injury=[0], own_actual=[np.nan]))
    rec = {"KC": (8, 3, 0), "LAR": (7, 4, 0)}
    same = store.build_board(b, rec, None, m, {frozenset(("KC", "LAR")): ("KC", 0.70)})
    assert same.own_proj[0] > store.build_board(b, rec, None, m).own_proj[0]     # pool saw KC at 70%
    flipped = store.build_board(b, rec, None, m, {frozenset(("KC", "LAR")): ("LAR", 0.60)})
    assert flipped.p_field[0] < 0.5 and flipped.own_proj[0] < 0.5               # pool picked LAR midweek

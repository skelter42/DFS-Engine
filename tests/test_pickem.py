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

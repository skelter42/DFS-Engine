"""Season objective: $slot_value * P(top 14) + $weekly_prize * E[weekly wins] over the
remaining weeks, for a fixed number of fades per week.

Use this when we are within striking distance of 14th (roughly 3 games or less);
otherwise the weekly optimizer is the whole decision. Future weeks are synthetic
(~15 games, p ~ U(.51,.90), ownership from the model). Fades in future weeks use the
quick leverage heuristic (1-p)*own - 0.5*(2p-1) because running the full optimizer
inside every simulated week is too slow and the ranking agrees in practice.
The season tiebreaker (cumulative O/U miss) is ignored: tied ranks are split at random.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from dfs_engine.pickem.ownership import CAP, inv_logit, logit


def lev_score(p, own):
    p = np.asarray(p, float); own = np.asarray(own, float)
    return np.where(own > 0.5, (1 - p) * own - 0.5 * (2 * p - 1), -9.0)


def make_field(st: dict, rng) -> np.ndarray:
    """Season wins for every entrant, index 0 = us, built around the real standings."""
    me, t14, lead, rank, N = st["me_w"], st["t14_w"], st["lead_w"], st["my_rank"], st["entrants"]
    between = max(rank - 1 - 14, 0)
    below = max(N - rank, 0)
    s = [me, lead, t14] + list(rng.integers(t14, lead + 1, 12)) + list(rng.integers(me, t14 + 1, between)) \
        + list(me - np.abs(np.round(rng.normal(2, 3, below))))
    return np.array(s[:N], float)


def simulate(g: pd.DataFrame, model, st: dict, weeks_left: int, n_fades: int, pool: dict,
             sims=2000, chalk_sd=0.6, leader_corr=0.0, seed=0) -> dict:
    rng = np.random.default_rng(seed + n_fades)
    N = st["entrants"]
    P, OWN = g.p.to_numpy(), g.own.to_numpy()
    top, wk_wins = 0, 0.0
    for _ in range(sims):
        s = make_field(st, rng); N = len(s)
        z = (s - s.mean()) / (s.std() + 1e-9)
        chalk = leader_corr * z + rng.normal(0, chalk_sd, N)
        for w in range(weeks_left):
            if w == 0:
                p, own = P, OWN
            else:
                p = rng.uniform(0.51, 0.90, 15)
                own = model.predict(p, rng.normal(0.12, 0.35, 15))
            own_t = np.clip(inv_logit(logit(np.clip(own, .01, .99)) + rng.normal(0, model.resid_sd, len(p))), .01, CAP)
            res = rng.random(len(p)) < p
            picks = rng.random((N, len(p))) < inv_logit(logit(own_t)[None, :] + chalk[:, None])
            picks[0] = p >= 0.5
            for j in np.argsort(-lev_score(p, own))[:n_fades]:
                picks[0, j] = ~picks[0, j]
            ws = (picks == res[None, :]).sum(1).astype(float)
            if ws[0] == ws.max():
                wk_wins += 1 / (ws == ws.max()).sum()
            s += ws
        rank = (s > s[0]).sum() + 1 + rng.random() * ((s == s[0]).sum() - 1)
        top += rank <= pool["playoff_spots"]
    pt, ew = top / sims, wk_wins / sims
    return dict(fades=n_fades, top14_pct=round(100 * pt, 2), exp_weekly_wins=round(ew, 3),
                ev=round(pool["playoff_slot_value"] * pt + pool["weekly_prize"] * ew, 1))

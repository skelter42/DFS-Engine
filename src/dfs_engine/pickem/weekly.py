"""Weekly-prize optimizer.

Objective: P(our entry has the most correct picks this week), ties split evenly
(the MNF-total tiebreaker is treated as a coin flip among the tied entries).

Method (common random numbers, so every candidate sheet is scored on the same worlds):
  1. Draw S worlds. In each: game results from p; each game's true field ownership
     = projected ownership + logit-scale miss drawn from the model's walk-forward error;
     every opponent's picks = inv_logit(logit(own) + chalkiness_i), chalkiness_i ~ N(0, chalk_sd).
  2. Keep, per world, the best opponent score M and how many opponents hit it (K).
     Neither depends on our picks.
  3. Our sheet x wins world s with value 1[ours > M] + 1[ours == M]/(K+1).
  4. Search: start from the higher-probability side of every game, then flip one game
     at a time (best flip first) while the paired gain beats `min_z` standard errors,
     then try 1-for-1 swaps. Locked games keep their pick; finished games keep their result.

This replaces the old fade score (1-p)*own - 0.5*(2p-1): it ranks games the same way
in easy cases but it cannot say how many fades to take, ignores that fades stack
(two fades only pay if both hit), and ignores ownership uncertainty.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from dfs_engine.pickem.ownership import inv_logit, logit


@dataclass
class FieldSim:
    results: np.ndarray      # S x G bool, True = favorite won
    best: np.ndarray         # S, best opponent score
    n_best: np.ndarray       # S, opponents tied at best
    p: np.ndarray
    own: np.ndarray


def simulate_field(p, own, n_opp, sims=30000, chalk_sd=0.6, own_sd=0.6, own_known=None,
                   result_known=None, seed=0, chunk=2000) -> FieldSim:
    """own_known: bool mask, actual pick rate known (no ownership noise).
    result_known: array with 1 (fav won), 0 (dog won), nan (not played)."""
    rng = np.random.default_rng(seed)
    p = np.asarray(p, float); own = np.clip(np.asarray(own, float), 0.01, 0.99); G = len(p)
    own_known = np.zeros(G, bool) if own_known is None else np.asarray(own_known, bool)
    res = rng.random((sims, G)) < p
    if result_known is not None:
        rk = np.asarray(result_known, float)
        done = ~np.isnan(rk)
        res[:, done] = rk[done].astype(bool)
    noise = rng.normal(0, own_sd, (sims, G)) * ~own_known
    own_l = logit(own)[None, :] + noise                                   # S x G
    best = np.empty(sims, np.int16); n_best = np.empty(sims, np.int16)
    for s0 in range(0, sims, chunk):
        s1 = min(s0 + chunk, sims); n = s1 - s0
        chalk = rng.normal(0, chalk_sd, (n, n_opp))
        prob = inv_logit(own_l[s0:s1, None, :] + chalk[:, :, None])      # n x opp x G
        picks = rng.random(prob.shape) < prob
        score = (picks == res[s0:s1, None, :]).sum(2)
        m = score.max(1)
        best[s0:s1] = m
        n_best[s0:s1] = (score == m[:, None]).sum(1)
    return FieldSim(res, best, n_best, p, own)


def win_value(fs: FieldSim, my_score: np.ndarray) -> np.ndarray:
    return (my_score > fs.best) + (my_score == fs.best) / (fs.n_best + 1.0)


def score_of(fs: FieldSim, x: np.ndarray) -> np.ndarray:
    return (fs.results == x[None, :]).sum(1)


def p_win(fs: FieldSim, x) -> float:
    return float(win_value(fs, score_of(fs, np.asarray(x, bool))).mean())


@dataclass
class Plan:
    picks: np.ndarray                     # bool per game, True = favorite
    p_win: float
    chalk_p_win: float
    path: list = field(default_factory=list)   # (n_fades, p_win, game index flipped)


def optimize(fs: FieldSim, locked_pick=None, min_z=1.0, max_flips=None) -> Plan:
    """locked_pick: array of 1/0/nan (nan = still editable)."""
    G = fs.results.shape[1]
    base = fs.p >= 0.5                                     # higher-probability side
    free = np.ones(G, bool)
    if locked_pick is not None:
        lp = np.asarray(locked_pick, float)
        fixed = ~np.isnan(lp)
        base[fixed] = lp[fixed].astype(bool); free &= ~fixed
    x = base.copy()
    cur = win_value(fs, score_of(fs, x))
    chalk = float(cur.mean())
    path = [(0, chalk, None)]
    max_flips = G if max_flips is None else max_flips
    S = len(cur)

    def gains(x, cur, my):
        out = {}
        for j in np.flatnonzero(free):
            d = np.where(fs.results[:, j] == x[j], -1, 1)
            new = win_value(fs, my + d)
            diff = new - cur
            out[j] = (diff.mean(), diff.std(ddof=1) / np.sqrt(S), new)
        return out

    # forward: always record the best next flip (for the fade-count curve), keep it only if it helps
    chosen = x.copy(); chosen_val = cur; my = score_of(fs, x); stopped = False
    for k in range(1, max_flips + 1):
        cand = {j: v for j, v in gains(x, cur, my).items() if x[j] == base[j]}
        if not cand:
            break
        j, (g, se, new) = max(cand.items(), key=lambda kv: kv[1][0])
        x = x.copy(); x[j] = ~x[j]; my = score_of(fs, x); cur = new
        path.append((k, float(cur.mean()), int(j)))
        if not stopped and g > min_z * se:
            chosen, chosen_val = x.copy(), cur
        else:
            stopped = True
        if k >= 8 and path[-1][1] < path[0][1]:
            break

    # refine: 1-for-1 swaps and single flips on the chosen sheet
    x, cur = chosen.copy(), chosen_val
    improved = True
    while improved:
        improved = False
        my = score_of(fs, x)
        for j, (g, se, new) in sorted(gains(x, cur, my).items(), key=lambda kv: -kv[1][0]):
            if g > min_z * se:
                x = x.copy(); x[j] = ~x[j]; cur = new; improved = True; break
        if improved:
            continue
        flipped = [j for j in np.flatnonzero(free) if x[j] != base[j]]
        kept = [j for j in np.flatnonzero(free) if x[j] == base[j]]
        for a in flipped:
            for b in kept:
                y = x.copy(); y[a] = ~y[a]; y[b] = ~y[b]
                new = win_value(fs, score_of(fs, y)); diff = new - cur
                if diff.mean() > min_z * diff.std(ddof=1) / np.sqrt(S):
                    x, cur, improved = y, new, True; break
            if improved:
                break
    return Plan(x, float(cur.mean()), chalk, path)


def marginal_table(fs: FieldSim, x: np.ndarray) -> np.ndarray:
    """P(win) change from flipping each game alone, given sheet x."""
    my = score_of(fs, x); cur = win_value(fs, my).mean()
    out = np.empty(len(x))
    for j in range(len(x)):
        d = np.where(fs.results[:, j] == x[j], -1, 1)
        out[j] = win_value(fs, my + d).mean() - cur
    return out


def robustness(g: pd.DataFrame, x: np.ndarray, n_opp: int, sims: int, own_sd: float,
               seed: int, own_known, result_known) -> pd.DataFrame:
    """Same sheet vs. all-chalk under different field assumptions."""
    rows = []
    for name, csd, osd in [("tight field", 0.35, own_sd), ("base", 0.6, own_sd), ("loose field", 0.9, own_sd),
                           ("ownership exact", 0.6, 0.0), ("ownership 1.5x noisier", 0.6, own_sd * 1.5)]:
        fs = simulate_field(g.p, g.own, n_opp, sims, csd, osd, own_known, result_known, seed + 7)
        rows.append(dict(scenario=name, sheet=p_win(fs, x), chalk=p_win(fs, g.p.to_numpy() >= 0.5)))
    return pd.DataFrame(rows)

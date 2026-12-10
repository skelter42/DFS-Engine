"""Field ownership model: share of the pool on the Vegas favorite.

    own = CAP * inv_logit(a + b*z + c*z^2 + d*rd),   z = logit(min(p, PCAP))

Fit by weighted least squares on logit(own / CAP), recency half-life 3 weeks.
Walk-forward error (Weeks 6-12, 2026): MAE 6.3 pts, RMSE 9.0 pts, close games (p<.60)
MAE 10.3 pts. That error is not noise to ignore: the weekly simulation draws ownership
from it (see `residual_sd`). Linear, no-record, hinge, ridge, week-trend and
record x closeness variants were tested and none beat this out of sample by a margin
worth the extra parameter (see pickem/README.md).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

CAP = 0.97        # share among entrants who picked the game. Wk13: DEN 100%, TB 99%. Backtest W6-13:
                  # .95 under-projects big favorites (bias -1.4 pts); .97 is unbiased and best on close games
PCAP = 0.83       # the quadratic bends ownership down above ~.83
HALF_LIFE = 3.0   # weeks
MIN_SD = 0.35     # floor on logit-scale ownership noise used in the sim


def logit(p):
    p = np.asarray(p, float)
    return np.log(p / (1 - p))


def inv_logit(x):
    return 1.0 / (1.0 + np.exp(-np.asarray(x, float)))


def features(p, rd) -> np.ndarray:
    z = logit(np.minimum(np.asarray(p, float), PCAP))
    return np.column_stack([np.ones_like(z), z, z * z, np.asarray(rd, float)])


@dataclass
class OwnershipModel:
    coef: np.ndarray
    resid_sd: float      # logit-scale sd of walk-forward misses
    n: int
    through_week: int

    def predict(self, p, rd) -> np.ndarray:
        return CAP * inv_logit(features(p, rd) @ self.coef)


def _weights(wk: np.ndarray, half_life: float) -> np.ndarray:
    return 0.5 ** ((wk.max() - wk) / half_life)


def fit_coef(df: pd.DataFrame, half_life: float = HALF_LIFE) -> np.ndarray:
    sw = np.sqrt(_weights(df.wk.to_numpy(float), half_life))
    y = logit((df.own / CAP).clip(0.01, 0.99))
    X = features(df.p, df.rd)
    coef, *_ = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)
    return coef


def walk_forward(df: pd.DataFrame, first_test_week: int = 6) -> pd.DataFrame:
    """Fit on weeks < w, predict week w. Returns per-game predictions and misses."""
    out = []
    for w in sorted(df.wk.unique()):
        if w < first_test_week:
            continue
        train, test = df[df.wk < w], df[df.wk == w]
        if len(train) < 20 or test.empty:
            continue
        coef = fit_coef(train)
        pred = CAP * inv_logit(features(test.p, test.rd) @ coef)
        out.append(test.assign(pred=pred, miss=pred - test.own.to_numpy()))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def residual_sd(wf: pd.DataFrame) -> float:
    """Logit-scale sd of walk-forward misses, floored at MIN_SD."""
    if wf.empty:
        return 0.6
    r = logit(wf.own.clip(0.02, 0.98)) - logit(wf.pred.clip(0.02, 0.98))
    return float(max(np.sqrt(np.mean(r**2)), MIN_SD))


def fit(df: pd.DataFrame) -> OwnershipModel:
    df = df.dropna(subset=["p", "own", "rd"])
    wf = walk_forward(df)
    return OwnershipModel(fit_coef(df), residual_sd(wf), len(df), int(df.wk.max()))


def backtest_report(df: pd.DataFrame) -> str:
    wf = walk_forward(df.dropna(subset=["p", "own", "rd"]))
    if wf.empty:
        return "Not enough weeks to backtest."
    m = wf.miss
    close = wf[wf.p < 0.60].miss
    lines = [
        f"Walk-forward, weeks {int(wf.wk.min())}-{int(wf.wk.max())}, {len(wf)} games",
        f"  MAE {abs(m).mean()*100:.1f} pts | RMSE {np.sqrt((m**2).mean())*100:.1f} pts | bias {m.mean()*100:+.1f}",
        f"  close games (p<.60, n={len(close)}): MAE {abs(close).mean()*100:.1f} pts, bias {close.mean()*100:+.1f}",
        f"  logit-scale miss sd used by the sim: {residual_sd(wf):.2f}",
        "  per week MAE: " + ", ".join(f"W{int(w)} {abs(g.miss).mean()*100:.0f}" for w, g in wf.groupby("wk")),
    ]
    worst = wf.reindex(wf.miss.abs().sort_values(ascending=False).index).head(6)
    lines.append("  biggest misses: " + "; ".join(
        f"W{int(r.wk)} {r.fav} p={r.p:.2f} proj {r.pred*100:.0f} vs {r.own*100:.0f}" for r in worst.itertuples()))
    return "\n".join(lines)

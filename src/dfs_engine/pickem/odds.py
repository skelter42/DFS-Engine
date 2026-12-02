"""Win probabilities: moneyline de-vig, nfelo, and the agreed blend rule."""

from __future__ import annotations

import math
from statistics import NormalDist

NFELO_HFA = 48.0          # Elo points for the home team
NFL_MARGIN_SD = 13.86     # points; converts a win prob to an implied spread (display only)
BLEND_BELOW = 0.53        # nfelo only votes when the Vegas favorite is under this
BLEND_VEGAS_WEIGHT = 0.75


def implied(ml: float) -> float:
    """American moneyline -> implied probability (with vig)."""
    ml = float(ml)
    return -ml / (-ml + 100.0) if ml < 0 else 100.0 / (ml + 100.0)


def devig(fav_ml: float, dog_ml: float) -> float:
    """Proportional de-vig. Returns P(first team wins)."""
    a, b = implied(fav_ml), implied(dog_ml)
    return a / (a + b)


def nfelo_prob(elo_fav: float, elo_dog: float, fav_site: str) -> float:
    """fav_site: H (favorite at home), A (favorite away), N (neutral)."""
    hfa = {"H": NFELO_HFA, "A": -NFELO_HFA, "N": 0.0}[fav_site.upper()]
    return 1.0 / (1.0 + 10 ** (-(elo_fav - elo_dog + hfa) / 400.0))


def blend(p_vegas: float, p_nfelo: float | None, injury_driven: bool) -> float:
    """Vegas alone, except coin flips (<53%) whose line was not moved by injury news:
    75% Vegas / 25% nfelo. QB/injury moves must override the ratings model."""
    if p_nfelo is None or math.isnan(p_nfelo) or injury_driven or p_vegas >= BLEND_BELOW:
        return p_vegas
    return BLEND_VEGAS_WEIGHT * p_vegas + (1 - BLEND_VEGAS_WEIGHT) * p_nfelo


def implied_spread(p: float) -> float:
    return NFL_MARGIN_SD * NormalDist().inv_cdf(min(max(p, 1e-6), 1 - 1e-6))

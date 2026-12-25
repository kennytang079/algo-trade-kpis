"""Versioned pre-entry inputs for the IEF FOMC experiment."""

from decimal import Decimal


SHADOW_MEETING = "2027-01-27"
SHADOW_THRESHOLD_PP = Decimal("1.5")
FEATURE_VERSION = 1
MODEL_FEATURES = ("market_probability", "odds_change_pp")


def odds_inputs(current_mid, prior_mid):
    current, prior = Decimal(current_mid), Decimal(prior_mid)
    if not (current.is_finite() and prior.is_finite() and 0 <= current <= 1 and 0 <= prior <= 1):
        raise ValueError("FOMC odds features require two probabilities between zero and one")
    return dict(zip(MODEL_FEATURES, (current, (current - prior) * 100), strict=True))

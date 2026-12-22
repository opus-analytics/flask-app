"""Assessment score. Server-only: the client never sends or chooses a score.

Rating 0 = N/A and excluded from the mean. 1..5 map to 25, 50, 75, 85, 100.
score = mean(points) x experience factor(months), capped at 100, rounded to 2 decimals.
months = round(years x 12) (half up). No banding.
"""
from decimal import ROUND_HALF_UP, Decimal

RATING_POINTS = {1: 25, 2: 50, 3: 75, 4: 85, 5: 100}
MAX_SCORE = Decimal("100")
TWO_PLACES = Decimal("0.01")

# (exclusive upper bound in months, factor). First match wins; anything at or above the last bound is 0.65.
_FACTOR_BANDS = (
    (24, Decimal("0.5")),
    (36, Decimal("0.75")),
    (48, Decimal("0.9")),
    (72, Decimal("1.0")),
    (84, Decimal("0.95")),
    (96, Decimal("0.9")),
    (108, Decimal("0.8")),
    (120, Decimal("0.75")),
)
_FACTOR_ABOVE_LAST = Decimal("0.65")


def months_from_years(years) -> int:
    """round(years x 12), half up. Accepts int, float, str or Decimal; years are one-decimal values."""
    return int((Decimal(str(years)) * 12).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def experience_factor(months: int) -> Decimal:
    for bound, factor in _FACTOR_BANDS:
        if months < bound:
            return factor
    return _FACTOR_ABOVE_LAST


def compute_score(ratings, years) -> Decimal:
    """ratings: iterable of ints 0..5 (0 = N/A). Raises ValueError when no rating is above 0."""
    points = []
    for r in ratings:
        if isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= 5:
            raise ValueError("ratings must be integers from 0 to 5")
        if r > 0:
            points.append(RATING_POINTS[r])
    if not points:
        raise ValueError("At least one skill must be rated above N/A.")
    mean = Decimal(sum(points)) / Decimal(len(points))
    score = mean * experience_factor(months_from_years(years))
    return min(score, MAX_SCORE).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

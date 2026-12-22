"""Scoring formula: rating points, experience bands and the 100 cap. Pure; no DB."""
from decimal import Decimal

import pytest

from enable.scoring import compute_score, experience_factor, months_from_years


@pytest.mark.parametrize("rating,points", [(1, "25.00"), (2, "50.00"), (3, "75.00"), (4, "85.00"), (5, "100.00")])
def test_single_rating_maps_to_points(rating, points):
    # 4 years = 48 months -> factor 1.0, so the result is the bare rating points
    assert compute_score([rating], 4) == Decimal(points)


@pytest.mark.parametrize("months,factor", [
    (0, "0.5"), (23, "0.5"),
    (24, "0.75"), (35, "0.75"),
    (36, "0.9"), (47, "0.9"),
    (48, "1.0"), (71, "1.0"),
    (72, "0.95"), (83, "0.95"),
    (84, "0.9"), (95, "0.9"),
    (96, "0.8"), (107, "0.8"),
    (108, "0.75"), (119, "0.75"),
    (120, "0.65"), (600, "0.65"),
])
def test_experience_band_boundaries(months, factor):
    assert experience_factor(months) == Decimal(factor)


def test_months_is_round_years_times_twelve():
    assert months_from_years(1.9) == 23      # 22.8 -> 23
    assert months_from_years(2) == 24
    assert months_from_years(9.9) == 119     # 118.8 -> 119
    assert months_from_years(Decimal("0.0")) == 0


def test_mean_excludes_zero_ratings():
    # [5, 0, 1] -> mean of 100 and 25 = 62.5, 4 years -> factor 1.0
    assert compute_score([5, 0, 1], 4) == Decimal("62.50")


def test_combined_example_from_spec_bands():
    assert compute_score([3], 2) == Decimal("56.25")       # 75 x 0.75
    assert compute_score([5, 5], 5) == Decimal("100.00")   # 100 x 1.0 (60 months)
    assert compute_score([1, 0, 5], 10) == Decimal("40.63")  # 62.5 x 0.65, rounded half up


def test_result_is_two_decimal_places_and_uses_the_band_for_72_to_83_months():
    # mean of [100, 85, 75, 50, 25] = 67; 6 years = 72 months -> factor 0.95
    score = compute_score([5, 4, 3, 2, 1], 6)
    assert score == Decimal("63.65")
    assert score.as_tuple().exponent == -2


def test_all_na_is_rejected():
    with pytest.raises(ValueError):
        compute_score([0, 0], 3)


def test_out_of_range_and_non_int_ratings_are_rejected():
    for bad in ([6], [-1], [True], [2.0], ["3"]):
        with pytest.raises(ValueError):
            compute_score(bad, 3)

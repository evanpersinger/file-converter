"""Tests for cost_estimate.py, the cost range shown before a paid conversion."""

import pytest

from cost_estimate import COSTS, estimate
from llm_pdf_md import ANTHROPIC_MODELS, OPENAI_MODELS


@pytest.mark.parametrize("model", [*OPENAI_MODELS, *ANTHROPIC_MODELS])
def test_every_model_the_ui_offers_has_prices(model: str) -> None:
    """A model added to the menus without prices would fail its estimate instead of showing one."""
    assert model in COSTS


@pytest.mark.parametrize("model", list(COSTS))
@pytest.mark.parametrize("handwriting", [False, True])
def test_the_low_end_is_below_the_high_end(model: str, handwriting: bool) -> None:
    low, high = estimate(model, 10, handwriting)

    assert 0 < low < high


def test_one_typed_page_on_gpt_4o_matches_the_price_table() -> None:
    """900-1,500 input tokens at $2.50/M plus 300-1,500 output tokens at $10/M."""
    low, high = estimate("gpt-4o", 1)

    assert low == pytest.approx((900 * 2.50 + 300 * 10.00) / 1_000_000)
    assert high == pytest.approx((1_500 * 2.50 + 1_500 * 10.00) / 1_000_000)


def test_the_range_grows_with_the_page_count() -> None:
    one_low, one_high = estimate("claude-sonnet-5", 1)
    many_low, many_high = estimate("claude-sonnet-5", 40)

    assert many_low == pytest.approx(40 * one_low)
    assert many_high == pytest.approx(40 * one_high)


def test_a_handwritten_page_costs_claude_less_than_a_typed_one() -> None:
    """Claude gets a typed PDF's text as well as its page image, a photo is only the image."""
    haiku = "claude-haiku-4-5-20251001"

    assert estimate(haiku, 1, handwriting=True)[1] < estimate(haiku, 1)[1]


def test_a_model_without_prices_is_refused() -> None:
    with pytest.raises(ValueError, match="no prices"):
        estimate("gpt-9", 1)

"""Rough cost range for a paid OpenAI or Claude conversion, shown before it runs.

A range, not a number: what a page costs depends mostly on how much text the model writes
back, which can't be known until it has.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelCost:
    """One model's prices, and the tokens one page costs on each route, as (low, high)."""

    input_price: float  # USD per million input tokens
    output_price: float  # USD per million output tokens
    typed_input: tuple[int, int]  # a page of a typed PDF (llm_pdf_md)
    handwriting_input: tuple[int, int]  # a handwritten page or photo (llm_md)
    output: tuple[int, int]  # the Markdown written back, a sparse page to a dense one


# Prices checked 2026-12-04 against https://platform.claude.com/docs/en/about-claude/pricing
# and https://developers.openai.com/api/docs/pricing. Change them here when either changes.
#
# Page tokens, from the same providers' docs:
# - OpenAI bills a page image as 4-6 tiles: 85 + 170 per tile on gpt-4o, 2,833 + 5,667 per
#   tile on gpt-4o-mini (33x more, so mini is not the cheap option for pages), plus the prompt.
# - Claude reads a typed PDF as 1,500-3,000 text tokens plus at most 1,568 image tokens a
#   page, and a handwritten page as one image of about the same size.
# - Sonnet 5's newer tokenizer counts about 30% more tokens for the same text.
COSTS = {
    "gpt-4o": ModelCost(2.50, 10.00, (900, 1_500), (900, 1_300), (300, 1_500)),
    "gpt-4o-mini": ModelCost(0.15, 0.60, (25_700, 37_300), (25_700, 37_100), (300, 1_500)),
    "claude-haiku-4-5-20251001": ModelCost(
        1.00, 5.00, (2_500, 4_600), (1_200, 1_800), (300, 1_500)
    ),
    "claude-sonnet-5": ModelCost(2.00, 10.00, (3_000, 5_500), (1_200, 1_800), (400, 2_000)),
}


def estimate(model: str, pages: int, handwriting: bool = False) -> tuple[float, float]:
    """The low and high cost in USD of converting `pages` pages with `model`.

    Raises ValueError for a model with no prices here.
    """
    cost = COSTS.get(model)
    if cost is None:
        raise ValueError(f"no prices for model {model!r}")
    page_input = cost.handwriting_input if handwriting else cost.typed_input

    def total(input_tokens: int, output_tokens: int) -> float:
        per_page = input_tokens * cost.input_price + output_tokens * cost.output_price
        return pages * per_page / 1_000_000

    return total(page_input[0], cost.output[0]), total(page_input[1], cost.output[1])

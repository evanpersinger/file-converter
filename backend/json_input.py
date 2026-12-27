"""Read JSON for the CSV and TOON converters without silently losing values."""

import json
from pathlib import Path

from batch_convert import read_text


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    # json.loads keeps only the last of a repeated key, which would drop a value silently.
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("an object repeats a key, so one of its values would be lost")
    return data


def _reject_constant(name: str):
    # Python's json module accepts NaN and Infinity, and TOON would turn them into null.
    raise ValueError(f"{name} is not valid JSON")


def read_json(path: str | Path) -> tuple[object, str]:
    """Return the data and the original text so CSV can preserve how numbers were written."""
    text = read_text(path)
    data = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    return data, text

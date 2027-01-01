"""Read comma, semicolon and tab separated exports the same way in each converter."""

import csv
import io
from pathlib import Path

from batch_convert import read_text


def _delimiter(source: io.StringIO) -> str:
    """Prefer unquoted header commas, otherwise check up to ten nonblank records."""
    records = []
    beside_quote = set()
    counts = dict.fromkeys(",;\t", 0)
    quoted = False
    for line in source:
        if not quoted and line in ("\r", "\n", "\r\n"):
            continue
        for i, char in enumerate(line):
            if char == '"':
                # Doubled quotes flip twice. A quoted field can span several lines.
                quoted = not quoted
            elif not quoted and char in counts:
                counts[char] += 1
                if (i and line[i - 1] == '"') or line[i + 1:i + 2] == '"':
                    beside_quote.add(char)
        if not quoted:
            if not records and (counts[","] or not (counts[";"] or counts["\t"])):
                return ","
            records.append(counts)
            if len(records) == 11:
                break
            counts = dict.fromkeys(",;\t", 0)

    if len(records) < 2:
        return ","

    # A header can contain punctuation, even in a one-column file. Prefer the
    # separator that gives the same width below it, then one seen in uneven rows.
    # A separator next to a quoted field breaks ties between semicolons and tabs.
    header, *sample = records

    def score(sep: str) -> tuple[int, int, bool]:
        counts = [row[sep] for row in sample if row[sep]]
        if not header[sep] or not counts:
            return 0, 0, False
        return counts.count(header[sep]), len(counts), sep in beside_quote

    return max(header, key=score)  # comma wins ties, including no evidence in the data


def csv_source(path: str | Path) -> tuple[io.StringIO, str]:
    """Return the decoded input and its separator, keeping quoted newlines intact."""
    source = io.StringIO(read_text(path), newline="")
    separator = _delimiter(source)
    source.seek(0)
    return source, separator


def csv_reader(path: str | Path):
    source, separator = csv_source(path)
    return csv.reader(source, delimiter=separator)

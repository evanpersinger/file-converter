"""Convert Markdown in input/ (or one file passed as an argument) to PDF in output/ via pandoc + xelatex.

Falls back to a math-disabled render if xelatex chokes, so you still get a PDF.
"""

import os
import re
import sys
import tempfile
import traceback
from pathlib import Path
from shutil import which
from urllib.parse import unquote

import mistune

from batch_convert import INPUT_DIR, OUTPUT_DIR, read_text
from external_tool import ToolTimeout, run_tool
from find_files import find_files
from platform_tools import mono_font

# Config: pandoc reader extensions
# Full fidelity: math, pipe tables, raw HTML and raw LaTeX (for our injected \...)
PANDOC_FROM = "markdown+tex_math_dollars+pipe_tables+raw_html+raw_tex"
# Safe fallback: math + raw TeX OFF, so undefined commands render as literal text
# instead of aborting the whole document.
PANDOC_FROM_SAFE = (
    "markdown+pipe_tables+raw_html"
    "-tex_math_dollars-tex_math_single_backslash-raw_tex-latex_macros"
)

# Config: unicode -> LaTeX maps (reverse of pdf_md.py, so pdf->md->pdf round-trips)
SUPERSCRIPT_TO_LATEX = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5",
    "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "-",
    "⁼": "=", "⁽": "(", "⁾": ")", "ⁿ": "n", "ⁱ": "i", "ᵀ": "T",
    # the other modifier letters, so a run like ℝⁿˣᵐ keeps all of it (#111)
    "ᵃ": "a", "ᵇ": "b", "ᶜ": "c", "ᵈ": "d", "ᵉ": "e", "ᶠ": "f", "ᵍ": "g",
    "ʰ": "h", "ʲ": "j", "ᵏ": "k", "ˡ": "l", "ᵐ": "m", "ᵒ": "o", "ᵖ": "p",
    "ʳ": "r", "ˢ": "s", "ᵗ": "t", "ᵘ": "u", "ᵛ": "v", "ʷ": "w", "ˣ": "x",
    "ʸ": "y", "ᶻ": "z",
}
SUBSCRIPT_TO_LATEX = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4", "₅": "5",
    "₆": "6", "₇": "7", "₈": "8", "₉": "9", "₊": "+", "₋": "-",
    "₌": "=", "₍": "(", "₎": ")",
    "ₐ": "a", "ₑ": "e", "ₕ": "h", "ᵢ": "i", "ⱼ": "j", "ₖ": "k",
    "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₒ": "o", "ₚ": "p", "ᵣ": "r",
    "ₛ": "s", "ₜ": "t", "ᵤ": "u", "ᵥ": "v", "ₓ": "x",
}

# Greek letters that have a real LaTeX command (used both for standalone
# conversion and as the base of a sub/superscript, e.g. θ₀ -> $\theta_{0}$).
GREEK_TO_LATEX = {
    # lowercase
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\varepsilon", "ζ": r"\zeta", "η": r"\eta", "θ": r"\theta",
    "ι": r"\iota", "κ": r"\kappa", "λ": r"\lambda", "μ": r"\mu",
    "ν": r"\nu", "ξ": r"\xi", "π": r"\pi", "ρ": r"\rho",
    "σ": r"\sigma", "τ": r"\tau", "υ": r"\upsilon", "φ": r"\phi",
    "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega",
    # the lunate epsilon and the phi symbol, the other forms of ε and φ
    "ϵ": r"\epsilon", "ϕ": r"\phi",
    # uppercase (only those with a dedicated command; the rest look like Latin)
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda",
    "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma", "Φ": r"\Phi",
    "Ψ": r"\Psi", "Ω": r"\Omega",
}

# Operators / relations / arrows / set theory that don't render reliably as raw
# unicode under xelatex, so we wrap them in a LaTeX command inside math mode.
OPERATOR_TO_LATEX = {
    "∑": r"\sum", "∏": r"\prod", "∫": r"\int", "∮": r"\oint",
    "∂": r"\partial", "∇": r"\nabla", "∞": r"\infty",
    "∓": r"\mp", "×": r"\times", "÷": r"\div", "·": r"\cdot", "∗": r"\ast",
    "≠": r"\neq", "≡": r"\equiv", "∝": r"\propto", "∼": r"\sim",
    "∈": r"\in", "∉": r"\notin", "⊂": r"\subset", "⊆": r"\subseteq",
    "⊃": r"\supset", "⊇": r"\supseteq", "∪": r"\cup", "∩": r"\cap",
    "∅": r"\emptyset", "∀": r"\forall", "∃": r"\exists",
    "¬": r"\neg", "∧": r"\land", "∨": r"\lor",
    "→": r"\rightarrow", "←": r"\leftarrow", "⇒": r"\Rightarrow",
    "⇐": r"\Leftarrow", "↔": r"\leftrightarrow", "⇔": r"\Leftrightarrow",
    "↦": r"\mapsto", "∠": r"\angle", "⊥": r"\perp", "∥": r"\parallel",
    "⋈": r"\bowtie", "∴": r"\therefore", "∵": r"\because",
    "ℝ": r"\mathbb{R}", "ℕ": r"\mathbb{N}", "ℤ": r"\mathbb{Z}", "ℚ": r"\mathbb{Q}", "ℂ": r"\mathbb{C}",
    "⟨": r"\langle", "⟩": r"\rangle",
    "⊕": r"\oplus", "⊗": r"\otimes", "∘": r"\circ", "⊤": r"\top",
    "≅": r"\cong", "≃": r"\simeq", "≪": r"\ll", "≫": r"\gg",
    "′": r"\prime", "″": r"\dprime",
    "⌈": r"\lceil", "⌉": r"\rceil", "⌊": r"\lfloor", "⌋": r"\rfloor",
    "⋅": r"\cdot", "∖": r"\setminus", "∣": r"\mid", "∤": r"\nmid",
    "≢": r"\nequiv", "≺": r"\prec", "≻": r"\succ", "⊢": r"\vdash", "⊨": r"\models",
    "≦": r"\leqq", "≧": r"\geqq", "⩽": r"\leqslant", "⩾": r"\geqslant",
    "≲": r"\lesssim", "≳": r"\gtrsim", "≜": r"\triangleq",
    # no \coloneqq: it needs mathtools, and \mathop centers the colon on the equals sign
    "≝": r"\overset{\mathrm{def}}{=}", "≔": r"\mathrel{\mathop:}=",
    "⟶": r"\longrightarrow", "⟹": r"\Longrightarrow",
    "𝔼": r"\mathbb{E}", "ℙ": r"\mathbb{P}", "ℓ": r"\ell", "𝒩": r"\mathcal{N}", "⋯": r"\cdots",
    "ℒ": r"\mathcal{L}", "ℱ": r"\mathcal{F}", "ℋ": r"\mathcal{H}", "𝒟": r"\mathcal{D}",
    "𝕍": r"\mathbb{V}", "𝟙": r"\mathbb{1}",
}

# Everything we turn into a $\command$: greek + operators, in one pass.
SYMBOL_TO_LATEX = {**GREEK_TO_LATEX, **OPERATOR_TO_LATEX}

# These render better as unicode kept inside math mode than as a LaTeX command.
UNICODE_MATH_KEEP = ["≤", "≥", "±", "≈"]

# Letters with an accent drawn as a separate combining mark. A tilde is read only on a
# Greek letter or x, y, z (a median): on another Latin one it is mostly ordinary text (a decomposed ñ, ã or õ).
ACCENT_COMMANDS = {"\u0302": "hat", "\u0304": "bar", "\u0303": "tilde"}

# Precomposed letters that are really a letter plus one of those marks. The other
# circumflex letters (â ê î ô û) are left alone, they are ordinary French words.
PRECOMPOSED_ACCENTS = {
    "\u0177": "y\u0302", "\u0176": "Y\u0302",  # y and Y with a hat
    "\u0233": "y\u0304", "\u0232": "Y\u0304",  # y and Y with a bar
    "\u1ef9": "y\u0303", "\u1ef8": "Y\u0303",  # y and Y with a tilde
    "\u1fb1": "\u03b1\u0304",  # alpha with a bar
}

# Unicode math letters and symbols that have no table entry. The text font has no glyph for
# them but the math font does, so they are kept as typed and moved into math mode (#111).
# Letters: the math alphanumeric block (bold, italic, script, fraktur, blackboard), the
# letterlike script and Hebrew letters, and the Greek variants.
_MATH_LETTERS = "\U0001d400-\U0001d7ffℬℰℐℳℛℍℑℜℏℵℶℷϑςϖϱϰ"
# Symbols: arrows, math operators, misc math symbols, geometric shapes, vulgar fractions, ✓.
# The roots √ ∛ ∜ (U+221A-221C) are left out, _convert_sqrt needs them bare to find their
# argument, and so is the minus sign − (U+2212), which the text font already draws.
_MATH_SYMBOLS = (
    _MATH_LETTERS
    + "\u2190-\u21ff\u2200-\u2211\u2213-\u2219\u221d-\u22ff\u27c0-\u27ff\u2900-\u297f\u2a00-\u2aff"
    + "\u25a0-\u25ff\u2153-\u215e✓"
)
# Neither font has these, but the mono font does (Menlo, DejaVu Sans Mono), so they are drawn in it
MONO_SYMBOLS = "◻◼✔✗✘★☆‣"
_ROOT_INDEX = {"√": "", "∛": "[3]", "∜": "[4]"}

# Character classes reused across the script regexes.
_GREEK_CLASS = "α-ωΑ-Ωθεϵϕ"
_SCRIPT_BASE = r"A-Za-z0-9ℝℕℤℚℂ𝔼ℙℓ𝒩ℒℱℋ𝒟𝕍𝟙∑∏∫∮" + _MATH_LETTERS + _GREEK_CLASS + r"\)\]"
# A subscript run. There is no unicode subscript "." or ",", so one between subscript
# characters stays inside the run (t₀.₉₇₅,₁₀ -> t_{0.975,10}); a trailing one does not.
_SUB_CHARS = "".join(re.escape(c) for c in SUBSCRIPT_TO_LATEX)
_SUP_CHARS = "".join(re.escape(c) for c in SUPERSCRIPT_TO_LATEX)
_SUB_RUN = rf"[{_SUB_CHARS}]+(?:[.,][{_SUB_CHARS}]+)*"

# The default LaTeX mono font lacks greek, subscripts and ≈, so code blocks print "?" for
# them. Use an installed font that has them (Menlo on macOS, DejaVu Sans Mono on most Linux),
# and LaTeX's default when there is none, since naming a missing font fails the whole render.
_MONO = mono_font()
_MONO_FONT_LINE = (
    f"\\setmonofont{{{_MONO}}}" if _MONO
    else "% No monospace font with greek found, so LaTeX's default is kept"
)

# Config: LaTeX preamble injected into every render
LATEX_HEADER = """\\usepackage[margin=1in]{geometry}
\\usepackage{amsmath}
\\usepackage{amssymb}
\\usepackage{fontspec}
""" + _MONO_FONT_LINE + """
% Ensure horizontal rules render properly
\\usepackage{booktabs}
\\usepackage{array}
% Better table column alignment
\\usepackage{tabularx}
% Prevent line breaks in table cells with math
\\usepackage{makecell}
% Auto-adjust column widths to prevent wrapping
\\usepackage{adjustbox}
% Better column alignment - left align first column, center others
\\newcolumntype{L}{>{\\raggedright\\arraybackslash}X}
\\newcolumntype{C}{>{\\centering\\arraybackslash}X}
\\usepackage{colortbl}
% Prevent page breaks within tables - keep tables together
\\usepackage{float}
% Configure table placement to avoid page breaks (H = here, don't float)
\\floatplacement{table}{H}
% Same for figures (images), or LaTeX floats one that doesn't fit past the text written after it
\\floatplacement{figure}{H}
% Set table column width handling - reduce spacing for better alignment
\\setlength{\\tabcolsep}{4pt}
\\renewcommand{\\arraystretch}{1.2}
% Make tables fit content width better
\\setlength{\\extrarowheight}{0pt}
% Make tables auto-size to content instead of stretching to full width
\\renewcommand{\\tabularxcolumn}[1]{m{#1}}
% Prevent page breaks within tables - keep entire tables on one page
\\usepackage{etoolbox}
% Prevent page breaks within tables, but allow normal flow after table
% Only prevents splitting within the table itself, not after it
\\preto\\table{\\nopagebreak[4]}
\\appto\\endtable{\\nopagebreak[4]}
% Prevent breaks in tabular environments - strong penalties to prevent splitting within table
\\preto\\tabular{\\nopagebreak[4]\\penalty10000\\begingroup}
\\appto\\endtabular{\\endgroup\\penalty10000\\nopagebreak[4]}
% Additional protection using AtBeginEnvironment - only within table
\\AtBeginEnvironment{table}{\\nopagebreak[4]}
\\AtEndEnvironment{table}{\\nopagebreak[4]}
% Box every code block: pandoc writes plain ones as verbatim, highlighted ones as Highlighting
\\usepackage{fancyvrb}
\\RecustomVerbatimEnvironment{verbatim}{Verbatim}{frame=single}
\\makeatletter
\\@ifundefined{Highlighting}{}{%
\\RecustomVerbatimEnvironment{Highlighting}{Verbatim}{commandchars=\\\\\\{\\},frame=single}}
\\makeatother
"""


# Preprocessing: control chars + math delimiters + list spacing
def clean_control_chars(md):
    """Turn vertical-tab/form-feed into newlines and strip other control chars."""
    md = md.replace("\x0b", "\n").replace("\x0c", "\n")
    return re.sub(r"[\x00-\x08\x0e-\x1f]", "", md)


def normalize_math_delimiters(md):
    """Normalize LaTeX math delimiters to $ / $$ and fix escaped/padded $.

    raw_tex doesn't always handle \\[..\\] correctly, so we convert to $$..$$.
    Pandoc's tex_math_dollars also requires the opening $ to be immediately
    followed by a non-space character, so leading spaces are trimmed.
    """
    # \[..\] -> $$..$$ and \(..\) -> $..$  (match pairs, allow newlines)
    md = re.sub(r"\\\[([\s\S]*?)\\\]", lambda m: f"$${m.group(1)}$$", md)
    md = re.sub(r"\\\(([\s\S]*?)\\\)", lambda m: f"${m.group(1).strip()}$", md)

    # Em/en dashes can break LaTeX rendering
    md = md.replace("—", "-").replace("–", "-")

    # \$..\$ pairs -> $..$ when the content is actually math (contains a backslash)
    def unescape_math_dollars(m):
        content = m.group(1)
        return f"${content.strip()}$" if "\\" in content else m.group(0)
    # one line only, so a price in one paragraph never pairs with one paragraphs later
    md = re.sub(r"\\\$([^$\n]+?)\\\$", unescape_math_dollars, md)

    # Lone \$ used as an opening delimiter with no closing pair
    md = re.sub(r"\\\$(\s*\\[a-zA-Z])", r"$\1", md)         # \$ \command
    md = re.sub(r"\\\$(\s*[A-Za-z]\s*=\s*\\)", r"$\1", md)   # \$ var = \...
    md = re.sub(r"(?<=[a-zA-Z0-9}])\\\$", "$", md)           # trailing closing \$

    # Trim space right after an opening $ so math commands stay inside math mode
    md = re.sub(r"(?<!\$)\$ +(?=\\[a-zA-Z])", "$", md)                 # $ \command
    md = re.sub(r"(?<!\$)\$ +(?=[A-Za-z][^$\n]*(?:=|\\))", "$", md)     # $ var=
    return md


def ensure_list_spacing(md):
    """Add a blank line before lists so pandoc reliably recognizes them."""
    md = re.sub(r"([^\n])\n(- )", r"\1\n\n\2", md)
    md = re.sub(r"([^\n])\n(\* )", r"\1\n\n\2", md)
    md = re.sub(r"([^\n])\n(\d+\. )", r"\1\n\n\2", md)
    return md


# Preprocessing: ASCII-art / graph diagrams
def _is_ascii_diagram_line(ln):
    """Heuristic: does this line look like part of an ASCII graph/flow diagram?"""
    s = ln.rstrip()
    if not s:
        return False
    # Horizontal arrow patterns used in graph diagrams
    if re.search(r"--+>|<--+", s):
        return True
    # Lines composed entirely of structural characters (|, ^, v, digits, spaces)
    # e.g. "|        |         |"  or  "5        |         8"
    structural_only = re.sub(r"[\s|^v\d]", "", s)
    if structural_only == "" and ("|" in s or "^" in s):
        return True
    # Lines with only digits and spaces that use large gaps for positioning
    # e.g. "1        6         3" — numbers spread out as edge weights in a diagram
    if re.match(r"^[\d\s]+$", s) and re.search(r"\d\s{3,}\d", s):
        return True
    return False


# A markdown table separator row. At least one dash is required, otherwise a diagram
# column line like "|    |    |" matches this too and real diagrams stop being wrapped.
_TABLE_SEPARATOR = re.compile(r"^\s*\|[\s:|-]*-[\s:|-]*\|\s*$")


def wrap_ascii_diagrams(md):
    """Wrap contiguous ASCII-diagram blocks in code fences to preserve spacing."""
    lines = md.split("\n")
    wrapped_lines = []
    idx = 0
    in_fence = False
    in_table = False
    while idx < len(lines):
        line = lines[idx]
        # A separator row opens a table, a blank line closes it. A table row whose cells
        # are all numbers is indistinguishable from a diagram column line once the pipes,
        # spaces and digits are stripped, so the table has to be tracked across lines
        # rather than recognized from any one line on its own. Without this the data rows
        # of a numeric table get fenced off from their own header.
        if _TABLE_SEPARATOR.match(line):
            in_table = True
        elif not line.strip():
            in_table = False
        # Track existing code fences so we don't double-wrap them
        if line.strip().startswith("```"):
            in_fence = not in_fence
            wrapped_lines.append(line)
            idx += 1
            continue
        if not in_fence and not in_table and _is_ascii_diagram_line(line):
            # Collect the contiguous diagram block, allowing single blank lines
            # between diagram lines (so the whole graph stays together)
            block_start = idx
            j = idx
            while j < len(lines):
                if _is_ascii_diagram_line(lines[j]):
                    j += 1
                elif (not lines[j].strip()
                      and j + 1 < len(lines)
                      and _is_ascii_diagram_line(lines[j + 1])):
                    j += 1  # blank line bridging two diagram lines
                else:
                    break
            block = lines[block_start:j]
            if len(block) >= 2:
                wrapped_lines.append("```")
                wrapped_lines.extend(block)
                wrapped_lines.append("```")
                idx = j
                continue
        wrapped_lines.append(line)
        idx += 1
    return "\n".join(wrapped_lines)


# Preprocessing: tables
def _convert_paren_math_to_dollars(text):
    r"""Convert \(...\) to $...$ within a table cell, honoring nesting."""
    result = []
    i = 0
    while i < len(text):
        start = text.find("\\(", i)
        if start == -1:
            result.append(text[i:])
            break
        result.append(text[i:start])
        # Find matching \)
        depth = 0
        j = start + 2
        while j < len(text):
            if j < len(text) - 1 and text[j:j + 2] == "\\(":
                depth += 1
                j += 2
            elif j < len(text) - 1 and text[j:j + 2] == "\\)":
                if depth == 0:
                    math_inner = text[start + 2:j]
                    result.append(f"${math_inner}$")
                    i = j + 2
                    break
                else:
                    depth -= 1
                    j += 2
            else:
                j += 1
        else:
            result.append(text[start:])
            break
    return "".join(result)


# Match a code span up to a closing run of the same number of backticks.
_TABLE_CODE = r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)"
# Consume escapes in pairs, so \| is literal but \\| still separates two cells.
# The dollar rules keep prices like "$5|$10" in separate columns.
_TABLE_MATH = r"\$(?!\s)(?:\\.|[^$\\])+(?<!\s)\$(?![0-9])"
_TABLE_TOKEN = re.compile(rf"\\.|{_TABLE_CODE}|{_TABLE_MATH}|\|")


def _table_cells(row):
    """Split a stripped table row into its raw cells.

    The leading pipe is never a cell. The trailing one is optional in a pipe table, so the
    empty text after it is dropped only when it is there: "| a | b" has two cells.
    """
    parts = []
    start = 1
    for token in _TABLE_TOKEN.finditer(row, start):
        if token[0] == "|":
            parts.append(row[start:token.start()])
            start = token.end()
    if start < len(row):
        parts.append(row[start:])
    return parts


# One pass, so the braces a replacement adds (\textbackslash{}) are not escaped again
_LATEX_SPECIALS = str.maketrans({
    "\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "&": "\\&", "%": "\\%",
    "$": "\\$", "#": "\\#", "^": "\\textasciicircum{}", "_": "\\_", "~": "\\textasciitilde{}",
})


def _latex_escape(text):
    """Escape the characters LaTeX treats as commands, so text prints as written."""
    return text.translate(_LATEX_SPECIALS)


def _is_table_row(stripped):
    return stripped.startswith("|") and "|" in stripped[1:]


def _normalize_cell(part):
    r"""One table cell's text, made safe for LaTeX: \$ unescaped, \(...\) turned into $...$,
    math joined by an operator merged into one span, negative numbers kept whole."""
    cell = _convert_paren_math_to_dollars(part.strip().replace("\\$", "$"))
    # e.g. "$d_i$ = $y_i$ - $x_i$" -> "$d_i = y_i - x_i$"
    while True:
        combined = re.sub(
            r"\$([^\$]+?)\$\s*([=+\-×÷≤≥≠≈±])\s*\$([^\$]+?)\$",
            r"$\1 \2 \3$",
            cell,
        )
        if combined == cell:
            break
        cell = combined
    # Keep the minus sign with the digits in prose. Inside code, the command
    # itself would be printed, and math already keeps the number together.
    return re.sub(
        rf"{_TABLE_CODE}|\$[^$]+\$|-\d+",
        lambda m: rf"\mbox{{{m[0]}}}" if m[0].startswith("-") else m[0],
        cell,
    )


def _spanning_header_caption(cells, next_line):
    """For a header row narrower than the table under it, which breaks the table parser:
    the lines to write instead, a centered caption or nothing if the row is empty.
    None when the row is an ordinary table row."""
    next_stripped = next_line.strip()
    if len(cells) > 3 or not _is_table_row(next_stripped):
        return None
    if len(_table_cells(next_stripped)) <= len(cells) + 1:
        return None
    header_parts = [c for c in cells if c.strip()]
    if not header_parts:
        return []
    escaped_header = _latex_escape(" ".join(header_parts))
    return [f"\\begin{{center}}\\textbf{{{escaped_header}}}\\end{{center}}", ""]


def normalize_tables(md):
    """Normalize pipe-table spacing and guard tables against LaTeX breakage.

    Preserves the original behavior: consistent pipe spacing, page-break
    protection around tables, spanning header rows converted to centered
    captions, table-cell math combined, and negative numbers mbox-protected.
    """
    lines = md.split("\n")
    cleaned_lines = []

    prev_line_was_table = False
    in_table = False
    in_math_block = False   # inside a $$...$$ block
    in_code_block = False   # inside a ``` code fence

    for i, line in enumerate(lines):
        stripped = line.strip()

        # Code fences and $$ blocks pass through untouched, their fence lines included
        if stripped.startswith("```"):
            in_code_block = not in_code_block
        elif in_code_block:
            pass
        elif stripped == "$$":
            in_math_block = not in_math_block
        elif in_math_block:
            pass
        elif _is_table_row(stripped):
            # Start of a new table: add page-break protection before it
            if not in_table and not prev_line_was_table:
                cleaned_lines += ["", "\\nopagebreak[4]", ""]
                in_table = True

            if re.match(r"^\|\s*[-:]+\s*(\|\s*[-:]+\s*)*\|?\s*$", stripped):
                cells = [re.sub(r"[^\-\:]", "", part) for part in _table_cells(stripped)]
            else:
                cells = [_normalize_cell(part) for part in _table_cells(stripped)]
                next_line = lines[i + 1] if i + 1 < len(lines) else ""
                caption = _spanning_header_caption(cells, next_line)
                if caption is not None:
                    cleaned_lines += caption
                    prev_line_was_table = False
                    continue

            cleaned_lines.append("| " + " | ".join(cells) + " |")
            prev_line_was_table = True
            continue
        elif in_table and not stripped.startswith("|"):
            # Left a table: close the page-break protection
            cleaned_lines += ["\\nopagebreak[4]", ""]
            in_table = False

        cleaned_lines.append(line)
        prev_line_was_table = False

    return "\n".join(cleaned_lines)


# Preprocessing: unicode math -> LaTeX (code spans/blocks protected)
def _convert_scripts(md):
    """Convert unicode super/subscript runs to LaTeX, e.g. x² -> $x^{2}$, xᵢ -> $x_{i}$.

    Inside an existing $..$ the script is converted without new delimiters. Whether a
    match is inside math is decided by position, not by the neighboring character: a
    letter right after a closing $ ($\\hat{y}$xᵢ) is plain text and needs its own.
    """
    sup = _SUP_CHARS

    def wrap(m, latex):
        return latex if _in_math(m.string, m.start()) else f"${latex}$"

    def sup_repl(m):
        base = SYMBOL_TO_LATEX.get(m.group(1), m.group(1))
        exp = "".join(SUPERSCRIPT_TO_LATEX[c] for c in m.group(2))
        return wrap(m, f"{base}^{{{exp}}}")

    def sub_repl(m):
        base = SYMBOL_TO_LATEX.get(m.group(1), m.group(1))
        idx = "".join(SUBSCRIPT_TO_LATEX.get(c, c) for c in m.group(2))
        # a superscript run right after the subscript is the same letter's exponent (xᵢ², ∑ᵢ₌₁ⁿ)
        exp = "".join(SUPERSCRIPT_TO_LATEX[c] for c in m.group(3) or "")
        return wrap(m, f"{base}_{{{idx}}}" + (f"^{{{exp}}}" if exp else ""))

    # Touching spans ("$a$$b$") read as one $$ to _in_math, which flips every later answer
    md = _merge_touching_math(md)
    md = re.sub(rf"([{_SCRIPT_BASE}])((?:[{sup}])+)", sup_repl, md)
    md = _merge_touching_math(md)
    md = re.sub(rf"([{_SCRIPT_BASE}])({_SUB_RUN})([{sup}]+)?", sub_repl, md)
    return md


def _convert_underscores_in_math(math_content):
    """Turn variable_subscript patterns into proper LaTeX subscripts inside math."""
    # k_1x would be misparsed as k_{1x}; make the grouping explicit first
    math_content = re.sub(r"_(\d)([a-zA-Z])", r"_{\1}\2", math_content)

    def replace_subscript(m):
        base_var, subscript = m.group(1), m.group(2)
        latex_base = "".join(GREEK_TO_LATEX.get(ch, ch) for ch in base_var)
        if len(subscript) > 1:
            return f"{latex_base}_{{{subscript}}}"
        return f"{latex_base}_{subscript}"

    # variable (letters/greek) + underscore + subscript (letters/numbers),
    # skipping escaped underscores and table separators
    return re.sub(
        rf"([A-Za-z{_GREEK_CLASS}]+)(?<!\\\\)_([a-zA-Z0-9]+)(?![|])",
        replace_subscript,
        math_content,
    )


def _combine_adjacent_math(md):
    """Merge "$a$ op $b$" (op in + - =) on one line into a single "$a op b$" block.

    Spaces and tabs only between the parts: across a newline, a "-" or "+" is a list bullet.
    """
    while True:
        combined = re.sub(r"\$([^$]+)\$[ \t]*([+\-=])[ \t]*\$([^$]+)\$", r"$\1 \2 \3$", md)
        if combined == md:
            break
        md = combined
    return md


def _in_math(text, pos):
    """True if pos sits inside a $..$ or $$..$$ span: an odd number of delimiters before it."""
    return len(re.findall(r"\$\$?", text[:pos])) % 2 == 1


def _merge_touching_math(md):
    r"""Merge "$a$$b$" into "$ab$" so two inline spans never form a "$$".

    A "$$" in the middle of the text looks like a display-math delimiter to the later
    $-pairing passes, which then pair every following span one off and strip the
    spaces (and paragraph breaks) between spans.

    Reads the text left to right as spans, so each $ is claimed once: a $$..$$ block is
    kept whole, and so is a lone span. Searching for runs of spans directly would take
    the text between two spans ("$ and $") for a span, and strip the $$ off a display
    block that sits mid-line ("$x$ and $$a$$ and $y$").
    """
    # A join after a letter keeps a space so "\Sigma" + "e" doesn't become "\Sigmae".
    def join(m):
        run = m.group(0)
        if run.startswith("$$"):
            return run
        return re.sub(r"(?<=[A-Za-z])\$\$", " ", run).replace("$$", "")

    return re.sub(r"\$\$[^$]+\$\$|(?:\$[^$\n]+\$)+", join, md)


def _convert_sqrt(md, bare=False):
    r"""Turn √(...) and √x into \sqrt{...} so the radical sits on the line with a bar,
    and ∛ / ∜ the same way into \sqrt[3]{...} / \sqrt[4]{...}.

    A bare \surd glyph hangs below the baseline and draws no bar, so √ needs its
    argument. Runs after the other symbol passes: any $..$ already wrapped inside the
    argument is unwrapped, since the whole \sqrt is one math span.
    """
    out = []
    i = 0
    while True:
        found = re.compile("[√∛∜]").search(md, i)
        if not found:
            out.append(md[i:])
            break
        start = found.start()
        index = _ROOT_INDEX[found.group(0)]
        out.append(md[i:start])
        # inside an existing $..$ already? then no new delimiters
        wrap = "" if bare or "".join(out).count("$") % 2 else "$"
        j = start + 1
        arg_end = None
        if md[j:j + 1] == "(":
            depth = 0
            for k in range(j, len(md)):
                depth += (md[k] == "(") - (md[k] == ")")
                if depth == 0:
                    arg_end = k
                    break
            arg = md[j + 1:arg_end] if arg_end is not None else None
            end = (arg_end or 0) + 1
        else:
            m = re.match(r"[A-Za-z0-9.]+", md[j:])
            arg = m.group(0) if m else None
            end = j + (m.end() if m else 0)
        if arg is None and not index:
            out.append(rf"{wrap}\surd{wrap}")
            i = j
        elif arg is None:
            # a cube or fourth root with nothing after it: an empty radical still shows the index
            out.append(rf"{wrap}\sqrt{index}{{}}{wrap}")
            i = j
        else:
            arg = _convert_sqrt(arg.replace("$", ""), bare=True)
            # a superscript after ")" is skipped by _convert_scripts, so catch it here
            arg = re.sub(
                "[" + "".join(map(re.escape, SUPERSCRIPT_TO_LATEX)) + "]+",
                lambda m: "^{" + "".join(SUPERSCRIPT_TO_LATEX[c] for c in m.group(0)) + "}",
                arg,
            )
            out.append(rf"{wrap}\sqrt{index}{{{arg}}}{wrap}")
            i = end
    return "".join(out)


# Stands in for a $ that is plain text (a price) while the symbol passes run, so their
# $-pairing regexes only ever see real math delimiters. Restored as \$ at the end.
_TEXT_DOLLAR = "\x01"


def _is_escaped(text, pos):
    """True if the character at pos follows an odd number of backslashes."""
    count = 0
    while pos - count - 1 >= 0 and text[pos - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def _hide_text_dollars(md):
    r"""Swap every $ that pandoc would read as plain text (and every \$ outside math)
    for _TEXT_DOLLAR.

    Uses pandoc's tex_math_dollars rule: an opening $ must be followed by a non-space,
    and the next unescaped $ closes it only if it follows a non-space and isn't followed
    by a digit. Math never spans a blank line, and \$ is never a delimiter. So
    "costs $5 and $10" is text, "$5 and $x$" is text then math, and "$a$" is math.
    """
    out = list(md)
    n = len(md)
    i = 0
    while i < n:
        if md[i] != "$":
            i += 1
            continue
        if _is_escaped(md, i):
            # Already plain text, but the pairing passes would still count it.
            out[i - 1], out[i] = "", _TEXT_DOLLAR
            i += 1
            continue
        if md.startswith("$$", i):
            end = md.find("$$", i + 2)
            while end != -1 and _is_escaped(md, end):
                end = md.find("$$", end + 1)
            if end != -1 and "\n\n" not in md[i + 2:end]:
                i = end + 2
                continue
            out[i] = out[i + 1] = _TEXT_DOLLAR
            i += 2
            continue
        close = None
        if i + 1 < n and not md[i + 1].isspace():
            j = i + 1
            while j < n:
                if md[j] == "$" and not _is_escaped(md, j):
                    break
                j += 1
            # ASCII digits only, like pandoc: str.isdigit() is also true for "²" and "₁"
            ok = (
                j < n
                and "\n\n" not in md[i + 1:j]
                and not md[j - 1].isspace()
                and not (j + 1 < n and md[j + 1] in "0123456789")
                and not md.startswith("$$", j)
            )
            close = j if ok else None
        if close is None:
            out[i] = _TEXT_DOLLAR
            i += 1
        else:
            i = close + 1
    return "".join(out)


def _stash_indented_code(md, stash):
    """Stash each indented code block (4 spaces or a tab, after a blank line).

    A 4-space paragraph continuing a list item looks the same, so it is stashed too and
    just skips symbol conversion.
    """
    out = []
    block = []
    prev_blank = True

    def flush():
        trailing = 0
        while block and not block[-1].strip():
            block.pop()
            trailing += 1
        if block:
            out.append(stash("\n".join(block)))
        out.extend([""] * trailing)
        block.clear()

    for line in md.split("\n"):
        if line.startswith(("    ", "\t")) and (block or prev_blank):
            block.append(line)
        elif block and not line.strip():
            block.append(line)
        else:
            flush()
            out.append(line)
        prev_blank = not line.strip()
    flush()
    return "\n".join(out)


def convert_symbols(md):
    """Convert unicode math notation to LaTeX so xelatex renders it.

    Code blocks and inline code are stashed first so identifiers/diagrams inside
    them are never rewritten, then restored at the end.
    """
    protected = []

    def stash(s):
        protected.append(s)
        return f"\x00{len(protected) - 1}\x00"

    md = re.sub(r"(```|~~~).*?\1", lambda m: stash(m.group(0)), md, flags=re.S)
    md = _stash_indented_code(md, stash)
    md = re.sub(r"`[^`\n]*`", lambda m: stash(m.group(0)), md)

    # A price like "$5" would throw off every $-pairing pass below, so hide it first.
    md = _hide_text_dollars(md)

    # Horizontal rules -> paragraph break (spacing)
    md = re.sub(r"^---\s*$", r"\n\n", md, flags=re.MULTILINE)

    # Typed LaTeX in prose, wrapped whole so its script goes with it: \beta -> $\beta$,
    # \beta_1 -> $\beta_1$, \hat\beta_{0} -> $\hat\beta_{0}$ (\hat outside math is a LaTeX
    # error), and t_{0.975,10} -> $t_{0.975,10}$. Existing math spans are matched first
    # so anything already inside $..$ / $$..$$ is left alone.
    greek_cmds = "|".join(cmd[1:] for cmd in GREEK_TO_LATEX.values())
    core = rf"\\(?:{greek_cmds})(?![A-Za-z])"
    hatted = rf"\\(?:hat|bar|tilde|vec)(?:{core}|\{{{core}\}})"
    script = r"(?:[_^](?:\{[^{}\n]*\}|[A-Za-z0-9]))*"
    braced = r"\b[A-Za-z][A-Za-z0-9]*_\{[^{}\n]+\}"
    md = re.sub(
        rf"(\$\$[^$]*\$\$|\$[^$\n]*\$)|((?:{hatted}|{core}){script}|{braced})",
        lambda m: m.group(1) or f"${m.group(2)}$",
        md,
    )

    # Accented variables: base + combining mark + optional script run (β̂₁ -> $\hat{\beta}_{1}$,
    # β̄ -> $\bar{\beta}$). Must run before _convert_scripts, which can't see past the mark
    # to the subscript.
    for char, decomposed in PRECOMPOSED_ACCENTS.items():
        md = md.replace(char, decomposed)

    def accent_repl(m):
        base = GREEK_TO_LATEX.get(m.group(1), m.group(1))
        idx = "".join(SUBSCRIPT_TO_LATEX.get(c, c) for c in m.group(3))
        exp = "".join(SUPERSCRIPT_TO_LATEX[c] for c in m.group(4))
        accented = (
            rf"\{ACCENT_COMMANDS[m.group(2)]}{{{base}}}"
            + (f"_{{{idx}}}" if idx else "")
            + (f"^{{{exp}}}" if exp else "")
        )
        # Inside an existing $..$ the delimiters are already there
        wrap = "" if _in_math(m.string, m.start()) else "$"
        return f"{wrap}{accented}{wrap}"

    # Touching spans read as one $$ to _in_math, which would flip every answer below
    md = _merge_touching_math(md)
    md = re.sub(
        rf"([A-Za-z{_GREEK_CLASS}])([\u0302\u0304]|(?<=[{_GREEK_CLASS}xyzXYZ])\u0303)"
        rf"((?:{_SUB_RUN})?)((?:[{_SUP_CHARS}]+)?)",
        accent_repl,
        md,
    )

    # Unicode super/subscripts -> LaTeX (θ₀ -> $\theta_{0}$, x² -> $x^{2}$)
    md = _convert_scripts(md)
    md = _merge_touching_math(md)

    # Underscore subscripts inside existing math blocks
    md = re.sub(
        r"\$\$([^$]*(?:\\.[^$]*)*?)\$\$",
        lambda m: f"$${_convert_underscores_in_math(m.group(1))}$$",
        md,
    )
    md = re.sub(
        r"(?<!\$)\$([^$]+?)\$(?!\$)",
        lambda m: f"${_convert_underscores_in_math(m.group(1))}$",
        md,
    )

    # Greek + operators -> $\command$, but only outside existing math spans. Checking
    # position, not the neighboring character, because the script step above puts a
    # $ right after a symbol (∑xᵢ -> ∑$x_{i}$) that is not wrapping the symbol.
    for sym, cmd in SYMBOL_TO_LATEX.items():
        md = re.sub(re.escape(sym),
                    lambda m, c=cmd: m.group(0) if _in_math(m.string, m.start()) else f"${c}$",
                    md)
        # a touching "$$" would throw off the next _in_math count
        md = _merge_touching_math(md)
        md = re.sub(r"(\$[^$]+\$)\s*" + re.escape(sym) + r"(?!\$)",
                    lambda m, c=cmd: f"{m.group(1)} ${c}$", md)

    # Merge adjacent math blocks created above
    md = _merge_touching_math(md)
    md = _combine_adjacent_math(md)

    # A typed script right after a span belongs to it: $\mathbb{E}$_x -> $\mathbb{E}_x$,
    # $\chi^{2}$_{(n-p)} -> $\chi^{2}_{(n-p)}$. Left outside, the _ is read as italics.
    md = re.sub(r"(?<!\$)(\$[^$\n]+)\$((?:[_^](?:\{[^{}\n]*\}|[A-Za-z0-9]))+)", r"\1\2$", md)

    # Symbols that render best as unicode kept in math mode. Checked by position like the
    # loop above: a $ next to the symbol (the old check) split "$a ≤ b$" into "$a$≤$b$",
    # leaving the ≤ bare between two spans, where the font has no glyph for it.
    for sym in UNICODE_MATH_KEEP:
        md = re.sub(re.escape(sym),
                    lambda m, s=sym: m.group(0) if _in_math(m.string, m.start()) else f"${s}$",
                    md)
        md = _merge_touching_math(md)

    # Unmapped math letters and symbols stay unicode, moved into math where the font has them
    md = re.sub(f"[{_MATH_SYMBOLS}]",
                lambda m: m.group(0) if _in_math(m.string, m.start()) else f"${m.group(0)}$",
                md)
    md = _merge_touching_math(md)
    # \texttt works in and out of math; the lookbehind keeps a second pass from nesting it
    md = re.sub(rf"(?<!\\texttt\{{)([{MONO_SYMBOLS}])", r"\\texttt{\1}", md)

    # Trim whitespace inside $...$ (tex_math_dollars wants no padding)
    md = re.sub(r"(?<!\$)\$([^$]+?)\$(?!\$)",
                lambda m: f"${m.group(1).strip()}$", md)

    md = _convert_sqrt(md)

    # Escaped, so a $ next to math added above can't be read as a delimiter
    md = md.replace(_TEXT_DOLLAR, r"\$")

    # Restore protected code (loop in case a span nested another placeholder)
    for _ in range(5):
        if "\x00" not in md:
            break
        md = re.sub(r"\x00(\d+)\x00", lambda m: protected[int(m.group(1))], md)
    return md


# Rendering
def _extract_bad_command(err):
    """Pull the offending \\command out of an xelatex 'Undefined control sequence'."""
    m = re.search(r"Undefined control sequence\.\s*\n\s*l\.\d+\s*(.*)", err)
    if not m:
        return None
    cmds = re.findall(r"\\([A-Za-z]+)", m.group(1))
    return f"\\{cmds[-1]}" if cmds else None


# Folders in a home folder that a render has to read: fonts, pandoc's own settings, and
# mermaid-filter's Node and browser.
# shortcut: a pandoc or filter installed elsewhere in a home folder is blocked, add it here.
_HOME_TOOL_FOLDERS = (
    "Library/Fonts", ".pandoc", ".local/share/pandoc", ".nvm", ".cache/puppeteer",
    "Library/pnpm",  # where `pnpm add -g mermaid-filter`, the README's command, installs it
)
_TEX_FOLDERS = "-expand-var=$TEXMFROOT:$TEXMFHOME:$TEXMFVAR:$TEXMFCONFIG:$TEXMFLOCAL"


def _tool_folders() -> list[Path]:
    """The folders pandoc and TeX need, wherever they are installed."""
    home = Path.home()
    folders = [home / name for name in _HOME_TOOL_FOLDERS]
    if which("kpsewhich"):
        listed = run_tool(["kpsewhich", _TEX_FOLDERS]).stdout.strip().split(":")
        folders += [Path(folder).expanduser() for folder in listed if folder]
    # A TeX setting that points at the home folder, or above it, would open up everything.
    return [folder for folder in folders if not home.is_relative_to(folder)]


def _sandboxed(command: list[str], folder: Path | None) -> list[str]:
    """On macOS, the command wrapped so it can't read personal files.

    Raw LaTeX or an image link in an upload can name any file, and TeX prints it into the
    PDF. Nothing under /Users or /Volumes can be read except `folder`, where the Markdown
    is, and what the tools need. Other systems get the command back unchanged.
    """
    if sys.platform != "darwin":
        return command

    rules = [
        "(version 1)",
        "(allow default)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes"))',
        "(allow file-read-data (vnode-type DIRECTORY))",  # finding the working folder
    ]
    params = []
    readable = _tool_folders() + ([Path(folder)] if folder else [])
    for index, path in enumerate(readable):
        # Passed as a parameter, so a quote in a path can't rewrite the rules
        params += ["-D", f"READ{index}={os.path.realpath(path)}"]
        rules.append(f'(allow file-read-data (subpath (param "READ{index}")))')
    return ["sandbox-exec", *params, "-p", "".join(rules), *command]


def _pandoc_once(md_text, output_path, from_fmt, header_path, mermaid_filter, resource_dir=None):
    """Run pandoc once on md_text. Returns (ok, message): pandoc's warnings when ok, the error when not.

    md_text is written to a temp file, so a relative image link like `plot.png` would be looked
    up in the server's own working folder. resource_dir is where it is looked up instead.
    """
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False,
                                     encoding="utf-8") as temp_md:
        temp_md.write(md_text)
        temp_md_path = temp_md.name

    cmd = [
        "pandoc", temp_md_path,
        "-o", str(output_path),
        "--pdf-engine=xelatex",
        "--standalone",
        f"--include-in-header={header_path}",
        f"--from={from_fmt}",
        "--to=pdf",
    ]
    if resource_dir:
        cmd.append(f"--resource-path={resource_dir}")
    if mermaid_filter:
        cmd += ["--filter", mermaid_filter]

    try:
        # openin_any=p is TeX's own file limit. It does not stop a full path, the sandbox does.
        result = run_tool(_sandboxed(cmd, resource_dir), env={**os.environ, "openin_any": "p"})
    finally:
        try:
            os.unlink(temp_md_path)
        except OSError:
            pass
        # mermaid-filter writes a .err file in the cwd; clean it up
        err_file = Path("mermaid-filter.err")
        if err_file.exists():
            try:
                err_file.unlink()
            except OSError:
                pass

    if result.returncode == 0 and output_path.exists():
        return True, (result.stderr or "").strip()
    error_msg = result.stderr.strip() if result.stderr else "unknown error"
    if result.stdout:
        error_msg += f"\nstdout: {result.stdout.strip()}"
    return False, error_msg


def _report_missing_characters(warnings):
    """Print the characters xelatex drew blank, since the PDF is still made without them (#111)."""
    chars = dict.fromkeys(re.findall(r"Missing character: There is no (\S+)", warnings))
    if chars:
        print(f"  no font has these characters, they are blank in the PDF: {' '.join(chars)}")


def run_pandoc(rich_md, safe_md, output_path, input_name, resource_dir=None):
    """Render with full fidelity, falling back to a safe render if xelatex fails.

    resource_dir is the folder image links are looked up in, see _pandoc_once.
    """
    with tempfile.NamedTemporaryFile(mode="w", suffix=".tex", delete=False,
                                     encoding="utf-8") as header_file:
        header_file.write(LATEX_HEADER)
        header_path = header_file.name

    mermaid_filter = which("mermaid-filter")

    try:
        ok, err = _pandoc_once(rich_md, output_path, PANDOC_FROM, header_path, mermaid_filter, resource_dir)
        if ok:
            print(f"Converted {input_name} to {output_path.name}")
            _report_missing_characters(err)
            return True

        # Full render failed: report the likely culprit and try the safe render.
        bad = _extract_bad_command(err)
        if bad:
            print(f"  full render failed on undefined LaTeX command '{bad}' "
                  f"(check your markdown); retrying in safe mode")
        else:
            print("  full render failed; retrying in safe mode")

        ok, err2 = _pandoc_once(safe_md, output_path, PANDOC_FROM_SAFE, header_path, mermaid_filter, resource_dir)
        if ok:
            print(f"  produced a PDF in safe mode (math shown as text): {input_name} to {output_path.name}")
            _report_missing_characters(err2)
            return True

        print(f"pandoc failed: {err2}")
        return False
    except ToolTimeout as exc:
        # A render that hung would most likely hang again in safe mode, so no retry.
        print(f"pandoc failed: {exc}")
        return False
    finally:
        try:
            os.unlink(header_path)
        except OSError:
            pass


# Image links
# Reads the Markdown the way a renderer does, so an image link inside a code block or a code
# span, where it is only an example, isn't counted.
_IMAGE_PARSER = mistune.create_markdown(renderer=None)

# A link to a PNG or JPG by its plain file name: no folder, no web address (`https:`), no drive
# letter. Other types LaTeX can't draw straight from a file, so none is asked for.
_PLAIN_IMAGE_NAME = re.compile(r"[^/\\:]+\.(?:png|jpe?g)", re.IGNORECASE)


def _image_urls(tokens: list[dict]) -> list[str]:
    """The link of every image in the parsed Markdown, in order."""
    urls = []
    for token in tokens:
        if token["type"] == "image":
            urls.append(token["attrs"]["url"])
        urls += _image_urls(token.get("children", []))
    return urls


def missing_images(md_text: str, folder: Path) -> list[str]:
    """The PNG and JPG files md_text links as images that are not in folder, each named once.

    Only links by plain file name count. A link with a folder in it, a web address, or another
    image type is left to pandoc, which prints the image's description in its place when it
    can't find the file.
    """
    missing = []
    for url in _image_urls(_IMAGE_PARSER(md_text)):
        name = unquote(url)  # mistune leaves a space in a file name as %20
        if _PLAIN_IMAGE_NAME.fullmatch(name) and not (folder / name).is_file() and name not in missing:
            missing.append(name)
    return missing


# Orchestration
def convert_md_to_pdf(
    md_path: str,
    output_path: str | None = None,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
) -> bool:
    """Convert one markdown file to a PDF in output/.

    Args:
        md_path: path to the .md file (relative to input_dir or absolute).
        output_path: desired output filename; defaults to the input stem + .pdf.
        input_dir: folder a relative md_path is looked up in.
        output_dir: folder the PDF is written to.

    Returns:
        True if the conversion succeeded, False otherwise.
    """
    # If the provided path already points to a PDF, bail out early
    if Path(md_path).suffix.lower() == ".pdf":
        print("That file is already in pdf format")
        return False

    full_input_path = (Path(md_path) if os.path.isabs(str(md_path))
                       else Path(input_dir) / md_path)
    if not full_input_path.exists():
        print(f"Error: Markdown file '{full_input_path}' not found")
        return False

    if output_path is None:
        pdf_name = f"{full_input_path.stem}.pdf"
    else:
        pdf_name = Path(output_path).name
    os.makedirs(output_dir, exist_ok=True)
    full_output_path = Path(output_dir) / pdf_name

    if not which("pandoc"):
        print("Error: pandoc not found. Please install pandoc to convert Markdown to PDF.")
        return False

    try:
        md_content = read_text(full_input_path, translate_newlines=True)

        # Pandoc only warns about an image it can't find, and the PDF shows the image's
        # description in its place. The PDF is still made, this says which images are missing.
        # server.py reads this line for the Result panel, keep the two in step.
        if missing := missing_images(md_content, full_input_path.parent):
            print("Warning: the PDF shows a description instead of these images, they were "
                  f"not added: {', '.join(missing)}")

        # Shared safe preprocessing (no injected LaTeX) -> reused by the fallback
        md_content = clean_control_chars(md_content)
        md_content = normalize_math_delimiters(md_content)
        md_content = ensure_list_spacing(md_content)
        safe_md = md_content

        # Full-fidelity preprocessing on top
        rich_md = wrap_ascii_diagrams(md_content)
        rich_md = normalize_tables(rich_md)
        rich_md = convert_symbols(rich_md)

        existed_before = full_output_path.exists()
        print(f"Converting {full_input_path.name} to pdf")
        ok = run_pandoc(rich_md, safe_md, full_output_path, full_input_path.name,
                        resource_dir=full_input_path.parent)
        if ok and existed_before:
            print(f"Overwrote existing file: {full_output_path.name}")
        return ok
    except Exception as e:
        print(f"Unexpected error running pandoc: {e}")
        traceback.print_exc()
        return False


def main():
    if len(sys.argv) < 2:
        # No args: convert all .md files in input/
        md_files = [Path(p) for p in find_files(INPUT_DIR, ".md")]
        if not md_files:
            print("No .md files found in input folder")
            print("Usage: python md_pdf.py <file.md> [output.pdf]")
            print("Example: python md_pdf.py notes.md")
            print("Example: python md_pdf.py notes.md my_notes.pdf")
            return
        any_failed = False
        for md in md_files:
            if not convert_md_to_pdf(md.name, None):
                any_failed = True
        if any_failed:
            sys.exit(1)
        return

    md_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    if not convert_md_to_pdf(md_file, output_file):
        sys.exit(1)


if __name__ == "__main__":
    main()

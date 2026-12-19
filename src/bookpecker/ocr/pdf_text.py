"""Text from the PDF's own text layer instead of OCR (digital, not scanned, PDFs).

The layout model still finds the regions and their reading order – which plain text extraction
gets wrong on multi-column pages with side boxes and stat tables – but each region's words come
straight from the PDF, so there are no recognition errors.

Every word goes to the smallest kept region that contains its centre: layout models often return
a container (a caption over a title and a quote, a table over its own footnote) as well as the
parts, and a word must not be printed twice.

Needs `preprocess.deskew: false`: region boxes are pixel coordinates of the preprocessed page,
and only an unrotated page maps back onto PDF points by the DPI alone.
"""

from __future__ import annotations

import statistics

from .base import OcrLine, OcrResult

NAME = "pdf_text"


def _words(pdf: str, page: int, scale: float) -> list[tuple]:
    import pymupdf

    with pymupdf.open(pdf) as doc:
        words = doc[page - 1].get_text("words", sort=False)
    # (x0, y0, x1, y1, text, block, line, word_no) in pixels of the rasterised page
    return [(w[0] * scale, w[1] * scale, w[2] * scale, w[3] * scale, w[4], w[5], w[6], w[7])
            for w in words if w[4].strip()]


def _visual_lines(words: list[tuple]) -> list[list[tuple]]:
    """Words → lines by vertical overlap, top to bottom, each line left to right."""
    lines: list[list[tuple]] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        cy = (w[1] + w[3]) / 2
        for ln in lines:
            y0 = min(x[1] for x in ln)
            y1 = max(x[3] for x in ln)
            if y0 <= cy <= y1:
                ln.append(w)
                break
        else:
            lines.append([w])
    for ln in lines:
        ln.sort(key=lambda w: w[0])
    lines.sort(key=lambda ln: min(w[1] for w in ln))
    return lines


def _cells(line: list[tuple], gap: float) -> list[list[tuple]]:
    cells = [[line[0]]]
    for w in line[1:]:
        if w[0] - cells[-1][-1][2] > gap:
            cells.append([w])
        else:
            cells[-1].append(w)
    return cells


def _text(words: list[tuple]) -> str:
    return " ".join(w[4] for w in words)


def _join(a: str, b: str) -> str:
    """Wrapped cell text; a line-end hyphen before a lowercase word is a break ("dark-" "ness")."""
    if not a:
        return b
    if a.endswith(("-", "\u00ad")) and b[:1].islower():
        return a[:-1] + b
    return f"{a} {b}"


def table_markdown(lines: list[list[tuple]]) -> str:
    """Visual lines → Markdown table. Cells are split at wide gaps; a line that starts right of
    the first column (a wrapped value) continues the cell above it."""
    if not lines:
        return ""
    height = statistics.median(w[3] - w[1] for ln in lines for w in ln)
    gap = 1.2 * height
    left = min(ln[0][0] for ln in lines)
    rows: list[list[str]] = []
    for ln in lines:
        cells = [_text(c) for c in _cells(ln, gap)]
        if rows and ln[0][0] - left > 2 * height:  # no label in the first column
            rows[-1][-1] = _join(rows[-1][-1], cells[0])
            rows[-1].extend(cells[1:])
        elif rows and len(cells) == 1 and len(rows[-1]) == 1 and rows[-1][0].endswith(","):
            rows[-1][0] = _join(rows[-1][0], cells[0])  # a full-width list wrapping on
        else:
            rows.append(cells)
    # the usual row width; a stray wider row ("Toughness | 15 | Pain Threshold | 8") keeps its
    # extra cells in its last column instead of widening every row
    width = statistics.mode(len(r) for r in rows)
    rows = [r[:width - 1] + [" · ".join(r[width - 1:])] if len(r) > width else r for r in rows]
    rows = [[c.replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def recognize_page(pdf: str, page: int, dpi: int, regions: list, origins: dict[int, tuple]) -> dict[int, OcrResult]:
    """`regions`: (id, kind, Box) in pixel coordinates; `origins`: region id → crop origin (x, y),
    the frame the other engines report line boxes in."""
    words = _words(pdf, page, dpi / 72)
    owned: dict[int, list[tuple]] = {rid: [] for rid, _, _ in regions}
    for w in words:
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        inside = [(b.area, rid) for rid, _, b in regions if b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1]
        if inside:
            owned[min(inside)[1]].append(w)
    out: dict[int, OcrResult] = {}
    for rid, kind, _ in regions:
        lines = _visual_lines(owned[rid])
        if kind == "table":
            out[rid] = OcrResult(NAME, [], table_markdown(lines) or None)
            continue
        ox, oy = origins[rid]
        res = OcrResult(NAME)
        for ln in lines:
            box = [min(w[0] for w in ln) - ox, min(w[1] for w in ln) - oy,
                   max(w[2] for w in ln) - ox, max(w[3] for w in ln) - oy]
            res.lines.append(OcrLine(_text(ln), [float(v) for v in box], -1, 1.0))
        out[rid] = res
    return out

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

import re
import statistics

from .base import OcrLine, OcrResult

NAME = "pdf_text"


def _words(pdf: str, page: int, scale: float) -> list[tuple]:
    import pymupdf

    with pymupdf.open(pdf) as doc:
        words = doc[page - 1].get_text("words", sort=False)
    # (x0, y0, x1, y1, text, block, line, word_no) in pixels of the rasterised page
    # a soft hyphen ("\u00ad") inside or before a word is a stray break hint; at a word's end it
    # marks a line-end break, which paragraph joining undoes
    words = [(*w[:4], re.sub("\u00ad(?=.)", "", w[4]), *w[5:]) for w in words]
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
    """Visual lines → Markdown table.

    Cells are split at wide gaps and placed in the column whose left edge (from the first row,
    the header) is nearest at or left of them; cells past the last column join it with " · ".
    A line with nothing in the first column (a wrapped value) continues the row above, and a
    full-width list wrapping after a comma ("Accurate 9 (+1), … ,") is joined too.
    """
    if not lines:
        return ""
    height = statistics.median(w[3] - w[1] for ln in lines for w in ln)
    gap = 1.2 * height
    anchors = [c[0][0] for c in _cells(lines[0], gap)]
    if len(anchors) < 2:  # no header to go by: label column + everything else
        anchors = [min(ln[0][0] for ln in lines)]
        rest = [c[0][0] for ln in lines for c in _cells(ln, gap)[1:]]
        if rest:
            anchors.append(min(rest))

    def column(x: float) -> int:
        k = 0
        for i, a in enumerate(anchors):
            if x >= a - height:
                k = i
        return k

    rows: list[list[str]] = []
    for ln in lines:
        row = [""] * len(anchors)
        for c in _cells(ln, gap):
            k = column(c[0][0])
            row[k] = f"{row[k]} · {_text(c)}" if row[k] else _text(c)
        if rows and not row[0]:  # wrapped values
            rows[-1] = [_join(a, b) if b else a for a, b in zip(rows[-1], row)]
        elif rows and not any(row[1:]) and not any(rows[-1][1:]) and rows[-1][0].endswith(","):
            rows[-1][0] = _join(rows[-1][0], row[0])
        else:
            rows.append(row)
    rows = [[c.replace("|", "\\|") for c in r] for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * len(anchors)]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def _crop(gray, box: tuple, pad: float):
    h, w = gray.shape[:2]
    a, b = max(0, int(box[0] - pad)), max(0, int(box[1] - pad))
    c, d = min(w, int(box[2] + pad) + 1), min(h, int(box[3] + pad) + 1)
    return gray[b:d, a:c] if c - a >= 4 and d - b >= 4 else None


def _from_image(pdf: str, page: int, scale: float, words: list[tuple], cfg, gray, reader) -> tuple[list, list]:
    """Text to read from the page image instead of the text layer: whole spans set in
    `cfg.ocr_fonts`, and single words in `cfg.ocr_word_fonts` matching `cfg.ocr_word_pattern`.
    Returns (boxes to drop from `words`, replacement words)."""
    import pymupdf

    with pymupdf.open(pdf) as doc:
        spans = [(tuple(v * scale for v in sp["bbox"]), sp["font"])
                 for b in doc[page - 1].get_text("dict")["blocks"] for ln in b.get("lines", [])
                 for sp in ln["spans"] if sp["text"].strip()]
    # whole spans in a broken font, but read word by word: single-line recognition degrades on
    # long crops
    bad = [bx for bx, font in spans if font in cfg.ocr_fonts]

    def in_bad(wd) -> bool:
        cx, cy = (wd[0] + wd[2]) / 2, (wd[1] + wd[3]) / 2
        return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in bad)

    boxes = [tuple(wd[:4]) for wd in words if in_bad(wd)]
    if cfg.ocr_word_fonts:
        pattern = re.compile(cfg.ocr_word_pattern)

        def font_of(wd) -> str | None:
            cx, cy = (wd[0] + wd[2]) / 2, (wd[1] + wd[3]) / 2
            for (x0, y0, x1, y1), font in spans:
                if x0 <= cx <= x1 and y0 <= cy <= y1:
                    return font
            return None

        boxes += [tuple(wd[:4]) for wd in words
                  if pattern.search(wd[4]) and font_of(wd) in cfg.ocr_word_fonts
                  and not any(b[0] <= (wd[0] + wd[2]) / 2 <= b[2] and b[1] <= (wd[1] + wd[3]) / 2 <= b[3]
                              for b in boxes)]
    keep, crops = [], []
    for bx in boxes:
        c = _crop(gray, bx, 0.15 * (bx[3] - bx[1]))
        if c is not None:
            keep.append(bx)
            crops.append(c)
    texts = reader(crops) if crops else []
    return keep, [(*bx, t, -1, -1, -1) for bx, t in zip(keep, texts) if t]


def recognize_page(pdf: str, page: int, dpi: int, regions: list, origins: dict[int, tuple],
                   gray=None, reader=None, cfg=None, skip: list | None = None) -> dict[int, OcrResult]:
    """`regions`: (id, kind, Box) in pixel coordinates; `origins`: region id → crop origin (x, y),
    the frame the other engines report line boxes in. With `cfg` (PdfTextCfg) naming broken fonts,
    their text is read by `reader` (single-line OCR) from the page image `gray` instead.
    `skip`: boxes of deliberately dropped regions (header, page number, figure…) whose words stay out."""
    words = _words(pdf, page, dpi / 72)
    if cfg is not None and (cfg.ocr_fonts or cfg.ocr_word_fonts) and reader is not None and gray is not None:
        drop, fixed = _from_image(pdf, page, dpi / 72, words, cfg, gray, reader)

        def covered(wd) -> bool:
            cx, cy = (wd[0] + wd[2]) / 2, (wd[1] + wd[3]) / 2
            return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in drop)

        words = [wd for wd in words if not covered(wd)] + fixed
    owned: dict[int, list[tuple]] = {rid: [] for rid, _, _ in regions}
    for w in words:
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        inside = [(b.area, rid) for rid, _, b in regions if b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1]
        if inside:
            owned[min(inside)[1]].append(w)
        elif not any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in skip or []):
            # in no kept region, e.g. a stat block's attribute line inside a dropped container
            # table: goes to the nearest region above or below that overlaps it horizontally
            h = w[3] - w[1]
            near = [(min(abs(cy - b.y1), abs(cy - b.y0)), rid) for rid, _, b in regions
                    if b.x0 < w[2] and w[0] < b.x1 and (abs(cy - b.y1) <= 2.5 * h or abs(cy - b.y0) <= 2.5 * h)]
            if near:
                owned[min(near)[1]].append(w)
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

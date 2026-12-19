from bookpecker.ocr.pdf_text import _visual_lines, table_markdown


def w(x0, y, text, width=None):
    width = width or 6 * len(text)
    return (x0, y, x0 + width, y + 10, text, 0, 0, 0)


def test_stat_table_rows_wraps_and_wide_row():
    words = [
        w(0, 0, "Race"), w(100, 0, "Undead"),
        w(0, 20, "Accurate"), w(52, 20, "9,"), w(0, 32, "Strong"), w(40, 32, "15"),
        w(0, 50, "Shadow"), w(100, 50, "dark-"), w(100, 62, "ness"),
        w(0, 80, "Toughness"), w(100, 80, "15"), w(200, 80, "Pain"), w(260, 80, "8"),
    ]
    md = table_markdown(_visual_lines(words)).splitlines()
    assert md[0] == "| Race | Undead |"
    assert "| Accurate 9, Strong 15 |  |" in md
    assert "| Shadow | darkness |" in md
    assert "| Toughness | 15 · Pain · 8 |" in md

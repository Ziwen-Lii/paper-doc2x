"""Generate repeatable, self-contained two-column academic PDF fixtures."""

import argparse
from pathlib import Path

import pymupdf as fitz

PAGE_WIDTH = 595
PAGE_HEIGHT = 842
RUNNING_HEAD = "Synthetic Journal of Document Engineering"
LEFT_FIRST = "Left column opens with a substantive description"
LEFT_SECOND = "Another left-column paragraph explains the measurement"
RIGHT_FIRST = "Right column summarizes the supporting evidence"
RIGHT_SECOND = "Another right-column paragraph compares the measurements"
MERGE_FIRST = "The final sentence on the first page continues"
MERGE_SECOND = "across the next page without losing the original meaning."
REFERENCE = "Author, A. 2020. A separate published source."
APPENDIX_TEXT = "This appendix restores ordinary reading and translation."


def _text(page, text, x, y, *, width=230, size=11, bold=False, align=0):
    area = fitz.Rect(x, y, x + width, y + 72)
    remaining = page.insert_textbox(
        area, text, fontsize=size, fontname="hebo" if bold else "helv", align=align
    )
    if remaining < 0:
        raise ValueError(f"Fixture text does not fit at position {(x, y)}: {text}")


def _table(page):
    x, y, column_width, row_height = 49, 389, 72, 20
    rows = [("Method", "Score", "Count"), ("Baseline", "0.72", "24"), ("Variant", "0.85", "26")]
    shape = page.new_shape()
    for row in range(len(rows) + 1):
        shape.draw_line((x, y + row * row_height), (x + 3 * column_width, y + row * row_height))
    for col in range(4):
        shape.draw_line((x + col * column_width, y), (x + col * column_width, y + len(rows) * row_height))
    shape.finish(color=(0.24, 0.31, 0.42), width=0.6)
    shape.commit()
    for row, values in enumerate(rows):
        for col, value in enumerate(values):
            page.insert_text((x + col * column_width + 5, y + row * row_height + 13), value, fontsize=9)
    _text(page, "Table 1: Qualitative comparison of the evaluation scores.", x, y + 66, size=9)


def _raster():
    pixels = bytes(value for y in range(16) for x in range(32) for value in (40 + 6 * x, 40 + 9 * y, 125))
    return fitz.Pixmap(fitz.csRGB, 32, 16, pixels, False)


def _figures(page, image):
    page.insert_image(fitz.Rect(59, 525, 240, 615), pixmap=image)
    _text(page, "Figure 1: Raster view of the specimen.", 49, 622, size=9)

    page.draw_polyline(
        [(332, 612), (332, 531), (345, 531), (345, 605), (499, 605)],
        color=(0.24, 0.31, 0.42),
        width=1,
    )
    page.draw_polyline(
        [(342, 601), (371, 582), (403, 589), (432, 551), (466, 565), (499, 542)],
        color=(0.05, 0.42, 0.48),
        width=2,
    )
    _text(page, "Figure 2: Vector view of the measurement.", 320, 645, size=9)


def _content(page, number, image):
    if number == 1:
        _text(
            page, "A Synthetic Study of Academic Document Structure and Reading Order",
            48, 84, width=499, size=16, bold=True,
        )
    if number == 2:
        _text(page, MERGE_SECOND, 49, 122)

    # Right sits higher to catch a top-to-bottom sort that ignores columns.
    _text(
        page, f"{RIGHT_FIRST} for the tested configuration; the analytical results remain consistent.",
        320, 166,
    )
    _text(
        page, f"{LEFT_FIRST} of the experimental setup. An inline formula $x^2$ follows [1, 3-5].",
        49, 176,
    )
    _text(
        page, f"{RIGHT_SECOND} across different samples under the same controlled protocol.",
        320, 235,
    )
    _text(
        page, f"{LEFT_SECOND} under fixed conditions (Vaswani et al., 2017).",
        49, 242,
    )
    _text(page, "y = x + 1 (1)", 155, 312, width=285, size=12, align=1)
    _table(page)
    _figures(page, image)
    if number == 1:
        _text(page, MERGE_FIRST, 320, 706)
    else:
        _text(page, "The controlled measurement closes this section.", 320, 706)


def make_academic_pdf(path: Path, page_count: int = 5) -> Path:
    """Write a test PDF. Four or more pages include bibliography and appendix pages."""
    if page_count < 1:
        raise ValueError("page_count must be positive")
    raster = _raster()
    with fitz.open() as pdf:
        pdf.set_metadata({"title": "Synthetic Academic Structure", "author": "Fixture Generator"})
        for number in range(1, page_count + 1):
            page = pdf.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
            _text(page, RUNNING_HEAD, 49, 26, size=9)
            _text(page, f"Page {number}", 232, 804, width=130, size=9, align=1)
            if page_count >= 4 and number == page_count - 1:
                _text(page, "References", 49, 111, size=16, bold=True)
                _text(page, REFERENCE, 49, 150)
            elif page_count >= 4 and number == page_count:
                _text(page, "Appendix A", 49, 111, size=16, bold=True)
                _text(page, APPENDIX_TEXT, 49, 150)
            else:
                _content(page, number, raster)
        pdf.save(path, garbage=3, deflate=True)
    return path


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("path", type=Path)
    cli.add_argument("--pages", type=int, default=5)
    args = cli.parse_args()
    make_academic_pdf(args.path, args.pages)

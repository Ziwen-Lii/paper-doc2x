import re

from .common import restore

SEPARATOR = re.compile(r":?-{2,}:?")


def rows_from_block(block: dict) -> list[list[str]]:
    rows = block.get("table")
    if not rows:
        return []
    return [["" if cell is None else str(cell) for cell in row] for row in rows]


def _markdown_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith(r"\|"):
        text = text[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_math = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "$" and (i == 0 or text[i - 1] != "\\"):
            in_math = not in_math
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_math:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def split_table_markdown(raw: str) -> tuple[str, list[str]]:
    """Separate any leading caption from a GFM table."""
    lines = [line for line in raw.splitlines() if line.strip()]
    for index, (header, rule) in enumerate(zip(lines, lines[1:])):
        if "|" not in header or "|" not in rule:
            continue
        separators = _markdown_row(rule)
        if len(_markdown_row(header)) == len(separators) and all(SEPARATOR.fullmatch(cell) for cell in separators):
            return "\n".join(lines[:index]), lines[index:]
    return "", []


def translated_rows(block: dict, source_rows: list[list[str]]) -> list[list[str]]:
    _, lines = split_table_markdown(block.get("translated_md") or "")
    if not lines:
        return []
    placeholders = block.get("placeholders") or {}
    target = [
        [restore(cell, placeholders) for cell in _markdown_row(line)]
        for line in (lines[:1] + lines[2:])
    ]
    if [len(row) for row in target] != [len(row) for row in source_rows]:
        return []
    return target

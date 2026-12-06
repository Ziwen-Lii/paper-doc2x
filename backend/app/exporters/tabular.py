import re

from .common import translated

SEPARATOR = re.compile(r":?-{3,}:?")


def rows_from_block(block: dict) -> list[list[str]]:
    rows = block.get("table")
    if not rows:
        return []
    return [["" if cell is None else str(cell) for cell in row] for row in rows]


def _markdown_row(line: str) -> list[str]:
    line = line.strip().removeprefix("|")
    if line.endswith("|") and not line.endswith(r"\|"):
        line = line[:-1]
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def translated_rows(block: dict, source_rows: list[list[str]]) -> list[list[str]]:
    lines = [line for line in translated(block).splitlines() if line.strip()]
    if len(lines) < 2 or "|" not in lines[0] or "|" not in lines[1]:
        return []
    if not all(SEPARATOR.fullmatch(cell) for cell in _markdown_row(lines[1])):
        return []
    target = [_markdown_row(line) for line in (lines[:1] + lines[2:])]
    if [len(row) for row in target] != [len(row) for row in source_rows]:
        return []
    return target

from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from ..parser.table_figure import table_markdown
from .common import ExportSource, asset, original, translated
from .tabular import rows_from_block, translated_rows

EQUATION_NUMBER = re.compile(r"\(([A-Z]?\d+(?:\.\d+)*[a-z]?)\)\s*$")
HEADING_PREFIX = re.compile(r"^#{1,6}\s+")


def _section_level(block: dict) -> int:
    return min(6, max(2, len(block.get("section_path", "").split(" / ")) + 1))


def _table_text(source: ExportSource, block: dict) -> str:
    rows = rows_from_block(block)
    if not rows:
        return ""
    target = translated_rows(block, rows)
    if not target:
        return table_markdown(rows)
    if not source.bilingual:
        return table_markdown(target)
    combined = [
        [f"{label}<br>{translation}" if translation and label != translation else label
         for label, translation in zip(row, target_row, strict=True)]
        for row, target_row in zip(rows, target, strict=True)
    ]
    return table_markdown(combined)


def _equation_text(block: dict) -> str:
    formula = (block.get("source_md") or "").strip()
    if not formula.startswith("$$") or not formula.endswith("$$") or len(formula) <= 4:
        return ""
    expression = formula[2:-2].strip()
    label = EQUATION_NUMBER.search(block.get("source_text", ""))
    if label and r"\tag" not in expression:
        expression = expression + rf" \tag{{{label[1]}}}"
    return "$$\n" + expression + "\n$$"


def export_markdown(source: ExportSource, destination: Path) -> None:
    registered = {}
    content = []

    def image(block, description):
        file = asset(source, block)
        if file is None:
            return ""
        name = registered.setdefault(file, f"images/{file.name}")
        return f"![{description}]({name})"

    for block in source.blocks:
        kind = block["block_type"]
        if kind == "header_footer":
            continue
        if kind == "figure":
            if item := image(block, "Figure"):
                content.append(item)
            continue
        if kind == "display_math":
            item = _equation_text(block) or image(block, "Equation") or original(block)
            if item:
                content.append(item)
            continue
        if kind == "table":
            item = _table_text(source, block) or image(block, "Table") or original(block)
            if item:
                content.append(item)
            continue

        primary = original(block).strip()
        target = translated(block).strip()
        main = (primary or target) if source.bilingual else (target or primary)
        if not main:
            continue
        if kind in {"title", "heading"}:
            level = 1 if kind == "title" else _section_level(block)
            main = "#" * level + " " + HEADING_PREFIX.sub("", main)
        content.append(main)
        if source.bilingual and primary and target and primary != target:
            content.append(HEADING_PREFIX.sub("", target) if kind in {"title", "heading"} else target)

    filename = "paper_bilingual.md" if source.bilingual else "paper_zh.md"
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(filename, "\n\n".join(content).rstrip() + "\n")
        for path, entry in registered.items():
            archive.write(path, entry)

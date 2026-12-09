from pathlib import Path
from unicodedata import east_asian_width

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .common import ExportSource
from .tabular import rows_from_block, translated_rows


def _display_width(text: str) -> int:
    return max(
        (sum(2 if east_asian_width(char) in {"F", "W"} else 1 for char in line) for line in text.splitlines()),
        default=0,
    )


def _write_table(sheet, rows: list[list[str]], start_row: int, widths: list[int], header_fill: str) -> int:
    for offset, values in enumerate(rows):
        row_no = start_row + offset
        for col_no, raw in enumerate(values, 1):
            value = ILLEGAL_CHARACTERS_RE.sub("", raw)
            cell = sheet.cell(row=row_no, column=col_no, value=value)
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if col_no - 1 < len(widths):
                widths[col_no - 1] = max(widths[col_no - 1], _display_width(value))
            if offset == 0:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor=header_fill)
    return start_row + len(rows)


def export_xlsx(source: ExportSource, destination: Path) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    table_no = 0
    for block in source.blocks:
        if block["block_type"] != "table" or not (rows := rows_from_block(block)):
            continue
        table_no += 1
        target = translated_rows(block, rows)
        primary = target if (target and not source.bilingual) else rows
        sheet = workbook.create_sheet(f"Table_{table_no}_p{block['page_no']}")
        col_count = max(
            max(map(len, primary), default=0),
            max(map(len, target), default=0) if (target and source.bilingual) else 0,
        )
        widths = [0] * col_count
        next_row = _write_table(sheet, primary, 1, widths, "28435A")
        if widths:
            sheet.auto_filter.ref = f"A1:{get_column_letter(len(widths))}{len(primary)}"
        if target and source.bilingual:
            _write_table(sheet, target, next_row + 1, widths, "3D6485")
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = min(65, max(12, width + 3))
        sheet.freeze_panes = "A2"
    if not workbook.worksheets:
        sheet = workbook.create_sheet("Tables")
        sheet["A1"] = "No structured tables were extracted."
        sheet.column_dimensions["A"].width = 42
    workbook.save(destination)

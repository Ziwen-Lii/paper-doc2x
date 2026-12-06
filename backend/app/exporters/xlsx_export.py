from pathlib import Path
from unicodedata import east_asian_width

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .common import ExportSource
from .tabular import rows_from_block


def _display_width(text: str) -> int:
    return max(
        (sum(2 if east_asian_width(char) in {"F", "W"} else 1 for char in line) for line in text.splitlines()),
        default=0,
    )


def export_xlsx(source: ExportSource, destination: Path) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    table_no = 0
    for block in source.blocks:
        if block["block_type"] != "table" or not (rows := rows_from_block(block)):
            continue
        table_no += 1
        sheet = workbook.create_sheet(f"Table_{table_no}_p{block['page_no']}")
        widths = [0] * max(map(len, rows))
        for row_no, values in enumerate(rows, 1):
            for col_no, raw in enumerate(values, 1):
                value = ILLEGAL_CHARACTERS_RE.sub("", raw)
                cell = sheet.cell(row=row_no, column=col_no, value=value)
                cell.data_type = "s"
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                widths[col_no - 1] = max(widths[col_no - 1], _display_width(value))
                if row_no == 1:
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.fill = PatternFill("solid", fgColor="28435A")
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = min(65, max(12, width + 3))
        sheet.freeze_panes = "A2"
        if widths:
            sheet.auto_filter.ref = sheet.dimensions
    if not workbook.worksheets:
        sheet = workbook.create_sheet("Tables")
        sheet["A1"] = "No structured tables were extracted."
        sheet.column_dimensions["A"].width = 42
    workbook.save(destination)

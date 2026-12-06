from dataclasses import dataclass
from pathlib import Path
import re


TOKEN = re.compile(r"\[\[(?:MATH|CITE)_\d+\]\]")


@dataclass
class ExportSource:
    document: dict
    source_pdf: Path
    blocks: list[dict]
    bilingual: bool = True


def restore(text: str, placeholders: dict) -> str:
    return TOKEN.sub(lambda match: placeholders.get(match[0], match[0]), text)


def original(block: dict) -> str:
    text = block.get("source_md") or block.get("source_text") or ""
    return restore(text, block.get("placeholders") or {})


def translated(block: dict) -> str:
    return restore(block.get("translated_md") or "", block.get("placeholders") or {})


def asset(source: ExportSource, block: dict) -> Path | None:
    if not block.get("asset_path"):
        return None
    directory = (source.source_pdf.parent / "assets").resolve()
    path = (source.source_pdf.parent / block["asset_path"]).resolve()
    if not path.is_relative_to(directory):
        return None
    if path.is_file():
        return path
    return None

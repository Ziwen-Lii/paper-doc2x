from pathlib import Path

import pymupdf as fitz

from .common import ExportSource
from .pdf_layout import OVERFLOW_TITLE, layout_document, save_pdf


def _metadata(output, original):
    metadata = (original.metadata or {}).copy()
    if title := metadata.get("title"):
        metadata["title"] = title + " · 双语对照"
    output.set_metadata(metadata)


def export_interleaved(source: ExportSource, destination: Path) -> None:
    with fitz.open(source.source_pdf) as original, layout_document(source) as target, fitz.open() as output:
        for index in range(len(original)):
            last = int(index == len(original) - 1)
            output.insert_pdf(original, from_page=index, to_page=index, final=last)
            output.insert_pdf(target, from_page=index, to_page=index, final=last)
        _metadata(output, original)
        save_pdf(output, destination)


def _show(output_page, rect, document, index):
    source = document[index]
    if not source.get_contents():
        return
    rotation = source.rotation
    if rotation:
        source.set_rotation(0)
    try:
        # Place the unrotated form, then apply the original visible angle.
        output_page.show_pdf_page(rect, document, index, rotate=-rotation)
    finally:
        if rotation:
            source.set_rotation(rotation)


def _copy_translation_notes(page, right, origin):
    for annotation in right.annots(types=(fitz.PDF_ANNOT_TEXT,)):
        info = annotation.info
        if info["title"] != OVERFLOW_TITLE:
            continue
        box = annotation.rect * right.rotation_matrix
        note = page.add_text_annot(box.tl + origin, info["content"])
        note.set_info(title=OVERFLOW_TITLE)
        note.update()


def export_side_by_side(source: ExportSource, destination: Path) -> None:
    with fitz.open(source.source_pdf) as original, layout_document(source) as target, fitz.open() as output:
        for index, left in enumerate(original):
            right = target[index]
            width = left.rect.width + right.rect.width
            height = max(left.rect.height, right.rect.height)
            page = output.new_page(width=width, height=height)
            left_y = (height - left.rect.height) / 2
            right_y = (height - right.rect.height) / 2
            _show(page, fitz.Rect(0, left_y, left.rect.width, left_y + left.rect.height), original, index)
            _show(
                page,
                fitz.Rect(left.rect.width, right_y, width, right_y + right.rect.height),
                target,
                index,
            )
            _copy_translation_notes(page, right, fitz.Point(left.rect.width, right_y))
        _metadata(output, original)
        save_pdf(output, destination)

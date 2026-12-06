from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pymupdf


def _check_pages(pages: list[int], total: int):
    if not pages or not all(1 <= page <= total for page in pages):
        raise ValueError(f"Choose at least one page between 1 and {total}.")


def extract_pages(source: Path, pages: list[int], destination: Path):
    with pymupdf.open(source) as document:
        _check_pages(pages, len(document))
        document.select([page - 1 for page in pages])
        document.save(destination, garbage=4, deflate=True)


def split_pdf(source: Path, ranges: list[tuple[int, int]], destination: Path):
    with pymupdf.open(source) as document, ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        intervals = ranges or [(n, n) for n in range(1, len(document) + 1)]
        for index, (first, last) in enumerate(intervals, 1):
            _check_pages([first, last], len(document))
            if first > last:
                raise ValueError("A page range must start before it ends.")
            with pymupdf.open() as segment:
                segment.insert_pdf(document, from_page=first - 1, to_page=last - 1)
                name = f"{index:03d}-p{first:03d}-{last:03d}.pdf"
                archive.writestr(name, segment.tobytes(garbage=4, deflate=True))


def merge_pdfs(sources: list[Path], destination: Path):
    with pymupdf.open() as result:
        for source in sources:
            with pymupdf.open(source) as document:
                result.insert_pdf(document)
        result.save(destination, garbage=4, deflate=True)

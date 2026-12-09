from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from math import ceil, isfinite, sqrt
from pathlib import Path
import re
from statistics import median
from threading import Lock

import pymupdf as fitz

from .math_guard import to_latex
from .table_figure import table_markdown


SNIP_DPI = 220
MAX_OCR_PIXELS = 12_000_000
MAX_IMAGE_BYTES = 24 * 1024 * 1024
_OCR_LOCK = Lock()
_ENGINE = None


class OCRUnavailable(RuntimeError):
    pass


class OCRInputError(ValueError):
    pass


@dataclass(frozen=True)
class OCRLine:
    bbox: tuple[float, float, float, float]
    text: str

    @property
    def height(self):
        return self.bbox[3] - self.bbox[1]

    @property
    def center_y(self):
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def center_x(self):
        return (self.bbox[0] + self.bbox[2]) / 2


def normalize_image(data: bytes) -> bytes:
    """Validate and normalize screenshot input before local OCR or a Vision call."""
    if not data:
        raise OCRInputError("Upload a readable screenshot or image")
    if len(data) > MAX_IMAGE_BYTES:
        raise OCRInputError("OCR image upload is larger than 24 MiB")
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        # A selected Vision provider also works without the local OCR extra.
        with fitz.open(stream=data) as document:
            if (document.metadata or {}).get("format") != "Image" or document.page_count != 1:
                raise OCRInputError("Upload a readable screenshot or image")
            page = document[0]
            if page.rect.get_area() > MAX_OCR_PIXELS:
                raise OCRInputError("OCR input contains too many pixels")
            return page.get_pixmap(annots=False).tobytes("png")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > MAX_OCR_PIXELS:
                raise OCRInputError("OCR input contains too many pixels")
            normalized = ImageOps.exif_transpose(image).convert("RGBA")
            background = Image.new("RGB", normalized.size, "white")
            background.paste(normalized, mask=normalized.getchannel("A"))
            output = BytesIO()
            background.save(output, format="PNG")
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise OCRInputError("Upload a readable screenshot or image") from error


def normalized_clip(bounds: fitz.Rect, box: tuple[float, float, float, float]) -> fitz.Rect:
    x0, y0, x1, y1 = box
    if not all(isfinite(value) for value in box) or not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise OCRInputError("Draw a non-empty region inside the PDF page")
    return fitz.Rect(
        bounds.x0 + x0 * bounds.width, bounds.y0 + y0 * bounds.height,
        bounds.x0 + x1 * bounds.width, bounds.y0 + y1 * bounds.height,
    )


def render_pdf_region(pdf_path: Path, page_no: int, box: tuple[float, float, float, float]) -> bytes:
    with fitz.open(pdf_path) as document:
        if not 1 <= page_no <= document.page_count:
            raise OCRInputError("Select a PDF page that exists")
        page = document[page_no - 1]
        # Workbench sends normalized coordinates in unrotated space; map them into
        # displayed orientation so rotated pages still render upright for OCR/Vision.
        unrotated = page.rect * page.derotation_matrix
        clip = normalized_clip(unrotated, box) * page.rotation_matrix
        scale = SNIP_DPI / 72
        if ceil(clip.width * scale + 1) * ceil(clip.height * scale + 1) > MAX_OCR_PIXELS:
            raise OCRInputError("Select a smaller PDF region for 220 DPI OCR")
        return page.get_pixmap(dpi=SNIP_DPI, clip=clip, alpha=False, annots=False).tobytes("png")


def _local_engine():
    global _ENGINE
    if _ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except (ImportError, OSError) as error:
            raise OCRUnavailable("Local OCR is unavailable. Install the project's OCR extra or select a Vision provider.") from error
        _ENGINE = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    return _ENGINE


def _recognize_formula_line(engine, data):
    from PIL import Image, ImageOps, ImageStat

    with Image.open(BytesIO(data)) as image:
        gray = image.convert("L")
        if ImageStat.Stat(gray).median[0] >= 128:
            gray = ImageOps.invert(gray)
        ink = gray.point(lambda value: 255 if value > 50 else 0)
        bounds = ink.getbbox()
        if bounds is None:
            return None
        x0, y0, x1, y1 = bounds
        if x1 - x0 < (y1 - y0) * 1.6:
            return None
        _, occupied_rows = ink.crop(bounds).getprojection()
        gap = max((sum(1 for _ in run) for occupied, run in groupby(occupied_rows) if not occupied), default=0)
        if gap > (y1 - y0) * 0.22:
            return None
        pad = max(4, int((y1 - y0) * 0.14))
        clip = (max(0, x0 - pad), max(0, y0 - pad), min(image.width, x1 + pad), min(image.height, y1 + pad))
        buf = BytesIO()
        image.crop(clip).save(buf, format="PNG")
    single, _ = engine(buf.getvalue(), use_det=False)
    if single and single[0][0].strip() and single[0][1] >= 0.50:
        return OCRLine(tuple(float(value) for value in bounds), single[0][0].strip())
    return None


def recognize_image(data: bytes, mode: str = "text") -> list[OCRLine]:
    with _OCR_LOCK:
        engine = _local_engine()
        if mode == "formula" and (line := _recognize_formula_line(engine, data)):
            return [line]
        result, _ = engine(data)

    lines = []
    for corners, text, _confidence in result or []:
        text = text.strip()
        if not text or len(corners) < 4:
            continue
        xs, ys = zip(*corners)
        lines.append(OCRLine((float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))), text))
    return lines


def recognize_page(page: fitz.Page) -> list[OCRLine]:
    """Run the lazy OCR engine on one scanned page, returning unrotated point boxes."""
    rotation = page.rotation
    if rotation:
        page.set_rotation(0)
    try:
        bounds = page.rect
        dpi = min(200, max(1, int(72 * sqrt(MAX_OCR_PIXELS / bounds.get_area()))))
        pixmap = page.get_pixmap(dpi=dpi, alpha=False, annots=False)
        width, height = pixmap.width, pixmap.height
        data = pixmap.tobytes("png")
        del pixmap
    finally:
        if rotation:
            page.set_rotation(rotation)

    scale_x = bounds.width / width
    scale_y = bounds.height / height
    lines = []
    for line in recognize_image(data):
        x0, y0, x1, y1 = line.bbox
        box = fitz.Rect(
            x0 * scale_x + bounds.x0, y0 * scale_y + bounds.y0,
            x1 * scale_x + bounds.x0, y1 * scale_y + bounds.y0,
        ) & bounds
        if not box.is_empty:
            lines.append(OCRLine(tuple(box), line.text))
    return lines


def _group_rows(lines: list[OCRLine]) -> list[list[OCRLine]]:
    tolerance = max(3.0, median(line.height for line in lines) * 0.62)
    groups: list[list[OCRLine]] = []
    for line in sorted(lines, key=lambda item: item.center_y):
        if groups and abs(line.center_y - median(item.center_y for item in groups[-1])) <= tolerance:
            groups[-1].append(line)
        else:
            groups.append([line])
    return [sorted(group, key=lambda item: item.bbox[0]) for group in groups]


def _table_rows(lines: list[OCRLine]) -> list[list[str]]:
    groups = _group_rows(lines)
    guide = max(groups, key=len)
    columns = sorted(line.center_x for line in guide)
    rows = []
    for group in groups:
        cells = [""] * len(columns)
        for line in group:
            index = min(range(len(columns)), key=lambda column: abs(columns[column] - line.center_x))
            cells[index] = " ".join(filter(None, (cells[index], line.text)))
        rows.append(cells)
    return rows


def formula_latex(text: str) -> str:
    """Preserve existing TeX and normalize common linear OCR math syntax."""
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        inner = text[3:-3]
        if "\n" in inner:
            inner = inner.partition("\n")[2]
        text = inner.strip()
    for opening, closing in (("$$", "$$"), (r"\[", r"\]"), (r"\(", r"\)"), ("$", "$")):
        if text.startswith(opening) and text.endswith(closing) and len(text) > len(opening) + len(closing):
            text = text[len(opening):-len(closing)].strip()
            break
    text = " ".join(to_latex(" ".join(text.split())).split())
    return re.sub(r"(?<=[\w}\)])([_^])\s*([+-]?\d+)(?!\d)", r"\1{\2}", text)


def format_recognition(lines: list[OCRLine], mode: str) -> tuple[str, str]:
    if not lines:
        return "", ""
    text = "\n".join(" ".join(line.text for line in group) for group in _group_rows(lines))
    if mode == "formula":
        return formula_latex(text), text
    if mode == "table":
        return "", table_markdown(_table_rows(lines))
    return "", text

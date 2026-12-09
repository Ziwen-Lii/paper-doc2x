import asyncio
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
import pymupdf as fitz
from starlette.datastructures import UploadFile

from ..exporters.common import restore
from ..parser.math_guard import protect_inline
from ..parser.ocr_optional import (
    MAX_IMAGE_BYTES, OCRInputError, OCRUnavailable, format_recognition, formula_latex,
    normalize_image, recognize_image, render_pdf_region,
)
from ..providers.base import BatchContext, Provider, ProviderError, TranslateItem
from ..translator.validator import validate_batch
from .routes_docs import require_document
from .routes_providers import build_provider, require_profile


router = APIRouter(prefix="/api/tools", tags=["OCR"])
OCRMode = Literal["text", "formula", "table"]


class OCROptions(BaseModel):
    mode: OCRMode = "text"
    provider_id: str | None = None
    model: str | None = Field(default=None, max_length=120)


class OCRRegion(OCROptions):
    doc_id: str
    page_no: int = Field(ge=1)
    normalized_bbox: tuple[float, float, float, float]


class OCRResult(BaseModel):
    latex: str = ""
    markdown: str = ""
    translated_md: str = ""


async def _region_image(request: Request) -> tuple[OCROptions, bytes, str, str]:
    options = OCRRegion.model_validate(await request.json())
    database = request.app.state.database
    document = await require_document(database, options.doc_id)
    source = database.document_dir(document["id"]) / "source.pdf"
    if not source.is_file():
        raise HTTPException(status_code=404, detail="Original PDF is unavailable")
    try:
        image = await request.app.state.document_parser.run_pdf(
            render_pdf_region, source, options.page_no, options.normalized_bbox,
        )
    except (FileNotFoundError, fitz.FileNotFoundError, fitz.FileDataError) as error:
        raise HTTPException(status_code=404, detail="Original PDF is unavailable") from error
    return options, image, document["source_lang"], document["target_lang"]


async def _uploaded_image(request: Request) -> tuple[OCROptions, bytes, str, str]:
    async with request.form(max_files=1, max_fields=4) as form:
        upload = form.get("file") or form.get("image")
        if not isinstance(upload, UploadFile):
            raise HTTPException(status_code=422, detail="Upload an image as the file field")
        options = OCROptions.model_validate({
            key: form[key] for key in ("mode", "provider_id", "model") if key in form
        })
        data = await upload.read(MAX_IMAGE_BYTES + 1)
    image = await request.app.state.document_parser.run_pdf(normalize_image, data)
    return options, image, "en", "zh-CN"


async def _vision(provider: Provider, image: bytes, mode: OCRMode) -> tuple[OCRResult | None, str]:
    try:
        with TemporaryDirectory(prefix="paper-doc2x-ocr-") as directory:
            path = Path(directory) / "region.png"
            await asyncio.to_thread(path.write_bytes, image)
            async with asyncio.timeout(max(90, int(getattr(provider, "timeout", 90) or 90))):
                content = (await provider.vision_ocr(path, mode)).strip()
    except (ProviderError, ValueError, RuntimeError, TimeoutError) as error:
        return None, str(error)
    if not content:
        return None, "Vision provider returned empty OCR output."
    if mode == "formula":
        return OCRResult(latex=formula_latex(content), markdown=content), ""
    if content.startswith("```") and content.endswith("```"):
        if "\n" in content:
            content = content.partition("\n")[2].rpartition("```")[0].strip()
        else:
            content = content[3:-3].strip()
    return (OCRResult(markdown=content), "") if content else (None, "Vision provider returned empty OCR output.")


async def _translate(provider: Provider, result: OCRResult, mode: OCRMode, source_lang: str, target_lang: str):
    if mode == "formula" or not result.markdown:
        return
    protected, tokens = protect_inline(result.markdown, [])
    item = TranslateItem(id="ocr-region", type=mode, text=protected)
    context = BatchContext(source_lang=source_lang, target_lang=target_lang)
    with suppress(ProviderError, ValueError, RuntimeError, TimeoutError):
        async with asyncio.timeout(90):
            outputs = await provider.translate_batch([item], context)
        accepted, _ = validate_batch([item], outputs)
        if (cleaned := accepted.get(item.id)) and cleaned.strip():
            result.translated_md = restore(cleaned, tokens)


@router.post("/snip-ocr", response_model=OCRResult)
async def snip_ocr(request: Request):
    provider = None
    try:
        if request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            options, image, source_lang, target_lang = await _uploaded_image(request)
        else:
            options, image, source_lang, target_lang = await _region_image(request)

        result = None
        vision_error = ""
        if options.provider_id:
            profile = await require_profile(request.app.state.database, options.provider_id, include_secrets=True)
            if options.model and options.model.strip():
                profile = {**profile, "config": {**profile["config"], "model": options.model.strip()}}
            try:
                provider = build_provider(profile)
            except (ValueError, ProviderError) as error:
                raise HTTPException(status_code=400, detail="The selected OCR provider is not configured correctly") from error
            result, vision_error = await _vision(provider, image, options.mode)

        if result is None:
            try:
                lines = await asyncio.to_thread(recognize_image, image, options.mode)
            except OCRUnavailable as error:
                if vision_error:
                    raise HTTPException(status_code=422, detail=f"Vision OCR failed: {vision_error}") from error
                raise
            latex, markdown = format_recognition(lines, options.mode)
            if not markdown:
                detail = f"Vision OCR failed ({vision_error}) and local OCR found no text." if vision_error else "No readable text was detected in the selected region"
                raise HTTPException(status_code=422, detail=detail)
            result = OCRResult(latex=latex, markdown=markdown)
        if provider is not None:
            await _translate(provider, result, options.mode, source_lang, target_lang)
        return result
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors(include_url=False, include_context=False, include_input=False)) from error
    except OCRUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except (OCRInputError, fitz.FileDataError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    finally:
        if provider is not None:
            with suppress(Exception):
                await provider.aclose()

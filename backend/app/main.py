from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api.routes_chat import router as chat_router
from .api.routes_docs import DocumentParser, router as documents_router
from .api.routes_exports import router as exports_router
from .api.routes_glossary import router as glossary_router
from .api.routes_jobs import job_error_handler, router as jobs_router
from .api.routes_ocr import router as ocr_router
from .api.routes_pdf_tools import router as pdf_tools_router
from .api.routes_providers import build_provider, require_profile, router as providers_router, with_model_override
from .config import FRONTEND_DIST, data_path
from .db.database import Database
from .translator.job_runner import JobError, JobRunner


@asynccontextmanager
async def lifespan(app: FastAPI):
    database = Database(data_path())
    await database.initialize()
    app.state.database = database
    parser = app.state.document_parser = DocumentParser(database)

    async def resolve_provider(provider_id: str, model_override: str | None = None):
        profile = await require_profile(database, provider_id, include_secrets=True)
        return build_provider(with_model_override(profile, model_override))

    runner = app.state.job_runner = JobRunner(database, resolve_provider)
    try:
        await parser.restart_incomplete()
        await runner.startup()
        yield
    finally:
        await runner.close()
        await parser.close()


app = FastAPI(title="Paper Doc2X", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "::1"])
app.add_exception_handler(JobError, job_error_handler)


@app.middleware("http")
async def protect_local_api(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and request.method not in {"GET", "HEAD", "OPTIONS"}:
        try:
            browser = urlsplit(origin)
            valid = browser.scheme in {"http", "https"} and browser.hostname in {"127.0.0.1", "localhost", "::1"}
        except ValueError:
            valid = False
        if not valid:
            return JSONResponse(status_code=403, content={"detail": "This API accepts requests from the local app."})
    return await call_next(request)


@app.get("/api/health")
async def health():
    return {"status": "ok"}


app.include_router(documents_router)
app.include_router(providers_router)
app.include_router(jobs_router)
app.include_router(glossary_router)
app.include_router(exports_router)
app.include_router(pdf_tools_router)
app.include_router(chat_router)
app.include_router(ocr_router)

if (FRONTEND_DIST / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="frontend_assets")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(FRONTEND_DIST / "index.html")

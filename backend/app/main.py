"""FastAPI application entry point."""

import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode, error_response

app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

# --- CORS ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- Global exception handler for BusinessError ---
@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError):
    return error_response(
        request=request,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


# --- Health check ---
@app.get("/api/v1/health")
async def health_check():
    return {"status": "ok"}


# --- Parsed question images ---
# Deliberately narrow: only MinerU-extracted images are public. Mounting the
# whole storage dir would also expose uploaded source documents.
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


@app.get("/api/v1/storage/{file_id}/mineru_output/images/{image_name}")
async def get_parse_image(file_id: uuid.UUID, image_name: str):
    images_dir = (settings.STORAGE_ROOT / str(file_id) / "mineru_output" / "images").resolve()
    target = (images_dir / image_name).resolve()
    if (
        target.parent != images_dir
        or target.suffix.lower() not in _IMAGE_SUFFIXES
        or not target.is_file()
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Image not found")
    return FileResponse(target)


@app.get("/api/v1/storage/{file_id}/mineru_output/pages/{image_name}")
async def get_parse_page_image(file_id: uuid.UUID, image_name: str):
    pages_dir = (settings.STORAGE_ROOT / str(file_id) / "mineru_output" / "pages").resolve()
    target = (pages_dir / image_name).resolve()
    if (
        target.parent != pages_dir
        or target.suffix.lower() not in _IMAGE_SUFFIXES
        or not target.is_file()
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Page image not found")
    return FileResponse(target)


# --- Default taxonomy seed ---
@app.on_event("startup")
def seed_default_taxonomy():
    from app.database import SyncSessionLocal
    from app.services.classification_service import ensure_default_taxonomy

    with SyncSessionLocal() as session:
        ensure_default_taxonomy(session)


# --- Mount routers ---
from app.api import files, tasks, drafts, questions, topics  # noqa: E402

app.include_router(files.router, prefix="/api/v1")
app.include_router(tasks.router, prefix="/api/v1")
app.include_router(drafts.router, prefix="/api/v1")
app.include_router(questions.router, prefix="/api/v1")
app.include_router(topics.router, prefix="/api/v1")

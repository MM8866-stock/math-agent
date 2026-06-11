"""FastAPI application entry point."""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.utils.errors import BusinessError, error_response

app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

# --- Mount Static Files for images ---
app.mount("/api/v1/storage", StaticFiles(directory="storage"), name="storage")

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

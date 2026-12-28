"""
FastAPI app principal. Modular routers.
Última mod: 2026-04-17 09:03 | Changes: Init app, CORS, DB deps, v1 routers.
"""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
import logging

from src.core.config import get_settings
from src.core.database import engine, init_db
from src.core.health import database_is_ready
from src.core.slash_middleware import SlashNormalizeMiddleware
from src.api.router import api_router

settings = get_settings()
logger = logging.getLogger(__name__)


def _conditional_log(msg: str, level: int = logging.WARNING) -> None:
    """Log only in local environment."""
    if settings.is_local:
        logger.log(level, msg)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # DB init on startup (dev)
    try:
        await init_db()
    except Exception as exc:
        # Allow API startup even if DB is temporarily unavailable.
        _conditional_log(f"Database init skipped during startup: {exc}")

    # Pre-carga del motor de escaneo: los modelos ONNX de RapidOCR tardan
    # segundos en cargar y no deben hacerlo en el primer request de la garita.
    if settings.SCAN_ENABLED:
        try:
            from starlette.concurrency import run_in_threadpool

            from src.services.scanning.ocr import build_ocr_engine

            await run_in_threadpool(build_ocr_engine)
        except Exception as exc:
            _conditional_log(f"OCR engine warm-up skipped: {exc}")

    # Guarda del broadcaster in-process (F3.5): el broadcast de WS vive en la
    # memoria de ESTE proceso. Con más de un worker cada proceso tendría su
    # propio set de conexiones y los eventos no cruzarían entre workers.
    import os

    workers_env = os.environ.get("UVICORN_WORKERS") or os.environ.get("WEB_CONCURRENCY") or "1"
    try:
        if int(workers_env) > 1:
            logger.warning(
                "Workers=%s > 1 con broadcaster in-process: los eventos WS solo "
                "llegarán a las conexiones de cada worker. Migra a LISTEN/NOTIFY "
                "(interfaz Broadcaster) o despliega con 1 worker.",
                workers_env,
            )
    except ValueError:
        pass

    yield


# Documentación interactiva solo en local; en producción no se expone.
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    docs_url="/docs" if settings.is_local else None,
    redoc_url="/redoc" if settings.is_local else None,
    openapi_url="/openapi.json" if settings.is_local else None,
    lifespan=lifespan,
)
app.add_middleware(SlashNormalizeMiddleware)

# CORS (frontend React)
# Parsear ALLOWED_ORIGINS: soporta JSON ["a","b"] o CSV a,b,c
import json as _json

_raw = settings.ALLOWED_ORIGINS
logger.warning(f"[CORS] Raw ALLOWED_ORIGINS value: '{_raw}'")

if _raw.strip().startswith("["):
    try:
        _origins: list[str] = _json.loads(_raw)
        logger.warning(f"[CORS] Parseado como JSON: {_origins}")
    except Exception as e:
        logger.error(f"[CORS] Error parseando JSON: {e}")
        _origins = []
else:
    _origins = [o.strip() for o in _raw.split(",") if o.strip()]
    logger.warning(f"[CORS] Parseado como CSV: {_origins}")

logger.warning(f"[CORS] Orígenes finales ({len(_origins)}): {_origins}")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _cors_headers_for(origin: str | None) -> dict[str, str]:
    """Headers CORS para respuestas que no atraviesan CORSMiddleware.

    El 500 lo genera ServerErrorMiddleware, que vive por fuera del middleware
    CORS. Sin estos headers el browser reporta "blocked by CORS policy" y oculta
    el error real.
    """
    if not origin:
        return {}
    if "*" not in _origins and origin not in _origins:
        return {}
    headers = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
    if "*" not in _origins:
        headers["Access-Control-Allow-Credentials"] = "true"
    return headers


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """500 legible por el browser: JSON + headers CORS, con el detalle en el log."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        {"detail": "Error interno del servidor"},
        status_code=500,
        headers=_cors_headers_for(request.headers.get("origin")),
    )


# Health check (liveness: solo dice que el proceso está arriba)
@app.get("/health")
async def health():
    return {"status": "healthy", "version": settings.VERSION}


# Readiness: además comprueba que Postgres responde.
@app.get("/health/ready")
async def health_ready():
    if not await database_is_ready(engine):
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "error"},
        )
    return {"status": "ready", "database": "ok", "version": settings.VERSION}


# API v1
app.include_router(api_router, prefix=settings.API_V1_STR, tags=["v1"])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

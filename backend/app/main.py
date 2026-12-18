from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from . import sheet_sync
from .routers import areas, auth, images, tigers

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

if settings.secret_key in ("change-me-in-production", "") or len(settings.secret_key) < 32:
    if settings.cookie_secure:  # production setting: refuse to run with a weak key
        raise RuntimeError("Set ATR_SECRET_KEY to a long random value (see deploy/.env.example)")
    logging.getLogger("atr").warning("ATR_SECRET_KEY is weak or default: fine for development only")

app = FastAPI(title="Amrabad Tiger Reserve - Telangana : Tiger Stripes Database Management", version="0.1.0",
              description="Suggested matches only. Every identity is decided by trained biologists.")
app.include_router(auth.router)
app.include_router(images.router)
app.include_router(tigers.router)
app.include_router(areas.router)


@app.on_event("startup")
def _start_sheet_sync():
    sheet_sync.start()  # does nothing unless ATR_SHEET_SYNC_URL and ATR_SHEET_SYNC_KEY are set

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        # The browser must check for a newer page and app.js after each update (it still reuses its copy
        # when nothing changed), so staff never run an old app.js against a new server.
        resp.headers["Cache-Control"] = "no-cache"
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; script-src 'self'",
    )
    return resp


def _rss_mb() -> float | None:
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return None


@app.get("/api/health")
def health():
    from .pipeline import features
    return {"ok": True, "matcher": settings.matcher, "detector": settings.detector,
            "worker_memory_mb": _rss_mb(), "feature_cache": features.cache_info(),
            "website_sync": {k: v for k, v in sheet_sync.state.items()}}


@app.exception_handler(ValueError)
async def value_error(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


if FRONTEND.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

    @app.get("/")
    def index():
        return FileResponse(FRONTEND / "index.html")

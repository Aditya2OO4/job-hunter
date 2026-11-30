"""
Dashboard server.

    python run_dashboard.py          # http://127.0.0.1:8000

Serves the JSON API (app/api/routes.py) and the static single-page frontend
(app/web). It binds to loopback by default because it exposes your resume and
contact details; the guards below also stop other websites in your browser from
driving it (DNS rebinding / cross-site form posts).
"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes import router
from app.core.config import settings

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "job-hunter"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-src 'self'; "
    "object-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _allowed_hosts() -> list[str]:
    """Parse the comma-separated host allow-list from settings."""
    return [h.strip() for h in settings.dashboard_allowed_hosts.split(",") if h.strip()]


app = FastAPI(title="Job Hunter", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts())


@app.middleware("http")
async def guard(request: Request, call_next):
    """Reject unmarked writes and add security headers to responses."""
    # A custom header can't be set by a cross-site form post, and a cross-site
    # fetch carrying it triggers a CORS preflight that we never approve.
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        response = JSONResponse({"detail": "Missing or invalid X-Requested-With header"}, status_code=403)
    else:
        response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


app.include_router(router)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """Serve the single-page frontend."""
    return FileResponse(WEB_DIR / "index.html")
    

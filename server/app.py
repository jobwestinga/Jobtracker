"""The JobTracker API — the one authoritative writer.

Runs the same ``TrackerService`` the desktop app runs (``jobtracker.core`` and
``jobtracker.services`` import no Qt), so a rule like milestone-gated completion
or the sub-30-second stop is executed in exactly one place for every client.

Endpoint groups:
  /health           liveness, no auth
  /ops              the only write path — idempotent, uid-addressed
  /sync/pull        change feed for the desktop mirror
  /sync/integrity   row counts + hashes, so a client can detect drift
  /api/...          reads for the phone, including server-computed graphs
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from jobtracker.core.database import Database
from jobtracker.core.config import DB_PATH
from jobtracker.services.tracker_service import TrackerService

from . import feed, ops
from .dependencies import require_device
from .runtime import _lock, _state, svc
from .routes.context import api_active, api_context, router as context_router
from .routes.graphs import api_agenda, api_breakdown, _plot_window, router as graphs_router
from .routes.ops import OpBatch, OpRequest, apply_ops, known_ops, router as ops_router
from .routes.sessions import api_sessions_for_day, router as sessions_router
from .routes.sync import api_snapshot, sync_integrity, sync_pull, _raw_rows, router as sync_router
from .routes.weight import api_weight, router as weight_router

logger = logging.getLogger("jobtracker.server")


def build_state(db_path: Optional[str] = None) -> dict[str, Any]:
    database = Database(db_path or os.environ.get("JOBTRACKER_DB_PATH") or str(DB_PATH))
    feed.install(database.connection)
    # The server is an authority, not a timer-owning UI. Restarts must preserve
    # every client's unfinished timer; desktop recovery belongs to that client.
    service = TrackerService(database, device_id="server", recover=False)
    service._adopt_open_session(include_other_devices=True)
    logger.info("Server bound to %s", database.db_path)
    return {"db": database, "svc": service}


@asynccontextmanager
async def lifespan(app: FastAPI):
    _state.update(build_state())
    yield
    db = _state.get("db")
    if db is not None:
        db.connection.close()


# No interactive docs or published schema: the API is private and its only
# clients ship with it, so these would only describe it to whoever reaches it.
app = FastAPI(title="JobTracker API", version="1.0.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
# Compress large snapshots; small replies stay plain.
app.add_middleware(GZipMiddleware, minimum_size=1024)


# The phone apps load only their own files and talk only to this server. The
# policy keeps an injected script or a framing page away from the device token.
# WebKit reports the internal styling of a <select> built through innerHTML as
# an inline style attribute, so attributes stay allowed; <style> elements,
# scripts and every network destination remain limited to this server.
CONTENT_SECURITY_POLICY = "; ".join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "style-src-attr 'unsafe-inline'",
    "img-src 'self'",
    "connect-src 'self'",
    "font-src 'self'",
    "manifest-src 'self'",
    "worker-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))


@app.middleware("http")
async def private_data_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/api/", "/sync/", "/ops/")) or request.url.path == "/ops":
        response.headers["Cache-Control"] = "no-store"
        vary = [value.strip() for value in response.headers.get("Vary", "").split(",") if value.strip()]
        if "authorization" not in {value.lower() for value in vary}:
            vary.append("Authorization")
        response.headers["Vary"] = ", ".join(vary)
    elif request.url.path.endswith((".js", ".css", ".html", ".webmanifest", "/")):
        response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.exception_handler(ops.OpError)
async def _op_error_handler(_request, exc: ops.OpError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.get("/health")
def health() -> dict:
    ready = _state.get("svc") is not None
    return {"status": "ok" if ready else "starting", "version": app.version}


# Keep explicit registration and endpoint compatibility aliases above. Routers
# must precede the final root mount, which would otherwise shadow the API.
for router in (ops_router, sync_router, context_router, graphs_router, sessions_router, weight_router):
    app.include_router(router)


def web_release(web_dir: Path) -> tuple[str, dict[str, str]]:
    """The name of this release and a digest per path. A phone saves only matching files."""
    release = hashlib.sha256(CONTENT_SECURITY_POLICY.encode())
    digests = {}
    for path in sorted(web_dir.rglob("*")):
        name = f"/{path.relative_to(web_dir).as_posix()}"
        if path.is_file() and not path.is_symlink() and "/." not in name:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            release.update(f"{name}\0{digest}\0".encode())
            # A folder answers with its index.html.
            digests[name] = digests[name.removesuffix("index.html")] = digest
    return f"jobtracker-v{release.hexdigest()[:16]}", digests


def _mount_web() -> None:
    """Serve the phone app from this same server.

    Mounted last, after every API route, because a mount at "/" would otherwise
    swallow them. The app is static files only — no build step, nothing to
    install — so deploying it is the same rsync that ships the server.
    """
    web_dir = Path(__file__).resolve().parent.parent / "web"
    if not web_dir.is_dir():
        logger.warning("No web/ directory next to the server; phone app not served")
        return

    # Fixed at startup: a deploy restarts the server after its files are complete.
    version, digests = web_release(web_dir)
    worker = (web_dir / "sw.js").read_text(encoding="utf-8")
    worker = worker.replace('"jobtracker-source"', f'"{version}"', 1)
    worker = worker.replace("const DIGESTS = {};", f"const DIGESTS = {json.dumps(digests)};", 1)

    @app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
    def service_worker() -> Response:
        return Response(worker, media_type="text/javascript")

    app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    logger.info("Serving the phone app from %s", web_dir)


# Registered last on purpose: a mount at "/" shadows anything added after it.
_mount_web()

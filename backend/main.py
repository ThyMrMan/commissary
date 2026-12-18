"""Commissary v2 FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from backend import __version__
from backend.api import auth as auth_api
from backend.api import discover as discover_api
from backend.api import downloads as downloads_api
from backend.api import library as library_api
from backend.api import requests as requests_api
from backend.api import settings as settings_api
from backend.auth import set_session_cookie
from backend.clients.plex import PlexClient
from backend.clients.prowlarr import ProwlarrClient
from backend.clients.qbittorrent import QBittorrentClient
from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.config import RuntimePaths, SettingsStore
from backend.crypto import CryptoBox
from backend.db import Database
from backend.engine.events import EventBus
from backend.engine.scheduler import Scheduler

_STATIC_DIR = Path(__file__).with_name("static")


def _configure_logging() -> None:
    logger = logging.getLogger("commissary")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def create_app(
    paths: RuntimePaths | None = None, *, start_scheduler: bool = True
) -> FastAPI:
    _configure_logging()
    rt_paths = paths or RuntimePaths.from_env()
    db = Database(rt_paths.db_path)
    crypto = CryptoBox(rt_paths.key_path)
    settings = SettingsStore(db, crypto)
    events = EventBus()

    tmdb = TMDBClient(settings, db)
    tvdb = TVDBClient(settings, db)
    prowlarr = ProwlarrClient(settings)
    qbit = QBittorrentClient(settings)
    plex = PlexClient(settings)
    scheduler = Scheduler(db, settings, tmdb, tvdb, prowlarr, qbit, plex, events)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await qbit.close()

    app = FastAPI(title="Commissary v2", version=__version__, lifespan=lifespan)
    app.state.paths = rt_paths
    app.state.db = db
    app.state.crypto = crypto
    app.state.settings = settings
    app.state.events = events
    app.state.tmdb = tmdb
    app.state.tvdb = tvdb
    app.state.prowlarr = prowlarr
    app.state.qbit = qbit
    app.state.plex = plex
    app.state.scheduler = scheduler

    @app.middleware("http")
    async def _sliding_session_middleware(request: Request, call_next):
        response = await call_next(request)
        uid = getattr(request.state, "refresh_session_uid", None)
        if uid is not None and "set-cookie" not in {k.lower() for k in response.headers.keys()}:
            set_session_cookie(
                response,
                crypto,
                settings,
                int(uid),
                is_https=request.url.scheme == "https",
            )
        return response

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "version": __version__}

    # Unregister any legacy SoulSync v1 PWA service worker cached on the same domain
    @app.get("/sw.js")
    async def unregister_legacy_sw():
        js = (
            "self.addEventListener('install',()=>self.skipWaiting());"
            "self.addEventListener('activate',e=>e.waitUntil("
            "caches.keys().then(ks=>Promise.all(ks.map(k=>caches.delete(k))))"
            ".then(()=>self.registration.unregister())"
            ".then(()=>self.clients.matchAll()).then(cs=>cs.forEach(c=>c.navigate(c.url)))"
            "));"
        )
        return Response(content=js, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    app.include_router(auth_api.router)
    app.include_router(discover_api.router)
    app.include_router(requests_api.router)
    app.include_router(library_api.router)
    app.include_router(downloads_api.router)
    app.include_router(settings_api.router)

    # Serve built React SPA if present
    if (_STATIC_DIR / "index.html").is_file():
        assets_dir = _STATIC_DIR / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str):
            if full_path.startswith("api/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = _STATIC_DIR / full_path
            if full_path and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(_STATIC_DIR / "index.html"))

    return app


app = create_app()

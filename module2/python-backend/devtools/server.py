"""Standalone local viewer. Never mounted in studio.api."""
import os
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from studio.auth import DEMO_ID
from studio.db import Problem, database, rows
from .routes import Owner, router


@asynccontextmanager
async def lifespan(app):
    engine, app.state.sessions = database()
    app.state.owner = UUID(os.environ.get("DIAGNOSTIC_OWNER",str(DEMO_ID)))
    app.state.dev_key = token_urlsafe(32)
    path = Path("/tmp/diagnostics.key")
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as handle:
        handle.write(app.state.dev_key)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
        await engine.dispose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)


@app.exception_handler(Problem)
async def problem(request: Request, error: Problem):
    return JSONResponse({"detail":error.detail},status_code=error.status)


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/graphs")
async def graphs(request: Request, owner: Owner):
    async with request.app.state.sessions() as db:
        return await rows(db, """SELECT id,title FROM v1_graph WHERE owner_user_id=:owner
            AND deleted_at IS NULL ORDER BY title,id""",owner=owner)


app.mount("/",StaticFiles(directory="/viewer",html=True,check_dir=False))

import argparse
import asyncio
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from . import api, auth
from .db import connect, initialize

DEFAULT_STATIC = Path(__file__).resolve().parents[2] / "app" / "dist"
UPLOAD_MAX = 65 * 1024 * 1024
JSON_MAX = 128 * 1024


class WebApp(StaticFiles):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True, check_dir=False)

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path.split("/", 1)[0] in {"api", "rest", "health"}:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404 and "." not in path.rsplit("/", 1)[-1]:
                response = await super().get_response("index.html", scope)
            else:
                raise
        if response.status_code == 200:
            hashed = Path(path).parts[:1] == ("assets",)
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if hashed else "no-cache"
            )
        return response


def data_directory() -> Path:
    return Path(os.environ.get("JAMS_DATA", "./data")).resolve()


def create_app(
    *,
    data_dir: Path | None = None,
    static_dir: Path | None = None,
    staging_dir: Path | None = None,
    run_worker: bool = True,
) -> FastAPI:
    from . import ingest, rematch, subsonic

    data = (data_dir or data_directory()).resolve()
    static = (static_dir or Path(os.environ.get("JAMS_STATIC", DEFAULT_STATIC))).resolve()
    staging = (staging_dir or Path(os.environ.get("JAMS_STAGING_DIR", data / "staging"))).resolve()
    public_origin = os.environ.get("JAMS_PUBLIC_ORIGIN")
    if public_origin:
        parsed = urlsplit(public_origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("JAMS_PUBLIC_ORIGIN must be the site's origin")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        initialize(app.state.db_path)
        with closing(connect(app.state.db_path)) as db:
            ingest.initialize(db)
        if not run_worker:
            yield
            return
        stop = asyncio.Event()
        worker = asyncio.create_task(ingest.run_ingest(app.state.db_path, data, staging, stop))
        try:
            yield
        finally:
            stop.set()
            await worker

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.data_dir = data
    app.state.db_path = data / "jams.sqlite3"
    app.state.public_origin = public_origin
    app.state.upload_lock = asyncio.Lock()
    app.include_router(auth.router)
    app.include_router(api.router)
    app.include_router(rematch.router)
    app.include_router(subsonic.router)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.middleware("http")
    async def response_policy(request: Request, call_next) -> Response:
        path = request.url.path
        if request.method == "POST" and path.startswith("/api/"):
            limit = UPLOAD_MAX if path.rstrip("/") == "/api/submissions/upload" else JSON_MAX
            body_length = request.headers.get("content-length")
            if body_length is None and request.headers.get("transfer-encoding"):
                return JSONResponse({"detail": "Content-Length is required"}, status_code=411)
            if body_length is not None and not (body_length.isascii() and body_length.isdecimal()):
                return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
            if body_length is not None and (len(body_length) > 12 or int(body_length) > limit):
                return JSONResponse({"detail": "Request body is too large"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    app.mount("/", WebApp(static))

    return app


def bootstrap_admin(db_path: Path, username: str, password: str) -> None:
    if not re.fullmatch(auth.USERNAME_PATTERN, username):
        raise ValueError(
            "Use 3–40 letters, digits, periods, hyphens or underscores for the username"
        )
    if not auth.PASSWORD_MIN <= len(password) <= auth.PASSWORD_MAX:
        raise ValueError(f"Use a password of {auth.PASSWORD_MIN}–{auth.PASSWORD_MAX} characters")
    db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    initialize(db_path)
    with closing(connect(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None:
            raise ValueError("The first account has already been created")
        db.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
            (username, auth.hash_password(password)),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage the JAMS server")
    commands = parser.add_subparsers(dest="command", required=True)
    bootstrap = commands.add_parser("bootstrap-admin", help="Create the first administrator")
    bootstrap.add_argument("username")
    args = parser.parse_args()
    password = getpass("Password: ")
    if password != getpass("Repeat password: "):
        parser.error("Passwords do not match")
    try:
        bootstrap_admin(data_directory() / "jams.sqlite3", args.username, password)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Administrator {args.username} created")


if __name__ == "__main__":
    main()
else:
    app = create_app()

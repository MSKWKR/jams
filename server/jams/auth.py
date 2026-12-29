import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta
from sqlite3 import Connection, IntegrityError, Row
from threading import BoundedSemaphore
from typing import Annotated
from urllib.parse import SplitResult, urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .db import DB

router = APIRouter(prefix="/api/auth")
COOKIE = "jams_session"
SESSION_DAYS = 14
USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,39}$"
PASSWORD_MIN = 12
PASSWORD_MAX = 256
DUMMY_PASSWORD_HASH = f"{'00' * 16}:{'00' * 32}"
PASSWORD_WORKERS = BoundedSemaphore(4)


class Credentials(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class Registration(Credentials):
    password: str = Field(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)
    invite: str = Field(min_length=1, max_length=256)


def future_date(days: int = 0) -> str:
    return (
        (datetime.now(UTC) + timedelta(days=days))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _scrypt(password: str, salt: bytes) -> bytes:
    if not PASSWORD_WORKERS.acquire(blocking=False):
        raise HTTPException(
            503, "Sign-in server is busy. Try again shortly.", headers={"Retry-After": "1"}
        )
    try:
        return hashlib.scrypt(
            password.encode(), salt=salt, n=2**15, r=8, p=3, dklen=32, maxmem=64 * 1024 * 1024
        )
    finally:
        PASSWORD_WORKERS.release()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_scrypt(password, salt).hex()}"


def verify_password(password: str, encoded: str) -> bool:
    salt, correct = encoded.split(":")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(correct))


def account(row: Row) -> dict:
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


def rate_limit(db: Connection, prefix: str, key: str, *, limit: int, seconds: int) -> None:
    now = int(time.time())
    window = now - now % seconds
    with db:
        db.execute("DELETE FROM rate_limits WHERE window < ?", (now - 86400,))
        row = db.execute(
            """
            INSERT INTO rate_limits (bucket, window, count) VALUES (?, ?, 1)
            ON CONFLICT (bucket, window) DO UPDATE SET count = count + 1
            RETURNING count
            """,
            (f"{prefix}:{key}", window),
        ).fetchone()
    if row["count"] > limit:
        raise HTTPException(
            429, "Too many requests", headers={"Retry-After": str(window + seconds - now)}
        )


def origin_key(origin: SplitResult) -> tuple[str, str | None, int | None]:
    default_port = {"http": 80, "https": 443}.get(origin.scheme)
    return origin.scheme, origin.hostname, origin.port if origin.port is not None else default_port


def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site request")
    if origin:
        public_origin = request.app.state.public_origin
        try:
            supplied = origin_key(urlsplit(origin))
            allowed = origin_key(urlsplit(public_origin or str(request.base_url)))
        except ValueError as exc:
            raise HTTPException(403, "Cross-site request") from exc
        if supplied != allowed:
            raise HTTPException(403, "Cross-site request")


def session_response(request: Request, response: Response, db: Connection, user: Row) -> dict:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at <= ?", (future_date(),))
    db.execute(
        "INSERT INTO sessions (token_hash, csrf, user_id, expires_at) VALUES (?, ?, ?, ?)",
        (digest(token), csrf, user["id"], future_date(SESSION_DAYS)),
    )
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        secure=secure_cookie(request),
        samesite="strict",
    )
    return {"user": account(user), "csrf": csrf}


def secure_cookie(request: Request) -> bool:
    public_origin = request.app.state.public_origin
    url = urlsplit(public_origin) if public_origin else request.url
    return url.scheme == "https" or url.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }


def session(request: Request, db: DB) -> Row:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Sign in to continue")
    user = db.execute(
        """
        SELECT users.*, sessions.csrf FROM sessions JOIN users ON users.id = sessions.user_id
        WHERE token_hash = ? AND expires_at > ? AND revoked_at IS NULL
        """,
        (digest(token), future_date()),
    ).fetchone()
    if user is None:
        raise HTTPException(401, "Sign in to continue")
    return user


Session = Annotated[Row, Depends(session)]


def writable_session(
    request: Request,
    db: DB,
    user: Session,
    x_csrf_token: Annotated[str | None, Header()] = None,
) -> Row:
    require_same_origin(request)
    if not x_csrf_token or not hmac.compare_digest(x_csrf_token.encode(), user["csrf"].encode()):
        raise HTTPException(403, "Invalid CSRF token")
    rate_limit(db, "mutation", str(user["id"]), limit=90, seconds=60)
    return user


Writer = Annotated[Row, Depends(writable_session)]


def admin(user: Writer) -> Row:
    if not user["is_admin"]:
        raise HTTPException(403, "Administrator access required")
    return user


Admin = Annotated[Row, Depends(admin)]


def _auth_rate_limit(request: Request, db: Connection) -> None:
    require_same_origin(request)
    host = request.client.host if request.client else "unknown"
    rate_limit(db, "auth-ip", host, limit=30, seconds=900)


@router.post("/login")
def login(payload: Credentials, request: Request, response: Response, db: DB) -> dict:
    _auth_rate_limit(request, db)
    rate_limit(db, "auth-user", payload.username.lower(), limit=15, seconds=900)
    user = db.execute(
        "SELECT * FROM users WHERE username = ? AND revoked_at IS NULL",
        (payload.username,),
    ).fetchone()
    password_hash = user["password_hash"] if user else DUMMY_PASSWORD_HASH
    if not verify_password(payload.password, password_hash) or user is None:
        raise HTTPException(401, "Invalid username or password")
    with db:
        return session_response(request, response, db, user)


@router.post("/register", status_code=201)
def register(payload: Registration, request: Request, response: Response, db: DB) -> dict:
    _auth_rate_limit(request, db)
    invite = digest(payload.invite)
    invite_query = """
        SELECT id FROM invites WHERE token_hash = ? AND used_at IS NULL
        AND revoked_at IS NULL AND expires_at > ?
    """
    if db.execute(invite_query, (invite, future_date())).fetchone() is None:
        raise HTTPException(400, "Invite is invalid or has expired")
    password_hash = hash_password(payload.password)
    with db:
        db.execute("BEGIN IMMEDIATE")
        invite_row = db.execute(invite_query, (invite, future_date())).fetchone()
        if invite_row is None:
            raise HTTPException(400, "Invite is invalid or has expired")
        try:
            user = db.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?) RETURNING *",
                (payload.username, password_hash),
            ).fetchone()
        except IntegrityError as exc:
            raise HTTPException(409, "Username is unavailable") from exc
        db.execute(
            "UPDATE invites SET used_at = ?, used_by = ? WHERE id = ?",
            (future_date(), user["id"], invite_row["id"]),
        )
        return session_response(request, response, db, user)


@router.post("/logout")
def logout(request: Request, response: Response, db: DB, user: Writer) -> dict:
    with db:
        db.execute(
            "DELETE FROM sessions WHERE token_hash = ? AND user_id = ?",
            (digest(request.cookies[COOKIE]), user["id"]),
        )
    response.delete_cookie(COOKIE, httponly=True, secure=secure_cookie(request), samesite="strict")
    return {"ok": True}

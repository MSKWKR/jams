import json
import logging
import secrets
from sqlite3 import Connection, Row
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.datastructures import UploadFile

from .auth import Admin, Session, Writer, account, digest, future_date
from .db import DB, media_path

router = APIRouter(prefix="/api")
log = logging.getLogger(__name__)
EntityId = Annotated[int, Path(ge=1, le=2**63 - 1)]
TrackId = Annotated[int, Field(ge=1, le=2**63 - 1)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Metadata = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class Name(BaseModel):
    name: Label


class PlaylistUpdate(BaseModel):
    name: Label | None = None
    track_ids: list[TrackId] | None = Field(default=None, max_length=500)


class InboxUpdate(BaseModel):
    status: Literal["pending", "kept", "dismissed"]


class SubscriptionUpdate(BaseModel):
    subscribed: bool


class Source(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class Review(BaseModel):
    action: Literal["approve", "unverified", "reject"]
    candidate_id: Annotated[str, Field(max_length=300)] | int | None = None
    title: Metadata | None = None
    artist: Metadata | None = None
    album: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    notes: str | None = Field(default=None, max_length=1000)


def rows(db: Connection, query: str, params: tuple = ()) -> list[dict]:
    return [dict(row) for row in db.execute(query, params)]


def tracks_state(db: Connection) -> list[dict]:
    result = rows(
        db,
        """
        SELECT id, title, artist, artist_id, album, duration, size, content_type, verified,
               added_at, genre, source_url, release_date, cover_path IS NOT NULL AS has_cover
        FROM tracks ORDER BY added_at DESC, id DESC
        """,
    )
    for track in result:
        track["verified"] = bool(track["verified"])
        track["has_cover"] = bool(track["has_cover"])
    return result


def playlists_state(db: Connection, user_id: int) -> list[dict]:
    playlists = {
        row["id"]: {"id": row["id"], "name": row["name"], "track_ids": []}
        for row in db.execute(
            "SELECT id, name FROM playlists WHERE user_id = ? ORDER BY id", (user_id,)
        )
    }
    for row in db.execute(
        """
        SELECT pt.playlist_id, pt.track_id FROM playlist_tracks AS pt
        JOIN playlists AS p ON p.id = pt.playlist_id
        WHERE p.user_id = ? ORDER BY pt.playlist_id, pt.position
        """,
        (user_id,),
    ):
        playlists[row["playlist_id"]]["track_ids"].append(row["track_id"])
    return list(playlists.values())


def admin_state(db: Connection, submissions: list[dict]) -> dict:
    return {
        "invites": rows(
            db,
            """
            SELECT id, created_at, expires_at, used_at, revoked_at, used_by
            FROM invites ORDER BY id DESC LIMIT 200
            """,
        ),
        "users": [
            {**account(row), "revoked_at": row["revoked_at"]}
            for row in db.execute("SELECT * FROM users ORDER BY username COLLATE NOCASE")
        ],
        "submissions": submissions,
    }


@router.get("/state")
def state(db: DB, user: Session) -> dict:
    from .ingest import serialize_submission

    user_id = user["id"]
    with db:
        db.execute("BEGIN")
        submissions = []
        admin_submissions = []
        if user["is_admin"]:
            for row in db.execute(
                """
                SELECT s.*, u.username, d.candidates_json FROM submissions AS s
                JOIN users AS u ON u.id = s.user_id
                LEFT JOIN ingestion_submissions AS d ON d.submission_id = s.id
                ORDER BY s.id DESC
                """
            ):
                submission = serialize_submission(row)
                admin_submissions.append({**submission, "username": row["username"]})
                if row["user_id"] == user_id:
                    submissions.append(submission)
        else:
            submissions = [
                serialize_submission(row)
                for row in db.execute(
                    """
                    SELECT s.*, d.candidates_json FROM submissions AS s
                    LEFT JOIN ingestion_submissions AS d ON d.submission_id = s.id
                    WHERE s.user_id = ? ORDER BY s.id DESC
                    """,
                    (user_id,),
                )
            ]
        return {
            "user": account(user),
            "csrf": user["csrf"],
            "artists": rows(
                db, "SELECT id, name, source_url FROM artists ORDER BY name COLLATE NOCASE"
            ),
            "tracks": tracks_state(db),
            "subscriptions": [
                row["artist_id"]
                for row in db.execute(
                    "SELECT artist_id FROM subscriptions WHERE user_id = ? ORDER BY artist_id",
                    (user_id,),
                )
            ],
            "inbox": rows(
                db,
                """
                SELECT track_id, status, added_at FROM inbox WHERE user_id = ?
                ORDER BY added_at DESC, track_id DESC
                """,
                (user_id,),
            ),
            "playlists": playlists_state(db, user_id),
            "submissions": submissions,
            "app_passwords": rows(
                db,
                """
                SELECT id, name, created_at FROM app_passwords
                WHERE user_id = ? AND revoked_at IS NULL ORDER BY id DESC
                """,
                (user_id,),
            ),
            "admin": admin_state(db, admin_submissions) if user["is_admin"] else None,
        }


@router.get("/tracks/{track_id}/cover")
def cover(track_id: EntityId, request: Request, db: DB, user: Session) -> FileResponse:
    row = db.execute("SELECT cover_path FROM tracks WHERE id = ?", (track_id,)).fetchone()
    path = media_path(request.app.state.data_dir, row["cover_path"] if row else None)
    if path is None:
        raise HTTPException(404, "Cover unavailable")
    supported_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".avif": "image/avif",
    }
    return FileResponse(path, media_type=supported_types.get(path.suffix.lower(), "image/jpeg"))


@router.post("/inbox/{track_id}")
def update_inbox(track_id: EntityId, payload: InboxUpdate, db: DB, user: Writer) -> dict:
    with db:
        if payload.status == "kept":
            result = db.execute(
                """
                INSERT INTO inbox (user_id, track_id, status)
                SELECT ?, id, 'kept' FROM tracks WHERE id = ?
                ON CONFLICT (user_id, track_id) DO UPDATE SET
                    status = excluded.status, updated_at = excluded.updated_at
                """,
                (user["id"], track_id),
            )
        else:
            result = db.execute(
                "UPDATE inbox SET status = ?, updated_at = ? WHERE user_id = ? AND track_id = ?",
                (payload.status, future_date(), user["id"], track_id),
            )
        if not result.rowcount:
            raise HTTPException(404, "Inbox entry unavailable")
    return {"ok": True}


@router.post("/artists/{artist_id}/subscription")
def subscribe(artist_id: EntityId, payload: SubscriptionUpdate, db: DB, user: Writer) -> dict:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM artists WHERE id = ?", (artist_id,)).fetchone() is None:
            raise HTTPException(404, "Artist unavailable")
        if payload.subscribed:
            existing = {
                row["artist_id"]
                for row in db.execute(
                    "SELECT artist_id FROM subscriptions WHERE user_id = ?", (user["id"],)
                )
            }
            if artist_id not in existing and len(existing) >= 50:
                raise HTTPException(409, "You already follow 50 artists")
            db.execute(
                "INSERT OR IGNORE INTO subscriptions (user_id, artist_id) VALUES (?, ?)",
                (user["id"], artist_id),
            )
            db.execute(
                """
                INSERT OR IGNORE INTO ingestion_polls (artist_id, due_at)
                SELECT id, 0 FROM artists WHERE id = ? AND source_url IS NOT NULL
                """,
                (artist_id,),
            )
        else:
            db.execute(
                "DELETE FROM subscriptions WHERE user_id = ? AND artist_id = ?",
                (user["id"], artist_id),
            )
    return {"ok": True}


@router.post("/artists/follow", status_code=201)
def follow(payload: Source, db: DB, user: Writer) -> dict:
    from .ingest import follow

    return follow(db, user["id"], payload.url)


@router.post("/playlists", status_code=201)
def create_playlist(payload: Name, db: DB, user: Writer) -> dict:
    with db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute(
            "SELECT count(*) FROM playlists WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        if count >= 50:
            raise HTTPException(409, "You already have 50 playlists")
        row = db.execute(
            "INSERT INTO playlists (name, user_id) VALUES (?, ?) RETURNING id, name",
            (payload.name, user["id"]),
        ).fetchone()
    return {**dict(row), "track_ids": []}


def own_playlist(db: Connection, playlist_id: int, user_id: int) -> Row:
    row = db.execute(
        "SELECT id, name FROM playlists WHERE id = ? AND user_id = ?",
        (playlist_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Playlist unavailable")
    return row


@router.post("/playlists/{playlist_id}")
def update_playlist(playlist_id: EntityId, payload: PlaylistUpdate, db: DB, user: Writer) -> dict:
    with db:
        db.execute("BEGIN IMMEDIATE")
        own_playlist(db, playlist_id, user["id"])
        db.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (future_date(), playlist_id))
        if payload.name is not None:
            db.execute("UPDATE playlists SET name = ? WHERE id = ?", (payload.name, playlist_id))
        if payload.track_ids is not None:
            existing = {
                row["id"]
                for row in db.execute(
                    "SELECT id FROM tracks WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(payload.track_ids),),
                )
            }
            if existing != set(payload.track_ids):
                raise HTTPException(404, "Track unavailable")
            previous = {
                row["track_id"]
                for row in db.execute(
                    "SELECT track_id FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,)
                )
            }
            db.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
            db.executemany(
                "INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?, ?, ?)",
                (
                    (playlist_id, track_id, position)
                    for position, track_id in enumerate(payload.track_ids)
                ),
            )
            db.executemany(
                """
                INSERT INTO inbox (user_id, track_id, status) VALUES (?, ?, 'kept')
                ON CONFLICT (user_id, track_id) DO UPDATE SET
                    status = excluded.status, updated_at = excluded.updated_at
                """,
                ((user["id"], track_id) for track_id in existing - previous),
            )
    return {"ok": True}


@router.post("/playlists/{playlist_id}/delete")
def delete_playlist(playlist_id: EntityId, db: DB, user: Writer) -> dict:
    with db:
        result = db.execute(
            "DELETE FROM playlists WHERE id = ? AND user_id = ?", (playlist_id, user["id"])
        )
        if not result.rowcount:
            raise HTTPException(404, "Playlist unavailable")
    return {"ok": True}


@router.post("/submissions", status_code=201)
def submit(payload: Source, db: DB, user: Writer) -> dict:
    from .ingest import submit

    return submit(db, user["id"], payload.url)


@router.post("/submissions/upload", status_code=201)
async def upload(request: Request, db: DB, user: Writer) -> dict:
    from .ingest import upload

    lock = request.app.state.upload_lock
    if lock.locked():
        raise HTTPException(503, "Another upload is in progress", headers={"Retry-After": "3"})
    async with lock, request.form(max_files=1, max_fields=2, max_part_size=4096) as form:
        if form.get("rights_confirmed") != "true":
            raise HTTPException(400, "Confirm that you have permission to share this file")
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "Choose a local audio file")
        source_url = form.get("source_url")
        if source_url is not None and (not isinstance(source_url, str) or len(source_url) > 2048):
            raise HTTPException(422, "Invalid source URL")
        return await upload(db, request.app.state.data_dir, user["id"], file, source_url)


@router.post("/admin/submissions/{submission_id}/review")
def review(submission_id: EntityId, payload: Review, request: Request, db: DB, user: Admin) -> dict:
    from .ingest import review

    return review(db, request.app.state.data_dir, submission_id, payload.model_dump())


@router.post("/admin/tracks/{track_id}/delete")
def delete_track(track_id: EntityId, request: Request, db: DB, user: Admin) -> dict:
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """
            UPDATE playlists SET updated_at = ?
            WHERE id IN (SELECT playlist_id FROM playlist_tracks WHERE track_id = ?)
            """,
            (future_date(), track_id),
        )
        result = db.execute(
            "DELETE FROM tracks WHERE id = ? RETURNING audio_path, cover_path", (track_id,)
        ).fetchone()
        if result is None:
            raise HTTPException(404, "Track unavailable")
    # Keep publication from reusing a content-addressed file between the check and unlink.
    with db:
        db.execute("BEGIN IMMEDIATE")
        for filename in {result["audio_path"], result["cover_path"]}:
            path = media_path(request.app.state.data_dir, filename)
            if path is None:
                continue
            referenced = db.execute(
                "SELECT 1 FROM tracks WHERE audio_path = ? OR cover_path = ? LIMIT 1",
                (filename, filename),
            ).fetchone()
            if not referenced:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning(
                        "Could not remove unreferenced media after deleting track %s", track_id
                    )
    return {"ok": True}


@router.post("/app-passwords", status_code=201)
def create_app_password(payload: Name, db: DB, user: Writer) -> dict:
    password = secrets.token_urlsafe(24)
    with db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute(
            "SELECT count(*) FROM app_passwords WHERE user_id = ? AND revoked_at IS NULL",
            (user["id"],),
        ).fetchone()[0]
        if count >= 10:
            raise HTTPException(409, "You already have 10 active app passwords")
        row = db.execute(
            """
            INSERT INTO app_passwords (name, user_id, password) VALUES (?, ?, ?)
            RETURNING id, name, created_at
            """,
            (payload.name, user["id"], password),
        ).fetchone()
    return {**dict(row), "password": password}


@router.post("/app-passwords/{password_id}/revoke")
def revoke_app_password(password_id: EntityId, db: DB, user: Writer) -> dict:
    with db:
        result = db.execute(
            """
            UPDATE app_passwords SET revoked_at = ?
            WHERE id = ? AND user_id = ? AND revoked_at IS NULL
            """,
            (future_date(), password_id, user["id"]),
        )
        if not result.rowcount:
            raise HTTPException(404, "App password unavailable")
    return {"ok": True}


@router.post("/admin/invites", status_code=201)
def create_invite(db: DB, user: Admin) -> dict:
    token = secrets.token_urlsafe(24)
    with db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute(
            """
            SELECT count(*) FROM invites WHERE used_at IS NULL AND revoked_at IS NULL
            AND expires_at > ?
            """,
            (future_date(),),
        ).fetchone()[0]
        if count >= 50:
            raise HTTPException(409, "There are already 50 active invites")
        row = db.execute(
            """
            INSERT INTO invites (token_hash, created_by, expires_at) VALUES (?, ?, ?)
            RETURNING id, created_at, expires_at, used_at, revoked_at
            """,
            (digest(token), user["id"], future_date(7)),
        ).fetchone()
    return {**dict(row), "token": token}


@router.post("/admin/invites/{invite_id}/revoke")
def revoke_invite(invite_id: EntityId, db: DB, user: Admin) -> dict:
    with db:
        result = db.execute(
            """
            UPDATE invites SET revoked_at = ?
            WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL
            """,
            (future_date(), invite_id),
        )
        if not result.rowcount:
            raise HTTPException(404, "Invite unavailable")
    return {"ok": True}


@router.post("/admin/users/{user_id}/revoke")
def revoke_user(user_id: EntityId, db: DB, user: Admin) -> dict:
    with db:
        revoked_at = future_date()
        result = db.execute(
            "UPDATE users SET revoked_at = ? WHERE id = ? AND is_admin = 0",
            (revoked_at, user_id),
        )
        if not result.rowcount:
            raise HTTPException(404, "Account unavailable")
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        db.execute(
            """
            UPDATE app_passwords SET revoked_at = ?
            WHERE user_id = ? AND revoked_at IS NULL
            """,
            (revoked_at, user_id),
        )
    return {"ok": True}

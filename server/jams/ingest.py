"""Catalog ingestion and staging. Only the server can access uploaded audio."""

import asyncio
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import time
from contextlib import ExitStack, closing, suppress
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import HTTPException, UploadFile

from . import audio_ingest as audio
from .db import connect, media_path
from .sources import canonical_source

log = logging.getLogger(__name__)
UPLOAD_DIR = "ingest"
CATALOG_DIR = "audio"
COVER_DIR = "covers"
STAGING_LIMIT = 512 * 1024
MAX_PENDING_UPLOADS = 20
DAILY_SUBMISSIONS = 10
MAX_FOLLOWS = 50
MAX_SOURCE_ARTISTS = 100
MAX_REMOTE_JOBS = 120
MAX_LIBRARY_BYTES = 100 * 1024**3
POLL_SECONDS = 6 * 60 * 60
REMOTE_JOB_MAX_AGE = 60 * 60
REVIEW_TTL = 30 * 24 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingestion_submissions (
    submission_id INTEGER PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
    source_url TEXT,
    upload_key TEXT,
    original_name TEXT,
    uploaded_at INTEGER,
    media_json TEXT,
    candidates_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ingestion_submission_url ON ingestion_submissions(source_url);
CREATE TABLE IF NOT EXISTS ingestion_polls (
    artist_id INTEGER PRIMARY KEY REFERENCES artists(id) ON DELETE CASCADE,
    due_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ingestion_jobs (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    submission_id INTEGER REFERENCES submissions(id) ON DELETE CASCADE,
    artist_id INTEGER REFERENCES artists(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    available_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ingestion_jobs_submission ON ingestion_jobs(submission_id);
CREATE UNIQUE INDEX IF NOT EXISTS ingestion_jobs_artist ON ingestion_jobs(artist_id);
CREATE TABLE IF NOT EXISTS ingestion_discoveries (
    artist_id INTEGER NOT NULL REFERENCES artists(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    discovered_at INTEGER NOT NULL,
    PRIMARY KEY (artist_id, url)
);
CREATE TABLE IF NOT EXISTS ingestion_identities (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    digest TEXT NOT NULL UNIQUE,
    fingerprint TEXT,
    recording_id TEXT,
    version TEXT NOT NULL,
    quality_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ingestion_fingerprint ON ingestion_identities(fingerprint);
CREATE INDEX IF NOT EXISTS ingestion_recording ON ingestion_identities(recording_id, version);
CREATE TABLE IF NOT EXISTS ingestion_track_sources (
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    PRIMARY KEY(track_id, url)
);
CREATE INDEX IF NOT EXISTS ingestion_track_source_url ON ingestion_track_sources(url);
"""


def initialize(db):
    db.executescript(SCHEMA)


def parse_source(url, allowed):
    try:
        source = canonical_source(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if source.kind not in allowed:
        raise HTTPException(422, "Enter a URL for " + ", ".join(allowed))
    return source


def charge(db, bucket, limit):
    now = int(time.time())
    window = now - now % 86400
    row = db.execute(
        "SELECT count FROM rate_limits WHERE bucket=? AND window=?", (bucket, window)
    ).fetchone()
    if row and row["count"] >= limit:
        return False
    db.execute(
        "INSERT INTO rate_limits(bucket,window,count) VALUES (?,?,1) "
        "ON CONFLICT(bucket,window) DO UPDATE SET count=count+1",
        (bucket, window),
    )
    return True


def serialize_submission(row):
    result = dict(row)
    candidates_json = result.pop("candidates_json", None)
    result["candidates"] = json.loads(candidates_json) if candidates_json else []
    return result


def get_submission(db, submission_id):
    return serialize_submission(
        db.execute(
            "SELECT submissions.*, ingestion_submissions.candidates_json FROM submissions "
            "LEFT JOIN ingestion_submissions ON ingestion_submissions.submission_id=submissions.id "
            "WHERE submissions.id=?",
            (submission_id,),
        ).fetchone()
    )


def enqueue(db, url, *, submission_id=None, artist_id=None, retry=0, delay=0):
    now = int(time.time())
    db.execute(
        "INSERT INTO "
        "ingestion_jobs(id,url,submission_id,artist_id,created_at,retry_count,available_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (uuid4().hex, url, submission_id, artist_id, now, retry, now + delay),
    )


def source_track(db, url):
    if not url:
        return None
    return db.execute(
        "SELECT t.* FROM tracks t LEFT JOIN ingestion_track_sources s ON s.track_id=t.id "
        "WHERE t.audio_path IS NOT NULL AND (s.url=? OR t.source_url=?) "
        "ORDER BY t.verified DESC,t.id LIMIT 1",
        (url, url),
    ).fetchone()


def insert_inbox(db, user_id, track_id):
    db.execute("INSERT OR IGNORE INTO inbox(user_id,track_id) VALUES (?,?)", (user_id, track_id))


def submit(db, user_id, url):
    source = parse_source(url, ("track", "album"))
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id FROM submissions WHERE user_id=? AND url=? "
            "AND (status IN ('pending','review','metadata-only') "
            "OR (status IN ('approved','unverified') AND track_id IS NOT NULL)) "
            "ORDER BY id DESC LIMIT 1",
            (user_id, source.url),
        ).fetchone()
        if existing:
            return get_submission(db, existing["id"])
        if not charge(db, f"ingest:submission:{user_id}", DAILY_SUBMISSIONS):
            raise HTTPException(429, "Daily submission limit reached")
        known = source_track(db, source.url)
        if (
            not known
            and db.execute("SELECT COUNT(*) FROM ingestion_jobs").fetchone()[0] >= MAX_REMOTE_JOBS
        ):
            raise HTTPException(503, "Source queue is full")
        cursor = db.execute(
            "INSERT INTO submissions(user_id,url,title,artist,album,status,track_id) VALUES "
            "(?,?,?,?,?,?,?)",
            (
                user_id,
                source.url,
                known["title"] if known else None,
                known["artist"] if known else None,
                known["album"] if known else None,
                ("approved" if known["verified"] else "unverified") if known else "pending",
                known["id"] if known else None,
            ),
        )
        if known:
            insert_inbox(db, user_id, known["id"])
        else:
            enqueue(db, source.url, submission_id=cursor.lastrowid)
        return get_submission(db, cursor.lastrowid)


def follow(db, user_id, url):
    source = parse_source(url, ("artist",))
    with db:
        db.execute("BEGIN IMMEDIATE")
        artist = db.execute("SELECT * FROM artists WHERE source_url=?", (source.url,)).fetchone()
        if (
            artist
            and db.execute(
                "SELECT 1 FROM subscriptions WHERE user_id=? AND artist_id=?",
                (user_id, artist["id"]),
            ).fetchone()
        ):
            return dict(artist)
        count = db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE user_id=?", (user_id,)
        ).fetchone()[0]
        if count >= MAX_FOLLOWS or not charge(db, f"ingest:follow:{user_id}", DAILY_SUBMISSIONS):
            raise HTTPException(429, "Artist follow limit reached")
        if artist is None:
            count = db.execute(
                "SELECT COUNT(*) FROM artists WHERE source_url IS NOT NULL"
            ).fetchone()[0]
            if count >= MAX_SOURCE_ARTISTS:
                raise HTTPException(429, "Artist source limit reached")
            name = source.key
            if db.execute("SELECT 1 FROM artists WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                name += f" ({source.service})"
            if db.execute("SELECT 1 FROM artists WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                name = source.url
            cursor = db.execute(
                "INSERT INTO artists(name,source_url) VALUES (?,?)", (name, source.url)
            )
            artist = {"id": cursor.lastrowid, "name": name, "source_url": source.url}
        db.execute(
            "INSERT INTO subscriptions(user_id,artist_id) VALUES (?,?)", (user_id, artist["id"])
        )
        db.execute(
            "INSERT OR IGNORE INTO ingestion_polls(artist_id,due_at) VALUES (?,0)", (artist["id"],)
        )
        return dict(artist)


async def upload(db, data_dir, user_id, upload_file: UploadFile, source_url=None):
    source = parse_source(source_url, ("track",)) if source_url else None
    url = source.url if source else None
    incoming = data_dir / UPLOAD_DIR
    incoming.mkdir(parents=True, exist_ok=True)
    upload_key = uuid4().hex
    output = incoming / upload_key
    filename = audio.clean_text(upload_file.filename or "", 200) or "Uploaded audio"
    size = 0
    committed = False
    try:
        with output.open("xb") as stream:
            while chunk := await upload_file.read(65536):
                size += len(chunk)
                if size > audio.MAX_AUDIO_BYTES:
                    raise HTTPException(413, "Audio exceeds 64 MiB")
                stream.write(chunk)
        if size == 0:
            raise HTTPException(422, "Choose a local audio file")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not charge(db, f"ingest:submission:{user_id}", DAILY_SUBMISSIONS):
                raise HTTPException(429, "Daily submission limit reached")
            pending = db.execute(
                "SELECT COUNT(*) FROM ingestion_submissions WHERE upload_key IS NOT NULL"
            ).fetchone()[0]
            if pending >= MAX_PENDING_UPLOADS:
                raise HTTPException(503, "Audio review queue is full")
            existing = None
            if url:
                existing = db.execute(
                    "SELECT id FROM submissions WHERE user_id=? AND url=? AND "
                    "status='metadata-only' "
                    "ORDER BY id DESC LIMIT 1",
                    (user_id, url),
                ).fetchone()
            if existing:
                submission_id = existing["id"]
                db.execute(
                    "UPDATE submissions SET status='pending',notes=NULL WHERE id=?",
                    (submission_id,),
                )
            else:
                cursor = db.execute(
                    "INSERT INTO submissions(user_id,url,title,status) VALUES (?,?,?,'pending')",
                    (user_id, url or "local upload", Path(filename).stem),
                )
                submission_id = cursor.lastrowid
            db.execute(
                "INSERT INTO ingestion_submissions("
                "submission_id,source_url,upload_key,original_name,uploaded_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(submission_id) DO UPDATE SET "
                "source_url=excluded.source_url,"
                "upload_key=excluded.upload_key,original_name=excluded.original_name,media_json=NULL,"
                "uploaded_at=excluded.uploaded_at,candidates_json='[]'",
                (submission_id, url, upload_key, filename, int(time.time())),
            )
        committed = True
        return get_submission(db, submission_id)
    finally:
        if not committed:
            output.unlink(missing_ok=True)


def queue_discovery(db):
    now = int(time.time())
    count = db.execute("SELECT COUNT(*) FROM ingestion_jobs").fetchone()[0]
    remaining = min(10, MAX_REMOTE_JOBS - count)
    if remaining <= 0:
        return
    rows = db.execute(
        "SELECT a.id,a.source_url FROM ingestion_polls p JOIN artists a ON a.id=p.artist_id "
        "WHERE p.due_at<=? AND a.source_url IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM subscriptions s JOIN users u ON u.id=s.user_id "
        "WHERE s.artist_id=a.id AND u.revoked_at IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM ingestion_jobs j WHERE j.artist_id=a.id) "
        "ORDER BY p.due_at LIMIT ?",
        (now, remaining),
    ).fetchall()
    for artist in rows:
        enqueue(db, artist["source_url"], artist_id=artist["id"])
        db.execute(
            "UPDATE ingestion_polls SET due_at=? WHERE artist_id=?",
            (now + POLL_SECONDS, artist["id"]),
        )


def crawler_metadata(entry):
    if not isinstance(entry, dict):
        return None
    try:
        source = canonical_source(entry.get("url"))
    except ValueError:
        return None
    if source.kind != "track":
        return None
    metadata = audio.clean_metadata({**entry, "youtube_title": source.service == "youtube"})
    if not metadata["title"]:
        return None
    if source.service == "youtube" and not metadata["artist"]:
        return None
    return source, metadata


def discovered_item(db, user_id, source, metadata, *, submission_id=None):
    track = source_track(db, source.url)
    reason = audio.nonsong(metadata)
    status = (
        ("approved" if track["verified"] else "unverified")
        if track
        else "rejected"
        if reason
        else "metadata-only"
    )
    fields = (
        source.url,
        metadata["title"],
        metadata["artist"],
        metadata["album"],
        status,
        reason,
        track["id"] if track else None,
    )
    if submission_id is None:
        if db.execute(
            "SELECT 1 FROM submissions WHERE user_id=? AND url=? "
            "AND (status NOT IN ('approved','unverified') OR track_id IS NOT NULL) LIMIT 1",
            (user_id, source.url),
        ).fetchone():
            if track:
                insert_inbox(db, user_id, track["id"])
            return
        cursor = db.execute(
            "INSERT INTO submissions(user_id,url,title,artist,album,status,notes,track_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (user_id, *fields),
        )
        submission_id = cursor.lastrowid
    else:
        db.execute(
            "UPDATE submissions SET url=?,title=?,artist=?,album=?,status=?,notes=?,track_id=? "
            "WHERE id=? AND status='pending'",
            (*fields, submission_id),
        )
    db.execute(
        "INSERT OR IGNORE INTO ingestion_submissions(submission_id,source_url,media_json) "
        "VALUES (?,?,?)",
        (submission_id, source.url, json.dumps(metadata)),
    )
    if track:
        insert_inbox(db, user_id, track["id"])


def process_result(db, job, result):
    db.execute("DELETE FROM ingestion_jobs WHERE id=?", (job["id"],))
    submission = None
    if job["submission_id"] is not None:
        submission = db.execute(
            "SELECT s.id,s.user_id FROM submissions s JOIN users u ON u.id=s.user_id "
            "WHERE s.id=? AND s.status='pending' AND u.revoked_at IS NULL",
            (job["submission_id"],),
        ).fetchone()
        if not submission:
            return
    if result.get("ok") is not True:
        if result.get("retry") is True and job["retry_count"] < 2:
            enqueue(
                db,
                job["url"],
                submission_id=job["submission_id"],
                artist_id=job["artist_id"],
                retry=job["retry_count"] + 1,
                delay=30 * 2 ** job["retry_count"],
            )
        elif submission:
            db.execute(
                "UPDATE submissions SET status='rejected',notes=? WHERE id=?",
                ("Source metadata unavailable", submission["id"]),
            )
        return
    parent = canonical_source(job["url"])
    entries = result.get("items")
    if not isinstance(entries, list):
        entries = []
    valid = []
    for entry in entries[:20]:
        item = crawler_metadata(entry)
        if item is None:
            continue
        source, metadata = item
        if (
            source.service != parent.service
            or (
                parent.service == "bandcamp"
                and source.key.split("/", 1)[0] != parent.key.split("/", 1)[0]
            )
            or (parent.kind == "track" and parent.url != source.url)
        ):
            continue
        valid.append((source, metadata))
    if submission:
        if parent.kind == "album" and valid:
            first = valid[0][1]
            db.execute(
                "UPDATE submissions SET status='metadata-only',title=?,artist=?,notes=? WHERE id=?",
                (
                    first["album"],
                    first["artist"],
                    "Album tracks are listed as separate submissions",
                    submission["id"],
                ),
            )
        elif not valid:
            db.execute(
                "UPDATE submissions SET status='rejected',notes=? WHERE id=?",
                ("Source contains no supported tracks", submission["id"]),
            )
        for index, (source, metadata) in enumerate(valid):
            discovered_item(
                db,
                submission["user_id"],
                source,
                metadata,
                submission_id=submission["id"] if parent.kind == "track" and index == 0 else None,
            )
        return
    artist_id = job["artist_id"]
    artist_name = audio.clean_text(result.get("artist"))
    if (
        artist_name
        and not db.execute(
            "SELECT 1 FROM artists WHERE name=? COLLATE NOCASE AND id<>?",
            (artist_name, artist_id),
        ).fetchone()
    ):
        db.execute("UPDATE artists SET name=? WHERE id=?", (artist_name, artist_id))
    subscribers = db.execute(
        "SELECT s.user_id FROM subscriptions s JOIN users u ON u.id=s.user_id "
        "WHERE s.artist_id=? AND u.revoked_at IS NULL",
        (artist_id,),
    ).fetchall()
    now = int(time.time())
    for source, metadata in valid:
        db.execute(
            "INSERT INTO ingestion_discoveries(artist_id,url,metadata_json,discovered_at) "
            "VALUES (?,?,?,?) "
            "ON CONFLICT(artist_id,url) DO UPDATE SET metadata_json=excluded.metadata_json",
            (artist_id, source.url, json.dumps(metadata), now),
        )
        for subscriber in subscribers:
            discovered_item(db, subscriber["user_id"], source, metadata)


def read_crawler_result(results, name):
    with suppress(FileNotFoundError):
        mode = os.stat(name, dir_fd=results, follow_symlinks=False).st_mode
        if not stat.S_ISREG(mode):
            os.unlink(name, dir_fd=results)
            return None
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=results)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            content = stream.read(STAGING_LIMIT + 1)
        if len(content) <= STAGING_LIMIT:
            with suppress(ValueError, RecursionError):
                decoded = json.loads(content)
                if isinstance(decoded, dict):
                    return decoded
        return {"ok": False, "retry": True}
    return None


def exchange_jobs(db, staging):
    staging.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    # The crawler shares this volume, so do all I/O relative to held directory descriptors.
    with ExitStack() as stack:
        root = os.open(staging, flags)
        stack.callback(os.close, root)
        directories = []
        for directory in ("pending", "results"):
            with suppress(FileExistsError):
                os.mkdir(directory, dir_fd=root)
            fd = os.open(directory, flags, dir_fd=root)
            stack.callback(os.close, fd)
            directories.append(fd)
        exchange_queues(db, *directories)


def exchange_queues(db, incoming, results):
    now = int(time.time())
    with db:
        db.execute("BEGIN IMMEDIATE")
        queue_discovery(db)
    active = db.execute("SELECT * FROM ingestion_jobs WHERE available_at<=?", (now,)).fetchall()
    for job in active:
        name = job["id"] + ".json"
        result = read_crawler_result(results, name)
        if result is not None or now - job["available_at"] > REMOTE_JOB_MAX_AGE:
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute(
                    "SELECT * FROM ingestion_jobs WHERE id=?", (job["id"],)
                ).fetchone()
                if current:
                    process_result(db, current, result or {"ok": False, "retry": True})
            for directory in (results, incoming):
                with suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=directory)
        else:
            try:
                os.stat(name, dir_fd=incoming, follow_symlinks=False)
            except FileNotFoundError:
                temporary = uuid4().hex + ".tmp"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                fd = os.open(temporary, flags, 0o600, dir_fd=incoming)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        json.dump({"url": job["url"]}, stream)
                    os.replace(temporary, name, src_dir_fd=incoming, dst_dir_fd=incoming)
                finally:
                    with suppress(FileNotFoundError):
                        os.unlink(temporary, dir_fd=incoming)
    cutoff = now - REMOTE_JOB_MAX_AGE * 2
    for directory in (incoming, results):
        for name in os.listdir(directory):
            if re.fullmatch(r"[a-f0-9]{32}\.(?:json|tmp)", name):
                with suppress(FileNotFoundError):
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if info.st_mtime < cutoff and not stat.S_ISDIR(info.st_mode):
                        os.unlink(name, dir_fd=directory)


def publish_artist(db, name):
    db.execute("INSERT OR IGNORE INTO artists(name) VALUES (?)", (name,))
    return db.execute("SELECT id FROM artists WHERE name=? COLLATE NOCASE", (name,)).fetchone()[
        "id"
    ]


def publish_cover(data_dir, upload_key, media):
    cover = data_dir / UPLOAD_DIR / f"{upload_key}.jpg"
    if not media.get("has_cover") or not cover.is_file():
        return None
    destination = data_dir / COVER_DIR / f"{media['sha256']}.jpg"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileExistsError):
        os.link(cover, destination)
    return str(destination.relative_to(data_dir))


def publish(db, data_dir, submission, details, media, selected=None):
    source_url = details["source_url"]
    variant = media["version"]
    recording = selected["id"] if selected else None
    duration = media["duration"]
    verified = int(selected is not None)
    title = (selected or media).get("title") or "Untitled track"
    artist = (selected or media).get("artist") or "Unknown artist"
    album = (selected or media).get("album")
    release_date = (selected or media).get("release_date") or media.get("release_date")
    ident = db.execute(
        "SELECT t.*,i.quality_json,i.digest,i.recording_id FROM ingestion_identities i "
        "JOIN tracks t ON t.id=i.track_id WHERE i.digest=? OR "
        "(i.version=? AND abs(t.duration-?)<=2 AND ("
        " ((? IS NULL OR i.recording_id IS NULL OR ?=i.recording_id) AND ? IS NOT NULL AND "
        "i.fingerprint=?) "
        " OR (i.version='studio' AND ? IS NOT NULL AND i.recording_id=?))) "
        "ORDER BY (i.digest=?) DESC,t.verified DESC,t.id LIMIT 1",
        (
            media["sha256"],
            variant,
            duration,
            recording,
            recording,
            media.get("fingerprint"),
            media.get("fingerprint"),
            recording,
            recording,
            media["sha256"],
        ),
    ).fetchone()
    prior_media = media_path(data_dir, ident["audio_path"]) if ident else None
    upgrade = (
        ident is None or prior_media is None or media["quality"] > json.loads(ident["quality_json"])
    )
    if upgrade:
        size = db.execute(
            "SELECT COALESCE(SUM(size),0) FROM tracks WHERE audio_path IS NOT NULL"
        ).fetchone()[0]
        if size + media["size"] - (ident["size"] if ident else 0) > MAX_LIBRARY_BYTES:
            raise HTTPException(507, "Audio catalog storage limit reached")
        original = data_dir / UPLOAD_DIR / details["upload_key"]
        if not original.is_file():
            raise HTTPException(409, "Staged audio is unavailable")
        destination = data_dir / CATALOG_DIR / f"{media['sha256']}.{media['ext']}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(original, destination)
        except FileExistsError:
            # A previous interrupted or rolled-back publication may have linked the same content.
            if not destination.is_file() or destination.stat().st_size != media["size"]:
                raise HTTPException(409, "Catalog file is unavailable") from None
        path = str(destination.relative_to(data_dir))
    cover_path = (
        publish_cover(data_dir, details["upload_key"], media)
        if upgrade or (ident and not ident["cover_path"])
        else None
    )
    if ident is None:
        artist_id = publish_artist(db, artist)
        cursor = db.execute(
            "INSERT INTO tracks(title,artist,album,artist_id,duration,size,content_type,audio_path,"
            "verified,genre,source_url,release_date,cover_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                title,
                artist,
                album,
                artist_id,
                duration,
                media["size"],
                media["content_type"],
                path,
                verified,
                media.get("genre"),
                source_url,
                release_date,
                cover_path,
            ),
        )
        track_id = cursor.lastrowid
        db.execute(
            "INSERT INTO "
            "ingestion_identities(track_id,digest,fingerprint,recording_id,version,quality_json) "
            "VALUES (?,?,?,?,?,?)",
            (
                track_id,
                media["sha256"],
                media.get("fingerprint"),
                recording,
                variant,
                json.dumps(media["quality"]),
            ),
        )
    else:
        track_id = ident["id"]
        if upgrade:
            db.execute(
                "UPDATE tracks SET audio_path=?,size=?,content_type=?,duration=? WHERE id=?",
                (path, media["size"], media["content_type"], duration, track_id),
            )
            db.execute(
                "UPDATE ingestion_identities SET digest=?,fingerprint=?,quality_json=? WHERE "
                "track_id=?",
                (media["sha256"], media.get("fingerprint"), json.dumps(media["quality"]), track_id),
            )
        if verified and not ident["verified"]:
            artist_id = publish_artist(db, artist)
            db.execute(
                "UPDATE tracks SET "
                "title=?,artist=?,album=?,artist_id=?,release_date=?,verified=1 WHERE id=?",
                (title, artist, album, artist_id, release_date, track_id),
            )
            db.execute(
                "UPDATE ingestion_identities SET recording_id=? WHERE track_id=?",
                (recording, track_id),
            )
        db.execute(
            "UPDATE tracks SET source_url=COALESCE(source_url,?) WHERE id=?", (source_url, track_id)
        )
    if cover_path:
        db.execute("UPDATE tracks SET cover_path=? WHERE id=?", (cover_path, track_id))
    if source_url:
        db.execute(
            "INSERT OR IGNORE INTO ingestion_track_sources(track_id,url) VALUES (?,?)",
            (track_id, source_url),
        )
    published = db.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
    status = "approved" if published["verified"] else "unverified"
    insert_inbox(db, submission["user_id"], track_id)
    if ident is None:
        db.execute(
            "INSERT OR IGNORE INTO inbox(user_id,track_id) "
            "SELECT s.user_id,? FROM subscriptions s JOIN users u ON u.id=s.user_id "
            "WHERE s.artist_id=? AND u.revoked_at IS NULL",
            (track_id, published["artist_id"]),
        )
    db.execute(
        "UPDATE submissions SET title=?,artist=?,album=?,status=?,track_id=? WHERE id=?",
        (
            published["title"],
            published["artist"],
            published["album"],
            status,
            track_id,
            submission["id"],
        ),
    )
    if source_url:
        audience = db.execute(
            "SELECT DISTINCT user_id FROM ("
            " SELECT s.user_id FROM submissions s WHERE s.url=? AND s.status='metadata-only'"
            " UNION SELECT s.user_id FROM subscriptions s JOIN ingestion_discoveries d ON "
            "d.artist_id=s.artist_id"
            " WHERE d.url=?"
            ") audience JOIN users u ON u.id=audience.user_id WHERE u.revoked_at IS NULL",
            (source_url, source_url),
        ).fetchall()
        for listener in audience:
            insert_inbox(db, listener["user_id"], track_id)
        db.execute(
            "UPDATE submissions SET title=?,artist=?,album=?,status=?,track_id=? "
            "WHERE url=? AND status='metadata-only'",
            (
                published["title"],
                published["artist"],
                published["album"],
                status,
                track_id,
                source_url,
            ),
        )
    return prior_media if upgrade and str(prior_media) != str(data_dir / path) else None


def review(db, data_dir, submission_id, payload):
    action = payload.get("action")
    if action not in {"approve", "unverified", "reject"}:
        raise HTTPException(422, "Select a review action")
    note = audio.clean_text(payload.get("notes"), 500)
    superseded = None
    upload_key = None
    with db:
        db.execute("BEGIN IMMEDIATE")
        submission = db.execute("SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone()
        if not submission:
            raise HTTPException(404, "Submission not found")
        details = db.execute(
            "SELECT * FROM ingestion_submissions WHERE submission_id=?", (submission_id,)
        ).fetchone()
        upload_key = details["upload_key"] if details else None
        if submission["status"] not in {"review", "metadata-only", "pending"}:
            raise HTTPException(409, "Submission was already resolved")
        if action == "reject":
            db.execute(
                "UPDATE submissions SET status='rejected',notes=? WHERE id=?",
                (note or "Rejected by administrator", submission_id),
            )
            db.execute("DELETE FROM ingestion_jobs WHERE submission_id=?", (submission_id,))
        else:
            if submission["status"] != "review" or not upload_key or not details["media_json"]:
                raise HTTPException(409, "Authorized audio must be ready for review")
            selected = None
            if action == "approve":
                candidate_id = payload.get("candidate_id")
                selected = next(
                    (
                        candidate
                        for candidate in json.loads(details["candidates_json"])
                        if candidate["id"] == candidate_id
                    ),
                    None,
                )
                if selected is None:
                    raise HTTPException(422, "Choose a listed recording candidate")
            media = json.loads(details["media_json"])
            if action == "unverified":
                for field in ("title", "artist", "album"):
                    if payload.get(field) is not None:
                        cleaned = audio.clean_text(payload[field])
                        if cleaned or field == "album":
                            media[field] = cleaned
                if media["version"] == "studio":
                    media["version"] = audio.version(media)
            superseded = publish(db, data_dir, submission, details, media, selected)
            db.execute("UPDATE submissions SET notes=? WHERE id=?", (note, submission_id))
        db.execute(
            "UPDATE ingestion_submissions SET upload_key=NULL WHERE submission_id=?",
            (submission_id,),
        )
    if upload_key:
        (data_dir / UPLOAD_DIR / upload_key).unlink(missing_ok=True)
        (data_dir / UPLOAD_DIR / f"{upload_key}.jpg").unlink(missing_ok=True)
    if superseded:
        relative = str(superseded.relative_to(data_dir.resolve()))
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM tracks WHERE audio_path=?", (relative,)).fetchone():
                superseded.unlink(missing_ok=True)
    return {"ok": True}


def local_source_metadata(db, details, submission):
    if not details["source_url"]:
        return {}
    source_url = details["source_url"]
    discovery = db.execute(
        "SELECT metadata_json FROM ingestion_discoveries WHERE url=? ORDER BY discovered_at "
        "DESC LIMIT 1",
        (source_url,),
    ).fetchone()
    if discovery:
        return json.loads(discovery["metadata_json"])
    earlier = db.execute(
        "SELECT media_json FROM ingestion_submissions WHERE submission_id<>? AND source_url=? "
        "AND upload_key IS NULL AND media_json IS NOT NULL ORDER BY submission_id DESC LIMIT 1",
        (submission["id"], source_url),
    ).fetchone()
    if earlier:
        return json.loads(earlier["media_json"])
    if submission["artist"]:
        return dict(submission)
    return {}


def inspect_pending(db, data_dir, client):
    submission = db.execute(
        "SELECT s.* FROM submissions s JOIN ingestion_submissions d ON d.submission_id=s.id "
        "WHERE s.status='pending' AND d.upload_key IS NOT NULL ORDER BY s.id LIMIT 1"
    ).fetchone()
    if not submission:
        return
    details = db.execute(
        "SELECT * FROM ingestion_submissions WHERE submission_id=?",
        (submission["id"],),
    ).fetchone()
    path = data_dir / UPLOAD_DIR / details["upload_key"]
    reason = None
    media = {}
    candidate_list = []
    selected = None
    try:
        media = audio.inspect_audio(path, details["original_name"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, RecursionError):
        reason = "Upload could not be read as supported audio"
    if not reason:
        source = local_source_metadata(db, details, submission)
        for field in ("title", "artist", "album", "genre", "release_date"):
            if source.get(field):
                media[field] = source[field]
        reason = audio.nonsong(media)
        if not reason:
            media["version"] = audio.version(media)
            media["has_cover"] = audio.extract_cover(
                path, media.pop("cover_index", None), path.with_suffix(".jpg")
            )
            fingerprint = audio.fingerprint(path, media["duration"])
            media["fingerprint"] = sha256(fingerprint.encode()).hexdigest() if fingerprint else None
            with db:
                lookup_allowed = charge(db, "ingest:musicbrainz", 40)
                model_allowed = (
                    charge(db, "ingest:jev", 20)
                    if os.environ.get("JAMS_OPENROUTER_API_KEY")
                    else False
                )
            candidate_list = audio.candidates(client, fingerprint, media) if lookup_allowed else []
            model_fields = {
                name: media.get(name)
                for name in ("title", "artist", "album", "release_date", "duration")
            }
            decision = (
                audio.classification(client, model_fields, candidate_list)
                if model_allowed
                else None
            )
            if decision:
                kind, kind_confidence = decision["kind"]
                candidate_id, confidence = decision["recording"]
                if kind == "not-song" and kind_confidence >= 0.94:
                    reason = "Recording classifier identified non-song material"
                elif kind != "not-song":
                    expected_kind = {"live": "live", "cover": "cover"}.get(media["version"], "song")
                    if kind_confidence >= 0.9 and kind == expected_kind and confidence >= 0.92:
                        selected = next(
                            (
                                c
                                for c in candidate_list
                                if c["id"] == candidate_id and c["score"] >= 0.85
                            ),
                            None,
                        )
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT status FROM submissions WHERE id=?", (submission["id"],)
        ).fetchone()
        if row is None or row["status"] != "pending":
            return
        db.execute(
            "UPDATE submissions SET status=?,title=COALESCE(?,title),artist=?,album=?,notes=? "
            "WHERE id=?",
            (
                "rejected" if reason else "review",
                media.get("title"),
                media.get("artist"),
                media.get("album"),
                reason,
                submission["id"],
            ),
        )
        db.execute(
            "UPDATE ingestion_submissions SET media_json=?,candidates_json=?,upload_key=? WHERE "
            "submission_id=?",
            (
                json.dumps(media),
                json.dumps(candidate_list),
                None if reason else details["upload_key"],
                submission["id"],
            ),
        )
    if reason:
        path.unlink(missing_ok=True)
    elif selected:
        try:
            review(
                db,
                data_dir,
                submission["id"],
                {"action": "approve", "candidate_id": selected["id"]},
            )
        except HTTPException as exc:
            if exc.status_code not in {409, 507}:
                raise


def collect_orphans(db, data_dir):
    now = time.time()
    upload_dir = data_dir / UPLOAD_DIR
    audio_dir = data_dir / CATALOG_DIR
    if upload_dir.is_dir():
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE submissions SET status='rejected',notes='Authorized upload expired in "
                "review' "
                "WHERE status='review' AND EXISTS (SELECT 1 FROM ingestion_submissions d "
                "WHERE d.submission_id=submissions.id AND d.upload_key IS NOT NULL AND "
                "d.uploaded_at<?)",
                (now - REVIEW_TTL,),
            )
            db.execute(
                "UPDATE ingestion_submissions SET upload_key=NULL WHERE upload_key IS NOT NULL "
                "AND EXISTS "
                "(SELECT 1 FROM submissions s WHERE s.id=submission_id AND s.status='rejected')"
            )
            active_uploads = {
                row[0]
                for row in db.execute(
                    "SELECT upload_key FROM ingestion_submissions WHERE upload_key IS NOT NULL"
                )
            }
            for path in upload_dir.iterdir():
                if path.stem not in active_uploads and re.fullmatch(
                    r"[a-f0-9]{32}(?:\.jpg)?", path.name
                ):
                    if path.lstat().st_mtime < now - 3600:
                        path.unlink(missing_ok=True)
    cover_dir = data_dir / COVER_DIR
    for directory, column in ((audio_dir, "audio_path"), (cover_dir, "cover_path")):
        if not directory.is_dir():
            continue
        with db:
            db.execute("BEGIN IMMEDIATE")
            query = f"SELECT {column} FROM tracks WHERE {column} IS NOT NULL"  # noqa: S608
            referenced = {row[0] for row in db.execute(query)}
            for path in directory.iterdir():
                if (
                    str(path.relative_to(data_dir)) not in referenced
                    and re.fullmatch(r"[a-f0-9]{64}\.[a-z0-9]+", path.name)
                    and path.lstat().st_ctime < now - 3600
                ):
                    path.unlink(missing_ok=True)


def ingest_tick(db_path, data_dir, staging_dir, *, cleanup=False):
    with closing(connect(db_path)) as db:
        if staging_dir:
            try:
                exchange_jobs(db, staging_dir)
            except (OSError, sqlite3.Error):
                log.warning("Metadata staging is temporarily unavailable")
        with httpx.Client(timeout=8, trust_env=True) as client:
            inspect_pending(db, data_dir, client)
        if cleanup:
            collect_orphans(db, data_dir)


async def run_ingest(db_path, data_dir, staging_dir, stop_event):
    next_cleanup = 0
    while not stop_event.is_set():
        clean = time.monotonic() >= next_cleanup
        try:
            await asyncio.to_thread(ingest_tick, db_path, data_dir, staging_dir, cleanup=clean)
            if clean:
                next_cleanup = time.monotonic() + 3600
        except (OSError, sqlite3.Error) as exc:
            log.warning("Ingestion will retry after %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop_event.wait(), 3)
        except TimeoutError:
            continue

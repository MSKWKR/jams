"""Review existing tracks in place, preserving library references."""

import json

import httpx
from fastapi import APIRouter, HTTPException

from . import audio_ingest as audio
from .api import EntityId, Review
from .auth import Admin, rate_limit
from .db import DB
from .ingest import charge, publish_artist

router = APIRouter(prefix="/api/admin/tracks")


@router.post("/{track_id}/candidates")
def lookup(track_id: EntityId, db: DB, user: Admin) -> dict:
    track = db.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
    if not track:
        raise HTTPException(404, "Track unavailable")
    rate_limit(db, "match", "all", limit=1, seconds=2)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not charge(db, "ingest:musicbrainz", 40):
            raise HTTPException(429, "Daily metadata lookup limit reached")
    with httpx.Client(timeout=8) as client:
        options = audio.candidates(client, None, dict(track))
    with db:
        updated = db.execute(
            "UPDATE tracks SET match_options=? WHERE id=? AND title=? AND artist=?",
            (json.dumps(options), track_id, track["title"], track["artist"]),
        )
        if not updated.rowcount:
            raise HTTPException(409, "Track changed, refresh and try again")
    return {"candidates": options}


@router.post("/{track_id}/review")
def revise(track_id: EntityId, payload: Review, db: DB, user: Admin) -> dict:
    with db:
        db.execute("BEGIN IMMEDIATE")
        track = db.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
        if not track:
            raise HTTPException(404, "Track unavailable")
        verified = payload.action == "approve"
        if verified:
            values = next(
                (v for v in json.loads(track["match_options"]) if v["id"] == payload.candidate_id),
                None,
            )
            if values is None:
                raise HTTPException(422, "Choose a listed recording candidate")
            duplicate = db.execute(
                "SELECT 1 FROM ingestion_identities a JOIN ingestion_identities b "
                "ON a.version=b.version WHERE a.track_id=? AND b.track_id!=? "
                "AND b.recording_id=? AND a.version='studio'",
                (track_id, track_id, values["id"]),
            ).fetchone()
            if duplicate:
                raise HTTPException(409, "This recording is already in the catalog")
        elif payload.action == "unverified":
            values = {
                "title": audio.clean_text(payload.title),
                "artist": audio.clean_text(payload.artist),
                "album": audio.clean_text(payload.album),
            }
            if not values["title"] or not values["artist"]:
                raise HTTPException(422, "Enter a title and artist")
        else:
            raise HTTPException(422, "Select a candidate or enter unverified tags")
        artist_id = publish_artist(db, values["artist"])
        db.execute(
            "UPDATE tracks SET title=?,artist=?,artist_id=?,album=?,verified=?,"
            "release_date=?,match_options='[]' WHERE id=?",
            (
                values["title"],
                values["artist"],
                artist_id,
                values["album"],
                verified,
                values.get("release_date") or track["release_date"],
                track_id,
            ),
        )
        db.execute(
            "UPDATE ingestion_identities SET recording_id=?,version=? WHERE track_id=?",
            (values.get("id"), audio.version(values), track_id),
        )
    return {"ok": True}

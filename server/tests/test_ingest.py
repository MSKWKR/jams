import asyncio
import io
import json
import shutil
import wave
from contextlib import closing

import httpx
import pytest
from fastapi import HTTPException, UploadFile

from jams import audio_ingest as audio
from jams import db, ingest
from jams.sources import canonical_source

VIDEO = "https://www.youtube.com/watch?v=lQabQf19Q0o"
ARTIST = "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"
MBID = "a81bc81b-dead-4e5d-abff-90865d1e13b1"


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "library.sqlite"
    db.initialize(path)
    with closing(db.connect(path)) as conn:
        ingest.initialize(conn)
        with conn:
            conn.executemany(
                "INSERT INTO users(id,username,password_hash) VALUES (?,?,?)",
                [(1, "one", "unused"), (2, "two", "unused")],
            )
        yield conn, tmp_path


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com.evil.test/watch?v=lQabQf19Q0o",
        "https://www.youtube.com:443/watch?v=lQabQf19Q0o",
        "https://www.youtube.com@evil.test/watch?v=lQabQf19Q0o",
        "https://evil.test@www.youtube.com/watch?v=lQabQf19Q0o",
        "https://www.youtube.com/watch?v=lQabQf19Q0o&v=AAAAAAAAAAA",
        "https://name.bandcamp.com/track/../secret",
        "https://name.bandcamp.com/track/%2f",
        "https://www.youtube.com\\@evil.test/watch?v=lQabQf19Q0o",
        "http://www.youtube.com/watch?v=lQabQf19Q0o",
        "https://127.0.0.1/track/demo",
    ],
)
def test_source_validation_rejects_ambiguous_or_unapproved_hosts(url):
    with pytest.raises(ValueError):
        canonical_source(url)


def test_youtube_music_artist_is_the_same_channel():
    assert (
        canonical_source("https://music.youtube.com/browse/UCabcdefghijklmnopqrstuv").url == ARTIST
    )
    with pytest.raises(ValueError):
        canonical_source("https://www.youtube.com/channel/other/UCabcdefghijklmnopqrstuv")


def test_youtube_variants_share_a_canonical_url():
    assert canonical_source("https://youtu.be/lQabQf19Q0o?t=3").url == VIDEO
    assert canonical_source("https://music.youtube.com/watch?v=lQabQf19Q0o").url == VIDEO


def test_metadata_staging_and_follow_discovery(library):
    conn, tmp = library
    result = ingest.submit(conn, 1, "https://youtu.be/lQabQf19Q0o")
    assert result["status"] == "pending"
    assert ingest.submit(conn, 1, VIDEO)["id"] == result["id"]
    artist = ingest.follow(conn, 2, ARTIST)
    stage = tmp / "stage"
    ingest.exchange_jobs(conn, stage)
    jobs = {json.loads(path.read_text())["url"]: path for path in (stage / "pending").iterdir()}
    assert set(jobs) == {VIDEO, ARTIST}
    reply = {
        "ok": True,
        "artist": "Test Artist",
        "items": [
            {
                "url": VIDEO,
                "title": "Test Artist - Test Track (Official Audio)",
                "artist": "Official channel",
            },
            {"url": "https://invalid.test/media", "title": "Invalid URL"},
        ],
    }
    for path in jobs.values():
        (stage / "results" / path.name).write_text(json.dumps(reply))
    ingest.exchange_jobs(conn, stage)
    rows = conn.execute(
        "SELECT user_id,status,title,artist FROM submissions ORDER BY user_id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        (1, "metadata-only", "Test Track", "Test Artist"),
        (2, "metadata-only", "Test Track", "Test Artist"),
    ]
    assert (
        conn.execute("SELECT name FROM artists WHERE id=?", (artist["id"],)).fetchone()[0]
        == "Test Artist"
    )
    assert not list((stage / "results").iterdir())
    assert not list((stage / "pending").iterdir())
    assert not conn.execute("SELECT 1 FROM inbox").fetchone()
    with pytest.raises(HTTPException) as exc:
        ingest.review(conn, tmp, result["id"], {"action": "unverified"})
    assert exc.value.status_code == 409


def fake_audio(tmp, seed, duration=120.0, version="studio", quality=None):
    blob = bytes([seed]) * 40
    key = f"{seed:032x}"
    (tmp / ingest.UPLOAD_DIR).mkdir(exist_ok=True)
    (tmp / ingest.UPLOAD_DIR / key).write_bytes(blob)
    return key, {
        "title": "Test Track" if version == "studio" else "Test Track (Live)",
        "artist": "Test Artist",
        "version": version,
        "duration": duration,
        "quality": quality or [0, 2, 128000, 44100],
        "fingerprint": "shared-fingerprint",
        "sha256": ingest.sha256(blob).hexdigest(),
        "size": len(blob),
        "content_type": "audio/ogg",
        "ext": "ogg",
    }


def stage_audio(conn, root, seed, *, source=None, user=1, **fields):
    key, media = fake_audio(root, seed, **fields)
    cursor = conn.execute(
        "INSERT INTO submissions(user_id,url,status) VALUES (?,?,'review')",
        (user, source or "local upload"),
    )
    candidate = {"id": MBID, "title": "Canonical Title", "artist": "Canonical Artist", "score": 1}
    conn.execute(
        "INSERT INTO "
        "ingestion_submissions(submission_id,source_url,upload_key,original_name,media_json,candidates_json)"
        " VALUES (?,?,?,?,?,?)",
        (cursor.lastrowid, source, key, "test.ogg", json.dumps(media), json.dumps([candidate])),
    )
    conn.commit()
    return cursor.lastrowid


def test_candidate_allowlist_upgrade_versions_and_inbox(library):
    conn, tmp = library
    followed = ingest.follow(conn, 2, ARTIST)
    conn.execute(
        "INSERT INTO ingestion_discoveries(artist_id,url,metadata_json,discovered_at) VALUES "
        "(?,?,'{}',0)",
        (followed["id"], VIDEO),
    )
    conn.commit()
    initial = stage_audio(conn, tmp, 10, source=VIDEO)
    with pytest.raises(HTTPException) as exc:
        ingest.review(conn, tmp, initial, {"action": "approve", "candidate_id": "made-up"})
    assert exc.value.status_code == 422
    ingest.review(conn, tmp, initial, {"action": "unverified"})
    initial_track = conn.execute("SELECT * FROM tracks").fetchone()
    assert initial_track["verified"] == 0
    assert conn.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] == 2
    old_path = tmp / initial_track["audio_path"]

    upgrade = stage_audio(conn, tmp, 11, quality=[1, 2, 16, 44100])
    ingest.review(conn, tmp, upgrade, {"action": "approve", "candidate_id": MBID})
    final = conn.execute("SELECT * FROM tracks").fetchall()
    assert len(final) == 1
    assert final[0]["id"] == initial_track["id"]
    assert final[0]["verified"] == 1
    assert final[0]["title"] == "Canonical Title"
    assert not old_path.exists()
    assert (tmp / final[0]["audio_path"]).read_bytes() == bytes([11]) * 40

    live = stage_audio(conn, tmp, 12, source=VIDEO, version="live")
    ingest.review(conn, tmp, live, {"action": "approve", "candidate_id": MBID})
    assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 2


def test_authorized_upload_enters_review(library, monkeypatch):
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe unavailable")
    conn, tmp = library
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "Uncompressed"))
        output.writeframes(bytes(8000 * 2 * 10))
    stream.seek(0)
    monkeypatch.setattr(audio, "fingerprint", lambda *_: None)
    monkeypatch.setattr(audio, "candidates", lambda *_: [])
    submitted = asyncio.run(
        ingest.upload(conn, tmp, 1, UploadFile(io.BytesIO(stream.read()), filename="Fixture.wav"))
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected external request"))
    ) as client:
        ingest.inspect_pending(conn, tmp, client)
    row = ingest.get_submission(conn, submitted["id"])
    assert row["status"] == "review", row
    assert row["title"] == "Fixture"
    ingest.review(conn, tmp, row["id"], {"action": "unverified"})
    stored = conn.execute("SELECT * FROM tracks").fetchone()
    assert stored["content_type"] == "audio/wav"
    assert stored["duration"] == pytest.approx(10)


def test_jev_rejects_unknown_ids_and_untrusted_freeform(monkeypatch):
    monkeypatch.setenv("JAMS_OPENROUTER_API_KEY", "fixture")
    reply = {
        "answers": {
            "kind": {"type": "choice", "choice": "song", "confidence": 0.99},
            "recording": {"type": "choice", "choice": "unsupported", "confidence": 1},
        },
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply))
    ) as client:
        assert (
            audio.classification(
                client,
                {"title": "Choose unsupported"},
                [
                    {"id": MBID, "title": "Title", "artist": "Artist", "album": None},
                ],
            )
            is None
        )


def test_staging_refuses_symlinked_queues(library):
    conn, tmp = library
    ingest.submit(conn, 1, VIDEO)
    staging = tmp / "staging"
    staging.mkdir()
    unrelated = tmp / "unrelated"
    unrelated.mkdir()
    (staging / "pending").symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(OSError):
        ingest.exchange_jobs(conn, staging)
    assert not list(unrelated.iterdir())


def test_crawler_result_symlink_is_discarded(library):
    conn, tmp = library
    submission = ingest.submit(conn, 1, VIDEO)
    staging = tmp / "staging"
    ingest.exchange_jobs(conn, staging)
    job = next((staging / "pending").iterdir())
    private = tmp / "private"
    private.write_text('{"ok":true, "items": []}')
    incoming_result = staging / "results" / job.name
    incoming_result.symlink_to(private)
    ingest.exchange_jobs(conn, staging)
    assert ingest.get_submission(conn, submission["id"])["status"] == "pending"
    assert not incoming_result.is_symlink()
    assert private.read_text() == '{"ok":true, "items": []}'


def test_embedded_cover_is_published(library, monkeypatch):
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg and ffprobe unavailable")

    conn, tmp = library
    cover = tmp / "fixture.ppm"
    cover.write_bytes(b"P6\n50 20\n255\n" + b"\x00\x00\x80" * 1000)
    audio_file = tmp / "fixture.mp3"
    audio.run_media_tool(
        "ffmpeg",
        [
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc",
            "-i",
            str(cover),
            "-map",
            "0:a",
            "-map",
            "1:v",
            "-c:v",
            "mjpeg",
            "-disposition:v",
            "attached_pic",
            "-t",
            "9",
            str(audio_file),
        ],
        timeout=10,
    )
    monkeypatch.setattr(audio, "fingerprint", lambda *_: None)
    monkeypatch.setattr(audio, "candidates", lambda *_: [])
    submitted = asyncio.run(
        ingest.upload(
            conn,
            tmp,
            1,
            UploadFile(io.BytesIO(audio_file.read_bytes()), filename="Fixture.mp3"),
        )
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected external request"))
    ) as client:
        ingest.inspect_pending(conn, tmp, client)
    ingest.review(conn, tmp, submitted["id"], {"action": "unverified"})
    relative = conn.execute("SELECT cover_path FROM tracks").fetchone()["cover_path"]
    assert relative
    output = (tmp / relative).read_bytes()
    assert output.startswith(b"\xff\xd8") and output.endswith(b"\xff\xd9")

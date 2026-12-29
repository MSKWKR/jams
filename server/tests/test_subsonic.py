import hashlib
import shutil
import struct
import time
import wave
import zlib
from contextlib import closing
from datetime import datetime
from xml.etree import ElementTree

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jams import subsonic as protocol
from jams.db import connect, initialize
from jams.subsonic import router

AUTH = {"u": "ana", "p": "ana-app-token", "v": "1.16.1", "c": "test-client", "f": "json"}
OTHER = AUTH | {"u": "ben", "p": "ben-app-token"}


@pytest.fixture()
def subsonic(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db_path = data / "jams.sqlite3"
    initialize(db_path)
    with closing(connect(db_path)) as db, db:
        db.executemany(
            "INSERT INTO users (id, username, password_hash) VALUES (?, ?, ?)",
            [(1, "ana", "account-login-only"), (2, "ben", "account-login-only")],
        )
        db.executemany(
            "INSERT INTO app_passwords (user_id, name, password) VALUES (?, 'Phone', ?)",
            [(1, "ana-app-token"), (2, "ben-app-token")],
        )
        db.executemany(
            "INSERT INTO artists (id, name) VALUES (?, ?)", [(1, "The Local"), (2, "Private")]
        )
        db.executemany(
            """INSERT INTO tracks (id,title,artist,artist_id,album,audio_path,cover_path,
                                    duration,size,content_type,genre,release_date)
               VALUES (?, ?, ?, ?, ?, ?, 'cover.png', 1, 32000, 'audio/wav', 'Jazz',
                       '2025-01-01')""",
            [
                (1, "Library track", "The Local", 1, "Album A", "sample.wav"),
                (2, "Preview only", "The Local", 1, "Album B", "sample.wav"),
                (3, "Private track", "Private", 2, "Album C", "sample.wav"),
                (4, "Unsafe path", "Private", 2, "Album D", "../outside.wav"),
                (5, "Dismissed track", "Private", 2, "Album E", "sample.wav"),
            ],
        )
        db.executemany(
            "INSERT INTO inbox (user_id, track_id, status) VALUES (?, ?, ?)",
            [
                (1, 1, "kept"),
                (1, 2, "pending"),
                (2, 3, "kept"),
                (1, 4, "pending"),
                (1, 5, "dismissed"),
                (2, 1, "kept"),
            ],
        )
    with wave.open(str(data / "sample.wav"), "wb") as audio:
        audio.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(32_000))
    (tmp_path / "outside.wav").write_bytes(b"outside")

    def png_chunk(name: bytes, content: bytes) -> bytes:
        return (
            struct.pack(">I", len(content))
            + name
            + content
            + struct.pack(">I", zlib.crc32(name + content))
        )

    (data / "cover.png").write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 200, 100, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress((b"\x00" + b"\xa9\x5d\x0c" * 200) * 100))
        + png_chunk(b"IEND", b"")
    )
    app = FastAPI()
    app.state.data_dir = data
    app.state.db_path = db_path
    app.include_router(router)
    with TestClient(app) as client:
        yield client, data, db_path


def _response(response):
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["version"] == "1.16.1" and data["openSubsonic"]
    return data


def _request(client, operation, auth=AUTH, **params):
    return _response(client.get(f"/rest/{operation}", params=auth | params))


def test_auth_formats_and_revocation(subsonic):
    client, _, db_path = subsonic
    assert _request(client, "ping.view")["status"] == "ok"
    assert _request(client, "ping", p="account-login-only")["error"]["code"] == 40
    key_query = {"apiKey": AUTH["p"], "f": "json"}
    assert _request(client, "tokenInfo.view", key_query)["tokenInfo"] == {"username": "ana"}
    assert _request(client, "ping", key_query, u="ana")["error"]["code"] == 43
    assert _request(client, "ping", key_query | {"apiKey": "invalid"})["error"]["code"] == 44
    assert _request(client, "getOpenSubsonicExtensions", {"f": "json"})[
        "openSubsonicExtensions"
    ] == [{"name": "formPost", "versions": [1]}, {"name": "apiKeyAuthentication", "versions": [1]}]
    xml = client.get(
        "/rest/ping.view", params=AUTH | {"f": "", "p": "enc:" + AUTH["p"].encode().hex()}
    )
    node = ElementTree.fromstring(xml.content)  # noqa: S314 -- response from this test's local app
    assert node.tag == "{http://subsonic.org/restapi}subsonic-response"
    assert node.attrib["status"] == "ok"
    extensions_xml = client.get("/rest/getOpenSubsonicExtensions.view")
    # Amperfy imports extension names from repeated XML elements.
    extension_tree = ElementTree.fromstring(extensions_xml.content)  # noqa: S314
    extensions = extension_tree.findall("{http://subsonic.org/restapi}openSubsonicExtensions")
    assert [extension.get("name") for extension in extensions] == [
        "formPost",
        "apiKeyAuthentication",
    ]
    salt = "test-salt"
    token = hashlib.md5((AUTH["p"] + salt).encode(), usedforsecurity=False).hexdigest()
    token_params = {"u": AUTH["u"], "t": token, "s": salt, "f": "json"}
    assert _response(client.post("/rest/ping", data=token_params))["status"] == "ok"
    with closing(connect(db_path)) as db, db:
        db.execute("UPDATE app_passwords SET revoked_at='2025-01-01' WHERE user_id=1")
        db.execute("UPDATE users SET revoked_at='2025-01-01' WHERE id=2")
    assert _request(client, "ping", token_params)["error"]["code"] == 40
    assert _request(client, "ping", key_query)["error"]["code"] == 44
    assert _request(client, "ping", OTHER)["error"]["code"] == 40


def test_failed_auth_rate_limit_is_scoped(subsonic, monkeypatch):
    client, _, _ = subsonic
    monkeypatch.setattr(protocol, "_failed_auth_limit", protocol.WindowLimiter(2))
    assert _request(client, "ping", p="bad")["error"]["code"] == 40
    assert _request(client, "ping", u="ANA", p="bad")["error"]["code"] == 40
    assert _request(client, "ping", p="bad")["error"]["code"] == 0
    assert _request(client, "ping", OTHER)["status"] == "ok"


def test_kept_browse_and_managed_preview(subsonic):
    client, _, _ = subsonic
    items = _request(client, "search3.view", query="")["searchResult3"]
    assert [song["id"] for song in items["song"]] == ["1"]
    assert len(items["album"]) == len(items["artist"]) == 1
    # Symfonium can send a quoted empty query and folder zero for a full sync.
    assert (
        _request(client, "search3", query='""', musicFolderId=0, songCount=1000)["searchResult3"]
        == items
    )
    artist_id = items["artist"][0]["id"]
    artist = _request(client, "getArtist", id=artist_id)["artist"]
    assert [a["name"] for a in artist["album"]] == ["Album A"]
    album_id = artist["album"][0]["id"]
    assert [s["id"] for s in _request(client, "getAlbum", id=album_id)["album"]["song"]] == ["1"]
    assert _request(client, "getArtists")["artists"]["index"][0]["name"] == "L"
    assert _request(client, "getGenres")["genres"]["genre"][0]["value"] == "Jazz"
    assert (
        _request(client, "getAlbumList2", type="byYear", fromYear=2025, toYear=2024)["albumList2"][
            "album"
        ][0]["id"]
        == album_id
    )
    assert _request(client, "getSong", id=3)["error"]["code"] == 70
    assert _request(client, "getSong", id=5)["error"]["code"] == 70
    playlist = _request(client, "getPlaylist", id="preview")["playlist"]
    assert playlist["name"] == "Preview Inbox"
    assert [song["id"] for song in playlist["entry"]] == ["2", "4"]
    assert _request(client, "getPlaylist", OTHER, id="preview")["playlist"]["entry"] == []
    assert (
        _request(client, "updatePlaylist", playlistId="preview", name="Test")["error"]["code"] == 50
    )
    assert _request(client, "deletePlaylist", id="preview")["error"]["code"] == 50
    assert _request(client, "star", id=3)["error"]["code"] == 70
    assert _request(client, "star", id=2)["status"] == "ok"
    assert [
        song["id"] for song in _request(client, "getPlaylist", id="preview")["playlist"]["entry"]
    ] == ["4"]
    assert {s["id"] for s in _request(client, "getStarred2")["starred2"]["song"]} == {"1", "2"}
    assert _request(client, "unstar", id=2)["status"] == "ok"
    assert _request(client, "getSong", id=2)["error"]["code"] == 70


def test_playlists_are_private_transactional_and_ordered(subsonic):
    client, _, _ = subsonic
    playlist = _response(
        client.post(
            "/rest/createPlaylist.view", data=AUTH | {"name": "My list", "songId": ["1", "1"]}
        )
    )["playlist"]
    playlist_id = playlist["id"]
    assert playlist["songCount"] == 2
    update = [
        *AUTH.items(),
        ("playlistId", playlist_id),
        ("songIndexToRemove", "0"),
        ("songIdToAdd", "3"),
        ("name", "Changed"),
    ]
    assert _response(client.get("/rest/updatePlaylist", params=update))["error"]["code"] == 70
    assert _request(client, "getPlaylist", id=playlist_id)["playlist"]["name"] == "My list"
    assert _request(client, "getPlaylist", OTHER, id=playlist_id)["error"]["code"] == 70
    assert _request(client, "getPlaylists", OTHER, username="ana")["error"]["code"] == 50
    assert _request(client, "deletePlaylist", OTHER, id=playlist_id)["error"]["code"] == 70
    assert (
        _request(client, "updatePlaylist", playlistId=playlist_id, songIndexToRemove=0)["status"]
        == "ok"
    )
    assert _request(client, "getPlaylist", id=playlist_id)["playlist"]["songCount"] == 1
    assert _request(client, "deletePlaylist", id=playlist_id)["status"] == "ok"


def test_scrobbles_are_scoped_and_clamp_client_times(subsonic):
    client, _, db_path = subsonic
    now = time.time()
    assert _request(client, "scrobble", id=1, time=9_999_999_999_999)["status"] == "ok"
    assert _request(client, "scrobble", id=1, time=-100)["status"] == "ok"
    song = _request(client, "getSong", id=1)["song"]
    assert song["playCount"] == 2
    assert abs(datetime.fromisoformat(song["played"]).timestamp() - now) < 2
    with closing(connect(db_path)) as db:
        earliest = db.execute("SELECT MIN(played_at) FROM scrobbles").fetchone()[0]
    assert abs(datetime.fromisoformat(earliest).timestamp() - (now - 30 * 24 * 60 * 60)) < 2
    assert _request(client, "getSong", OTHER, id=1)["song"]["playCount"] == 0
    assert _request(client, "scrobble", id=1, submission="false")["status"] == "ok"
    assert _request(client, "getNowPlaying")["nowPlaying"]["entry"][0]["id"] == "1"
    assert _request(client, "getNowPlaying", OTHER)["nowPlaying"]["entry"] == []
    assert _request(client, "getSong", id=1)["song"]["playCount"] == 2


def test_range_streaming_and_path_authorization(subsonic):
    client, data, _ = subsonic
    response = client.get(
        "/rest/stream.view",
        params=AUTH | {"id": "1", "format": "raw"},
        headers={"Range": "bytes=0-3"},
    )
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes 0-3/{(data / 'sample.wav').stat().st_size}"
    assert response.content == b"RIFF"
    assert _request(client, "stream", id=3)["error"]["code"] == 70
    assert _request(client, "stream", id=4)["error"]["code"] == 70
    assert _request(client, "getCoverArt", OTHER, id=2)["error"]["code"] == 70


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is required for cover resizing")
def test_cover_is_resized_cached_and_scoped(subsonic):
    client, data, _ = subsonic
    response = client.get("/rest/getCoverArt", params=AUTH | {"id": "2", "size": 50})
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8")
    # ffmpeg writes an 8-bit baseline JPEG with the dimensions in the frame header.
    start_of_frame = response.content.index(b"\xff\xc0")
    assert struct.unpack(">HH", response.content[start_of_frame + 5 : start_of_frame + 9]) == (
        25,
        50,
    )
    assert len(list((data / "cache" / "subsonic").rglob("*.jpg"))) == 1
    assert _request(client, "getCoverArt", OTHER, id=2)["error"]["code"] == 70


@pytest.mark.skipif(
    not shutil.which("ffmpeg"), reason="ffmpeg is required for the media integration"
)
def test_transcode_is_cached_and_restricted(subsonic):
    client, data, _ = subsonic
    params = AUTH | {"id": "2", "format": "mp3", "maxBitRate": 64}
    initial = client.get("/rest/stream", params=params)
    assert initial.headers["content-type"] == "audio/mpeg"
    assert initial.content
    cached = list((data / "cache" / "subsonic").rglob("*.mp3"))
    assert len(cached) == 1
    mtime = cached[0].stat().st_mtime_ns
    second = client.get("/rest/stream.view", params=params, headers={"Range": "bytes=0-7"})
    assert second.status_code == 206
    assert second.content == initial.content[:8]
    assert cached[0].stat().st_mtime_ns == mtime
    assert _request(client, "stream", OTHER, id=2, format="mp3")["error"]["code"] == 70

"""User-scoped Subsonic and OpenSubsonic API for external music players."""

from __future__ import annotations

import hashlib
import hmac
import logging
import mimetypes
import random
import re
import sqlite3
import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response

from .db import connect, media_path
from .subsonic_media import AUDIO_OUTPUTS, MediaCacheError, thumbnail, transcode_audio

router = APIRouter(prefix="/rest", tags=["Subsonic"])
logger = logging.getLogger(__name__)

_VERSION = "1.16.1"
_NAMESPACE = "http://subsonic.org/restapi"
_XML_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_FORM_BYTES = 64 * 1024
_MAX_PARAMS = 1500


@dataclass(slots=True)
class ProtocolError(Exception):
    code: int
    message: str


class Params:
    def __init__(self, items: list[tuple[str, str]]) -> None:
        self.values: dict[str, list[str]] = {}
        for name, value in items:
            self.values.setdefault(name, []).append(value)

    def get(self, name: str, default: str = "") -> str:
        return self.values.get(name, [default])[0]

    def all(self, name: str) -> list[str]:
        return self.values.get(name, [])

    def required(self, name: str) -> str:
        value = self.get(name)
        if not value:
            raise ProtocolError(10, f"Missing parameter {name}")
        return value

    def integer(self, name: str, default: int, *, minimum: int = 0, maximum: int = 100_000) -> int:
        value = self.get(name)
        if not value:
            return default
        try:
            result = int(value)
        except ValueError as exc:
            raise ProtocolError(10, f"Invalid parameter {name}") from exc
        return max(minimum, min(result, maximum))

    def boolean(self, name: str, default: bool = False) -> bool:
        return self.get(name, "true" if default else "false").lower() in {"true", "1"}


def _xml_value(value: object) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return _XML_CONTROL.sub("", str(value))


def _xml_fields(node: Element, fields: dict) -> None:
    for key, value in fields.items():
        if value is None:
            continue
        if key == "_text":
            node.text = _xml_value(value)
        elif isinstance(value, dict):
            _xml_fields(SubElement(node, key), value)
        elif isinstance(value, list):
            for item in value:
                child = SubElement(node, key)
                if isinstance(item, dict):
                    _xml_fields(child, item)
                else:
                    child.text = _xml_value(item)
        else:
            node.set(key, _xml_value(value))


def _envelope(
    params: Params, body: dict | None = None, error: ProtocolError | None = None
) -> Response:
    data = {
        "status": "failed" if error else "ok",
        "version": _VERSION,
        "type": "jams",
        "serverVersion": "0.1.0",
        "openSubsonic": True,
    }
    if error:
        data["error"] = {"code": error.code, "message": error.message}
    if body:
        data.update(body)
    headers = {"Cache-Control": "private, no-store"}
    if params.get("f").lower() == "json":
        return JSONResponse({"subsonic-response": data}, headers=headers)
    root = Element("subsonic-response", {"xmlns": _NAMESPACE})
    _xml_fields(root, data)
    return Response(
        tostring(root, encoding="utf-8", xml_declaration=True),
        media_type="application/xml",
        headers=headers,
    )


async def _params(request: Request, query: list[tuple[str, str]]) -> Params:
    if len(request.scope["query_string"]) > _MAX_FORM_BYTES or len(query) > _MAX_PARAMS:
        raise ProtocolError(10, "Too many parameters")
    if request.method != "POST":
        return Params(query)
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _MAX_FORM_BYTES:
            raise ProtocolError(10, "Request body is too large")
    if not body:
        return Params(query)
    if content_type != "application/x-www-form-urlencoded":
        raise ProtocolError(10, "Expected form-encoded parameters")
    try:
        form = parse_qsl(
            body.decode("utf-8"), keep_blank_values=True, max_num_fields=_MAX_PARAMS - len(query)
        )
    except ValueError as exc:
        raise ProtocolError(10, "Invalid form parameters") from exc
    query_names = {key for key, _ in query}
    return Params(query + [(key, value) for key, value in form if key not in query_names])


def _date(timestamp: int | float) -> str:
    return (
        datetime.fromtimestamp(timestamp, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _missing() -> ProtocolError:
    return ProtocolError(70, "Requested data was not found")


def _forbidden() -> ProtocolError:
    return ProtocolError(50, "User is not authorized for the requested operation")


def _check_version(params: Params) -> None:
    raw_version = params.get("v")
    if not raw_version:
        return
    if not re.fullmatch(r"\d{1,3}\.\d{1,3}(?:\.\d{1,3})?", raw_version):
        raise ProtocolError(10, "Invalid protocol version")
    version = tuple(map(int, (raw_version + ".0").split(".")[:3]))
    if version < (1, 0, 0):
        raise ProtocolError(20, "Incompatible client protocol version")
    if version > (1, 16, 1):
        raise ProtocolError(30, "Incompatible server protocol version")


_EXTENSIONS = [
    {"name": "formPost", "versions": [1]},
    {"name": "apiKeyAuthentication", "versions": [1]},
]

_MY_TRACKS = """
    SELECT t.*, i.status AS library_status, i.added_at AS library_added,
        i.updated_at AS library_updated,
        (SELECT COUNT(*) FROM scrobbles s
         WHERE s.user_id=i.user_id AND s.track_id=t.id) AS play_count,
        (SELECT MAX(played_at) FROM scrobbles s
         WHERE s.user_id=i.user_id AND s.track_id=t.id) AS last_played
    FROM inbox i JOIN tracks t ON t.id=i.track_id
    WHERE i.user_id=? AND i.status IN ('kept', 'pending')
"""
_MUSIC_FOLDER = "1"
_PREVIEW_PLAYLIST = "preview"
_IGNORED_ARTICLES = "The A An"
_SAFE_ID = re.compile(r"[1-9][0-9]{0,18}")


class WindowLimiter:
    def __init__(self, limit: int, lifetime: int = 60) -> None:
        self.limit = limit
        self.lifetime = lifetime
        self.keys: OrderedDict[object, tuple[int, int]] = OrderedDict()
        self.lock = threading.Lock()

    def allow(self, key: object, *, consume: bool = True) -> bool:
        window = int(time.monotonic()) // self.lifetime
        with self.lock:
            prior, count = self.keys.get(key, (window, 0))
            if prior != window:
                count = 0
            if count >= self.limit:
                return False
            if consume:
                self.keys[key] = (window, count + 1)
                self.keys.move_to_end(key)
                if len(self.keys) > 8192:
                    self.keys.popitem(last=False)
            return True


_request_limit = WindowLimiter(2400)
_peer_limit = WindowLimiter(4800)
_failed_auth_limit = WindowLimiter(60)


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def _subsonic_challenge(device_val: str, salt: str) -> str:
    # Subsonic API 1.13+ requires MD5(app_credential + salt) for token auth (t & s).
    # App credentials are random server-generated values; user account passwords use scrypt.
    return hashlib.md5((device_val + salt).encode(), usedforsecurity=False).hexdigest()


def _authenticate(db: sqlite3.Connection, params: Params, peer: object) -> sqlite3.Row:
    username, password, token, salt, key = (
        params.get(field) for field in ("u", "p", "t", "s", "apiKey")
    )
    if key and any((username, password, token, salt)) or password and (token or salt):
        raise ProtocolError(43, "Multiple conflicting authentication mechanisms provided")
    if any(len(value) > 2048 for value in (username, password, token, salt, key)):
        raise ProtocolError(44 if key else 40, "Invalid credentials")
    if not key and not (username and (password or token and salt)):
        raise ProtocolError(10, "Missing authentication parameters")
    attempt_bucket = (peer, username.casefold())
    if not _failed_auth_limit.allow(attempt_bucket, consume=False):
        raise ProtocolError(0, "Too many authentication attempts")
    if key:
        user = db.execute(
            """SELECT u.id, u.username FROM app_passwords a JOIN users u ON u.id=a.user_id
               WHERE a.password=? AND a.revoked_at IS NULL AND u.revoked_at IS NULL""",
            (key,),
        ).fetchone()
        if user:
            return user
    else:
        if password.startswith("enc:"):
            try:
                password = bytes.fromhex(password[4:]).decode()
            except ValueError:
                _failed_auth_limit.allow(attempt_bucket)
                raise ProtocolError(40, "Invalid credentials") from None
        app_entries = db.execute(
            """SELECT u.id, u.username, a.password AS stored_val
               FROM app_passwords a JOIN users u ON u.id=a.user_id
               WHERE u.username=? COLLATE NOCASE
               AND a.revoked_at IS NULL AND u.revoked_at IS NULL""",
            (username,),
        )
        authenticated = None
        for row in app_entries:
            stored_val = row["stored_val"]
            if token:
                expected = _subsonic_challenge(stored_val, salt)
                provided = token.lower()
            else:
                expected = stored_val
                provided = password
            if _same(provided, expected):
                authenticated = row
        if authenticated is not None:
            return authenticated
    _failed_auth_limit.allow(attempt_bucket)
    raise ProtocolError(44 if key else 40, "Invalid credentials")


def _album_name(track: sqlite3.Row) -> str:
    return track["album"] or "Unknown Album"


def _artist_id(track: sqlite3.Row) -> str:
    if track["artist_id"] is not None:
        return f"artist-{track['artist_id']}"
    return "artist-" + hashlib.sha256(track["artist"].casefold().encode()).hexdigest()[:24]


def _album_id(track: sqlite3.Row) -> str:
    return (
        f"album-{track['artist_id']}-{hashlib.sha256(_album_name(track).encode()).hexdigest()[:24]}"
    )


def _year(track: sqlite3.Row) -> int | None:
    release = track["release_date"]
    return int(release[:4]) if release and re.match(r"^[0-9]{4}", release) else None


def _text_key(value: str) -> str:
    trimmed = value.casefold()
    for article in _IGNORED_ARTICLES.lower().split():
        if trimmed.startswith(article + " "):
            return trimmed[len(article) + 1 :]
    return trimmed


def _track_ext(track: sqlite3.Row) -> str:
    extension = Path(track["audio_path"] or "").suffix.lower().removeprefix(".")
    return extension if re.fullmatch(r"[a-z0-9]{1,8}", extension) else "bin"


def _song(track: sqlite3.Row) -> dict:
    song = {
        "id": str(track["id"]),
        "parent": _album_id(track),
        "albumId": _album_id(track),
        "artistId": _artist_id(track),
        "title": track["title"],
        "name": track["title"],
        "album": _album_name(track),
        "artist": track["artist"],
        "isDir": False,
        "isVideo": False,
        "type": "music",
        "mediaType": "song",
        "duration": int(track["duration"] or 0),
        "size": track["size"] or 0,
        "suffix": _track_ext(track),
        "contentType": track["content_type"] or "application/octet-stream",
        "created": track["added_at"],
        "playCount": track["play_count"],
    }
    if track["cover_path"]:
        song["coverArt"] = str(track["id"])
    if track["genre"]:
        song["genre"] = track["genre"]
    if year := _year(track):
        song["year"] = year
    if track["library_status"] == "kept":
        song["starred"] = track["library_updated"]
    if track["last_played"]:
        song["played"] = track["last_played"]
    if track["duration"] and track["size"]:
        song["bitRate"] = round(track["size"] * 8 / track["duration"] / 1000)
    return song


def _album(tracks: list[sqlite3.Row]) -> dict:
    track = tracks[0]
    album = {
        "id": _album_id(track),
        "name": _album_name(track),
        "artist": track["artist"],
        "artistId": _artist_id(track),
        "songCount": len(tracks),
        "duration": sum(int(t["duration"] or 0) for t in tracks),
        "playCount": sum(t["play_count"] for t in tracks),
        "created": min(t["added_at"] for t in tracks),
    }
    for t in tracks:
        if t["cover_path"]:
            album["coverArt"] = str(t["id"])
            break
    if genre := next((t["genre"] for t in tracks if t["genre"]), None):
        album["genre"] = genre
    if year := next((year for item in tracks if (year := _year(item))), None):
        album["year"] = year
    if played := max((t["last_played"] or "" for t in tracks), default=""):
        album["played"] = played
    return album


def _artist(albums: list[dict]) -> dict:
    item = {"id": albums[0]["artistId"], "name": albums[0]["artist"], "albumCount": len(albums)}
    for album in albums:
        if "coverArt" in album:
            item["coverArt"] = album["coverArt"]
            break
    return item


def _legacy_album(album: dict) -> dict:
    return album | {
        "title": album["name"],
        "album": album["name"],
        "parent": album["artistId"],
        "isDir": True,
    }


def _legacy_artist(artist: dict) -> dict:
    return artist | {"title": artist["name"], "artist": artist["name"], "isDir": True}


def _number_id(value: str) -> int:
    if not _SAFE_ID.fullmatch(value) or int(value) > 2**63 - 1:
        raise _missing()
    return int(value)


class Library:
    def __init__(
        self, db: sqlite3.Connection, user: sqlite3.Row, params: Params, request: Request
    ) -> None:
        self.db = db
        self.user_id = user["id"]
        self.username = user["username"]
        self.params = params
        self.request = request
        self.data_dir = Path(request.app.state.data_dir)
        self._tracks: dict[str, sqlite3.Row] | None = None
        self._albums: dict[str, list[sqlite3.Row]] | None = None
        self._artists: dict[str, list[dict]] | None = None

    @property
    def tracks(self) -> dict[str, sqlite3.Row]:
        if self._tracks is None:
            rows = self.db.execute(_MY_TRACKS + " ORDER BY t.id", (self.user_id,))
            self._tracks = {str(track["id"]): track for track in rows}
        return self._tracks

    @property
    def kept(self) -> list[sqlite3.Row]:
        return [track for track in self.tracks.values() if track["library_status"] == "kept"]

    @property
    def albums(self) -> dict[str, list[sqlite3.Row]]:
        if self._albums is None:
            self._albums = defaultdict(list)
            for track in self.kept:
                self._albums[_album_id(track)].append(track)
        return self._albums

    @property
    def artists(self) -> dict[str, list[dict]]:
        if self._artists is None:
            self._artists = defaultdict(list)
            for tracks in self.albums.values():
                album = _album(tracks)
                self._artists[album["artistId"]].append(album)
        return self._artists

    def track(self, track_id: str, *, kept_only: bool = False) -> sqlite3.Row:
        if self._tracks is None:
            row = self.db.execute(
                _MY_TRACKS + " AND t.id=?", (self.user_id, _number_id(track_id))
            ).fetchone()
        else:
            row = self.tracks.get(track_id)
        if row is None or kept_only and row["library_status"] != "kept":
            raise _missing()
        return row

    def accepts_folder(self) -> bool:
        return all(
            folder in {"", "0", _MUSIC_FOLDER} for folder in self.params.all("musicFolderId")
        )


def _browse(lib: Library, operation: str) -> dict:
    params = lib.params
    if operation == "getMusicFolders":
        return {"musicFolders": {"musicFolder": [{"id": 1, "name": "JAMS"}]}}
    if operation in {"getArtists", "getIndexes"}:
        indexes: dict[str, list[dict]] = defaultdict(list)
        if lib.accepts_folder():
            artists = sorted(map(_artist, lib.artists.values()), key=lambda a: _text_key(a["name"]))
            for artist in artists:
                first = _text_key(artist["name"])[:1].upper()
                indexes[first if first.isalpha() else "#"].append(artist)
        content = {
            "ignoredArticles": _IGNORED_ARTICLES,
            "index": [{"name": letter, "artist": artists} for letter, artists in indexes.items()],
        }
        if operation == "getIndexes":
            content["lastModified"] = int(
                max(
                    (datetime.fromisoformat(t["library_added"]).timestamp() for t in lib.kept),
                    default=0,
                )
                * 1000
            )
        return {"artists" if operation == "getArtists" else "indexes": content}
    if operation == "getGenres":
        genres: dict[str, dict] = {}
        for track in lib.kept if lib.accepts_folder() else []:
            if track["genre"]:
                data = genres.setdefault(track["genre"], {"songCount": 0, "albums": set()})
                data["songCount"] += 1
                data["albums"].add(_album_id(track))
        if params.get("f").lower() == "json":
            # The JSON genre representation names the XML text value.
            return {
                "genres": {
                    "genre": [
                        {
                            "value": genre,
                            "songCount": row["songCount"],
                            "albumCount": len(row["albums"]),
                        }
                        for genre, row in sorted(genres.items())
                    ]
                }
            }
        return {
            "genres": {
                "genre": [
                    {
                        "_text": genre,
                        "songCount": row["songCount"],
                        "albumCount": len(row["albums"]),
                    }
                    for genre, row in sorted(genres.items())
                ]
            }
        }
    item_id = params.required("id")
    if operation == "getSong":
        return {"song": _song(lib.track(item_id))}
    if item_id in lib.artists:
        albums = sorted(lib.artists[item_id], key=lambda a: _text_key(a["name"]))
        artist = _artist(albums)
        if operation == "getArtist":
            return {"artist": artist | {"album": albums}}
        if operation in {"getArtistInfo", "getArtistInfo2"}:
            return {
                "artistInfo2" if operation.endswith("2") else "artistInfo": {"similarArtist": []}
            }
        if operation == "getMusicDirectory":
            return {"directory": artist | {"child": list(map(_legacy_album, albums))}}
    if item_id in lib.albums:
        tracks = lib.albums[item_id]
        album = _album(tracks)
        songs = list(map(_song, tracks))
        if operation == "getAlbum":
            return {"album": album | {"song": songs}}
        if operation in {"getAlbumInfo", "getAlbumInfo2"}:
            return {"albumInfo": {}}
        if operation == "getMusicDirectory":
            return {"directory": _legacy_album(album) | {"child": songs}}
    if item_id == _MUSIC_FOLDER and operation == "getMusicDirectory":
        return {
            "directory": {
                "id": _MUSIC_FOLDER,
                "name": "JAMS",
                "child": [_legacy_artist(_artist(albums)) for albums in lib.artists.values()],
            }
        }
    raise _missing()


def _slice(values: list, params: Params, key: str, default: int = 20) -> list:
    offset = params.integer(f"{key}Offset" if key else "offset", 0, maximum=10_000_000)
    count = params.integer(f"{key}Count" if key else "size", default, maximum=1000)
    return values[offset : offset + count]


def _search(lib: Library, operation: str) -> dict:
    params = lib.params
    query_text = params.get("query").strip()
    query = [] if query_text == '""' else query_text.casefold().split()

    def matches(*fields: str) -> bool:
        text = " ".join(fields).casefold()
        return all(word in text for word in query)

    artist_items: list[dict] = []
    album_items: list[dict] = []
    songs: list[sqlite3.Row] = []
    if lib.accepts_folder():
        artist_items = [
            _artist(albums) for albums in lib.artists.values() if matches(albums[0]["artist"])
        ]
        album_items = [
            item
            for albums in lib.artists.values()
            for item in albums
            if matches(item["name"], item["artist"])
        ]
        songs = [
            track
            for track in lib.kept
            if matches(track["title"], track["artist"], _album_name(track))
        ]
    artist_items.sort(key=lambda a: (_text_key(a["name"]), a["id"]))
    album_items.sort(key=lambda a: (_text_key(a["name"]), a["id"]))
    songs.sort(key=lambda s: (s["title"].casefold(), s["id"]))
    artists = _slice(artist_items, params, "artist")
    albums = _slice(album_items, params, "album")
    if operation == "search2":
        artists = list(map(_legacy_artist, artists))
        albums = list(map(_legacy_album, albums))
    return {
        "searchResult" + operation[-1]: {
            "artist": artists,
            "album": albums,
            "song": list(map(_song, _slice(songs, params, "song"))),
        }
    }


def _album_list(lib: Library, operation: str) -> dict:
    params = lib.params
    sort_type = params.required("type")
    albums = [_album(tracks) for tracks in lib.albums.values()] if lib.accepts_folder() else []
    albums.sort(key=lambda album: (_text_key(album["name"]), album["id"]))
    if sort_type == "random":
        random.shuffle(albums)
    elif sort_type == "alphabeticalByArtist":
        albums.sort(key=lambda album: _text_key(album["artist"]))
    elif sort_type == "newest":
        albums.sort(key=lambda album: album["created"], reverse=True)
    elif sort_type == "highest":
        albums = []
    elif sort_type == "frequent":
        albums = sorted(
            (album for album in albums if album["playCount"]),
            key=lambda album: album["playCount"],
            reverse=True,
        )
    elif sort_type == "recent":
        albums = sorted(
            (album for album in albums if album.get("played")),
            key=lambda album: album["played"],
            reverse=True,
        )
    elif sort_type == "starred":
        albums = []
    elif sort_type == "byYear":
        first = params.integer("fromYear", 1, maximum=9999)
        last = params.integer("toYear", 9999, maximum=9999)
        albums = sorted(
            (
                album
                for album in albums
                if min(first, last) <= album.get("year", 0) <= max(first, last)
            ),
            key=lambda album: album.get("year", 0),
            reverse=first > last,
        )
    elif sort_type == "byGenre":
        genre = params.required("genre").casefold()
        albums = [album for album in albums if album.get("genre", "").casefold() == genre]
    elif sort_type != "alphabeticalByName":
        raise ProtocolError(10, "Invalid album list type")
    albums = _slice(albums, params, "", 10)
    if operation == "getAlbumList":
        albums = list(map(_legacy_album, albums))
    return {
        operation.removeprefix("get")[0].lower() + operation.removeprefix("get")[1:]: {
            "album": albums
        }
    }


def _song_list(lib: Library, operation: str) -> dict:
    params = lib.params
    tracks = lib.kept if lib.accepts_folder() else []
    if operation in {"getStarred", "getStarred2"}:
        key = "starred2" if operation.endswith("2") else "starred"
        tracks.sort(key=lambda t: t["library_updated"], reverse=True)
        return {key: {"artist": [], "album": [], "song": list(map(_song, tracks))}}
    genre = params.required("genre") if operation == "getSongsByGenre" else params.get("genre")
    if genre:
        tracks = [t for t in tracks if (t["genre"] or "").casefold() == genre.casefold()]
    if operation == "getRandomSongs":
        if params.get("fromYear") or params.get("toYear"):
            first = params.integer("fromYear", 1, maximum=9999)
            last = params.integer("toYear", 9999, maximum=9999)
            tracks = [t for t in tracks if first <= (_year(t) or 0) <= last]
        random.shuffle(tracks)
        count = params.integer("size", 10, maximum=500)
        return {"randomSongs": {"song": list(map(_song, tracks[:count]))}}
    offset = params.integer("offset", 0)
    count = params.integer("count", 10, maximum=500)
    return {"songsByGenre": {"song": list(map(_song, tracks[offset : offset + count]))}}


def _playlist_payload(
    lib: Library,
    playlist_id: str,
    name: str,
    created_at: str,
    entries: Iterable[sqlite3.Row],
    *,
    full: bool,
) -> dict:
    tracks = list(entries)
    data = {
        "id": playlist_id,
        "name": name,
        "owner": lib.username,
        "public": False,
        "songCount": len(tracks),
        "duration": sum(int(t["duration"] or 0) for t in tracks),
        "created": created_at,
        "changed": created_at,
    }
    if full:
        data["entry"] = list(map(_song, tracks))
    return data


def _preview(lib: Library, *, full: bool) -> dict:
    pending = sorted(
        (t for t in lib.tracks.values() if t["library_status"] == "pending"),
        key=lambda t: (t["library_added"], t["id"]),
    )
    created, changed = lib.db.execute(
        "SELECT MIN(added_at), MAX(updated_at) FROM inbox WHERE user_id=?", (lib.user_id,)
    ).fetchone()
    result = _playlist_payload(
        lib,
        _PREVIEW_PLAYLIST,
        "Preview Inbox",
        created or _date(0),
        pending,
        full=full,
    )
    result["comment"] = "Managed by JAMS"
    result["changed"] = changed or _date(0)
    return result


def _owned_playlist(lib: Library, playlist_id: str) -> sqlite3.Row:
    playlist = lib.db.execute(
        "SELECT * FROM playlists WHERE id=? AND user_id=?", (_number_id(playlist_id), lib.user_id)
    ).fetchone()
    if playlist is None:
        raise _missing()
    return playlist


def _playlist_entries(lib: Library, playlist_id: int) -> list[sqlite3.Row]:
    rows = lib.db.execute(
        """SELECT p.track_id FROM playlist_tracks p
           JOIN inbox i ON i.track_id=p.track_id AND i.user_id=? AND i.status='kept'
           WHERE p.playlist_id=? ORDER BY p.position""",
        (lib.user_id, playlist_id),
    )
    return [lib.tracks[str(row["track_id"])] for row in rows]


def _playlist_data(lib: Library, playlist: sqlite3.Row, *, full: bool) -> dict:
    data = _playlist_payload(
        lib,
        str(playlist["id"]),
        playlist["name"],
        playlist["created_at"],
        _playlist_entries(lib, playlist["id"]),
        full=full,
    )
    data["changed"] = playlist["updated_at"]
    return data


def _playlist_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 100:
        raise ProtocolError(10, "Playlist name must contain 1 to 100 characters")
    return name


def _playlists(lib: Library, operation: str) -> dict:
    db, params = lib.db, lib.params
    if operation == "getPlaylists":
        if params.get("username", lib.username).casefold() != lib.username.casefold():
            raise _forbidden()
        rows = db.execute("SELECT * FROM playlists WHERE user_id=? ORDER BY id", (lib.user_id,))
        items = [_preview(lib, full=False)]
        items.extend(_playlist_data(lib, row, full=False) for row in rows)
        return {"playlists": {"playlist": items}}
    if operation == "getPlaylist":
        playlist_id = params.required("id")
        if playlist_id == _PREVIEW_PLAYLIST:
            return {"playlist": _preview(lib, full=True)}
        return {"playlist": _playlist_data(lib, _owned_playlist(lib, playlist_id), full=True)}
    playlist_id = params.get("playlistId")
    if (
        playlist_id == _PREVIEW_PLAYLIST
        or params.boolean("public")
        or operation == "deletePlaylist"
        and params.get("id") == _PREVIEW_PLAYLIST
    ):
        raise _forbidden()
    if operation == "deletePlaylist":
        playlist = _owned_playlist(lib, params.required("id"))
        db.execute("DELETE FROM playlists WHERE id=?", (playlist["id"],))
        return {}
    if operation == "createPlaylist":
        tracks = [lib.track(track_id, kept_only=True)["id"] for track_id in params.all("songId")]
        if playlist_id:
            playlist = _owned_playlist(lib, playlist_id)
            target_id = playlist["id"]
            if params.get("name"):
                db.execute(
                    "UPDATE playlists SET name=? WHERE id=?",
                    (_playlist_name(params.get("name")), target_id),
                )
        else:
            if (
                db.execute(
                    "SELECT COUNT(*) FROM playlists WHERE user_id=?", (lib.user_id,)
                ).fetchone()[0]
                >= 50
            ):
                raise ProtocolError(0, "Playlist quota exceeded")
            target_id = db.execute(
                "INSERT INTO playlists (name, user_id) VALUES (?, ?)",
                (_playlist_name(params.required("name")), lib.user_id),
            ).lastrowid
    else:
        playlist = _owned_playlist(lib, params.required("playlistId"))
        target_id = playlist["id"]
        track_ids = [t["id"] for t in _playlist_entries(lib, target_id)]
        removals = set()
        for index in params.all("songIndexToRemove"):
            if not re.fullmatch(r"[0-9]{1,6}", index) or int(index) >= len(track_ids):
                raise ProtocolError(10, "Invalid playlist entry index")
            removals.add(int(index))
        tracks = [track_id for index, track_id in enumerate(track_ids) if index not in removals]
        tracks.extend(
            lib.track(track_id, kept_only=True)["id"] for track_id in params.all("songIdToAdd")
        )
        if "name" in params.values:
            db.execute(
                "UPDATE playlists SET name=? WHERE id=?",
                (_playlist_name(params.get("name")), target_id),
            )
    if len(tracks) > 500:
        raise ProtocolError(0, "Playlist track quota exceeded")
    db.execute("UPDATE playlists SET updated_at=? WHERE id=?", (_date(time.time()), target_id))
    db.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (target_id,))
    db.executemany(
        "INSERT INTO playlist_tracks (playlist_id, track_id, position) VALUES (?, ?, ?)",
        ((target_id, track_id, position) for position, track_id in enumerate(tracks)),
    )
    if operation == "createPlaylist":
        return {"playlist": _playlist_data(lib, _owned_playlist(lib, str(target_id)), full=True)}
    return {}


_NOW_PLAYING: OrderedDict[tuple[Path, int, str], tuple[str, float]] = OrderedDict()
_NOW_PLAYING_LOCK = threading.Lock()
_MAX_SCROBBLE_AGE = 30 * 24 * 60 * 60


def _listen(lib: Library, operation: str) -> dict:
    db, params = lib.db, lib.params
    if operation == "getNowPlaying":
        now = time.monotonic()
        with _NOW_PLAYING_LOCK:
            recent = [
                (player, track_id, started)
                for (data, user, player), (track_id, started) in _NOW_PLAYING.items()
                if data == lib.data_dir and user == lib.user_id and now - started < 3600
            ]
        entries = [
            _song(lib.tracks[track_id])
            | {
                "username": lib.username,
                "minutesAgo": int((now - started) / 60),
                "playerId": index,
                "playerName": player,
            }
            for index, (player, track_id, started) in enumerate(recent)
            if track_id in lib.tracks
        ]
        return {"nowPlaying": {"entry": entries}}
    ids = params.all("id")
    if params.all("artistId") or params.all("albumId"):
        raise _forbidden()
    if not ids:
        raise ProtocolError(10, "Missing parameter id")
    if len(ids) > 100:
        raise ProtocolError(10, "Too many track IDs")
    tracks = [lib.track(track_id) for track_id in ids]
    if operation in {"star", "unstar"}:
        new, old = ("kept", "pending") if operation == "star" else ("dismissed", "kept")
        db.executemany(
            "UPDATE inbox SET status=?, updated_at=? WHERE user_id=? AND track_id=? AND status=?",
            ((new, _date(time.time()), lib.user_id, track["id"], old) for track in tracks),
        )
        return {}
    if not params.boolean("submission", True):
        player = params.get("c", "Subsonic client")[:100]
        with _NOW_PLAYING_LOCK:
            key = (lib.data_dir, lib.user_id, player)
            _NOW_PLAYING[key] = (ids[-1], time.monotonic())
            _NOW_PLAYING.move_to_end(key)
            if len(_NOW_PLAYING) > 8192:
                _NOW_PLAYING.popitem(last=False)
        return {}
    times = params.all("time")
    if times and len(times) != len(tracks):
        raise ProtocolError(10, "Supply one scrobble time per track")
    now = time.time()
    played_at = []
    for value in times:
        if not re.fullmatch(r"-?[0-9]{1,19}", value):
            raise ProtocolError(10, "Invalid scrobble time")
        played_at.append(_date(max(now - _MAX_SCROBBLE_AGE, min(now, int(value) / 1000))))
    if not times:
        played_at = [_date(now)] * len(tracks)
    db.executemany(
        "INSERT INTO scrobbles (user_id, track_id, played_at) VALUES (?, ?, ?)",
        ((lib.user_id, track["id"], date) for track, date in zip(tracks, played_at, strict=True)),
    )
    return {}


def _files(lib: Library, operation: str) -> Response:
    params = lib.params
    track_id = params.required("id")
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if operation == "getCoverArt":
        candidates = (
            lib.albums.get(track_id, []) if track_id.startswith("album-") else [lib.track(track_id)]
        )
        source = next(
            (path for t in candidates if (path := media_path(lib.data_dir, t["cover_path"]))), None
        )
        if source is None:
            raise _missing()
        size = params.integer("size", 640, minimum=1, maximum=1200)
        return FileResponse(
            thumbnail(lib.data_dir, source, size),
            media_type="image/jpeg",
            headers=headers,
        )
    track = lib.track(track_id)
    path = media_path(lib.data_dir, track["audio_path"])
    if path is None:
        raise _missing()
    content_type = track["content_type"]
    if not re.fullmatch(r"audio/[a-zA-Z0-9.+-]+", content_type):
        guessed = mimetypes.guess_type(path)[0]
        content_type = (
            guessed if guessed and guessed.startswith("audio/") else "application/octet-stream"
        )
    if operation == "stream":
        target = params.get("format").lower()
        max_rate = params.integer("maxBitRate", 0, maximum=320)
        suffix = _track_ext(track)
        estimated = track["size"] * 8 / track["duration"] / 1000 if track["duration"] else 0
        needs_downsample = max_rate > 0 and (not estimated or estimated > max_rate)
        if target and target not in AUDIO_OUTPUTS and target not in {"raw", suffix}:
            raise ProtocolError(0, "Requested audio format is unavailable")
        if target != "raw" and (bool(target and target != suffix) or needs_downsample):
            output_format = target if target in AUDIO_OUTPUTS else "mp3"
            path, content_type = transcode_audio(lib.data_dir, path, output_format, max_rate)
    if operation == "download":
        filename = re.sub(r"[^\w .-]", "_", track["title"])[:80].strip(". ") or "track"
        return FileResponse(
            path,
            media_type=content_type,
            headers=headers,
            filename=f"{filename}.{_track_ext(track)}",
        )
    return FileResponse(path, media_type=content_type, headers=headers)


def _system(lib: Library, operation: str) -> dict:
    if operation == "tokenInfo":
        if not lib.params.get("apiKey"):
            raise ProtocolError(44, "Invalid API key")
        return {"tokenInfo": {"username": lib.username}}
    if operation == "getUser":
        if lib.params.required("username").casefold() != lib.username.casefold():
            raise _forbidden()
        return {
            "user": {
                "username": lib.username,
                "scrobblingEnabled": True,
                "adminRole": False,
                "settingsRole": False,
                "downloadRole": True,
                "uploadRole": False,
                "playlistRole": True,
                "coverArtRole": True,
                "commentRole": False,
                "podcastRole": False,
                "streamRole": True,
                "jukeboxRole": False,
                "shareRole": False,
                "videoConversionRole": False,
                "folder": [1],
            }
        }
    if operation == "getScanStatus":
        return {"scanStatus": {"scanning": False, "count": len(lib.kept)}}
    if operation == "getLicense":
        return {"license": {"valid": True}}
    return {}


_HANDLERS: dict[str, Callable[[Library, str], dict | Response]] = {
    **dict.fromkeys(
        (
            "getMusicFolders",
            "getIndexes",
            "getMusicDirectory",
            "getGenres",
            "getArtists",
            "getArtist",
            "getArtistInfo",
            "getArtistInfo2",
            "getAlbum",
            "getAlbumInfo",
            "getAlbumInfo2",
            "getSong",
        ),
        _browse,
    ),
    **dict.fromkeys(("search2", "search3"), _search),
    **dict.fromkeys(("getAlbumList", "getAlbumList2"), _album_list),
    **dict.fromkeys(("getStarred", "getStarred2", "getRandomSongs", "getSongsByGenre"), _song_list),
    **dict.fromkeys(
        (
            "getPlaylist",
            "getPlaylists",
            "createPlaylist",
            "updatePlaylist",
            "deletePlaylist",
        ),
        _playlists,
    ),
    **dict.fromkeys(("star", "unstar", "getNowPlaying", "scrobble"), _listen),
    **dict.fromkeys(("stream", "download", "getCoverArt"), _files),
    **dict.fromkeys(("ping", "getLicense", "getUser", "getScanStatus", "tokenInfo"), _system),
}
_MUTATIONS = {"star", "unstar", "scrobble", "createPlaylist", "updatePlaylist", "deletePlaylist"}


def _serve(request: Request, operation: str, params: Params) -> dict | Response:
    _check_version(params)
    if operation == "getOpenSubsonicExtensions":
        return {"openSubsonicExtensions": _EXTENSIONS}
    peer = request.client.host if request.client else "unknown"
    if not _peer_limit.allow(peer):
        raise ProtocolError(0, "Too many requests")
    with closing(connect(request.app.state.db_path)) as db:
        user = _authenticate(db, params, peer)
        if not _request_limit.allow((request.app.state.db_path, user["id"])):
            raise ProtocolError(0, "Too many requests")
        handler = _HANDLERS.get(operation)
        if handler is None:
            raise ProtocolError(0, "Unsupported Subsonic endpoint")
        if operation in _MUTATIONS:
            db.execute("BEGIN IMMEDIATE")
        elif operation not in {"stream", "download", "getCoverArt"}:
            db.execute("BEGIN")
        result = handler(Library(db, user, params, request), operation)
        if operation in _MUTATIONS:
            db.commit()
        return result


@router.api_route("/{operation}", methods=["GET", "POST", "HEAD"], include_in_schema=False)
async def subsonic_endpoint(request: Request, operation: str) -> Response:
    query = request.query_params.multi_items()
    params = Params(query[:_MAX_PARAMS])
    name = operation.removesuffix(".view")
    try:
        params = await _params(request, query)
        if request.method == "HEAD" and name in _MUTATIONS:
            raise _forbidden()
        result = await run_in_threadpool(_serve, request, name, params)
        return result if isinstance(result, Response) else _envelope(params, result)
    except ProtocolError as error:
        return _envelope(params, error=error)
    except MediaCacheError as error:
        return _envelope(params, error=ProtocolError(0, str(error)))
    except (sqlite3.Error, OSError):
        logger.error("Subsonic operation failed due to unavailable local storage")
        return _envelope(params, error=ProtocolError(0, "Local storage is unavailable"))

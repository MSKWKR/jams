"""Canonical public source URLs shared by the API and metadata crawler."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class Source:
    service: str
    kind: str
    key: str
    url: str


VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
HANDLE = re.compile(r"@[A-Za-z0-9_.-]{3,30}")
BANDCAMP = re.compile(r"([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.bandcamp\.com")
SLUG = re.compile(r"[A-Za-z0-9_-]{1,120}")


def canonical_source(url: str) -> Source:
    if (
        not isinstance(url, str)
        or len(url) > 512
        or any(ord(c) <= 32 or ord(c) >= 127 for c in url)
    ):
        raise ValueError("Enter a public YouTube or Bandcamp URL")
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != host
        or "\\" in url
        or "%" in parsed.path
    ):
        raise ValueError("Enter a public HTTPS source URL")
    path = parsed.path.rstrip("/")
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        video = ""
        if host == "youtu.be":
            video = path[1:]
        elif path == "/watch":
            values = parse_qs(parsed.query, max_num_fields=30).get("v", [])
            if len(values) == 1:
                video = values[0]
        elif path.startswith("/shorts/"):
            video = path.removeprefix("/shorts/")
        if VIDEO.fullmatch(video):
            return Source("youtube", "track", video, f"https://www.youtube.com/watch?v={video}")
        channel = path.rsplit("/", 1)[-1]
        handle = path.removeprefix("/")
        if (
            host != "youtu.be"
            and (
                path == "/channel/" + channel
                or (host == "music.youtube.com" and path == "/browse/" + channel)
            )
            and CHANNEL.fullmatch(channel)
        ):
            return Source(
                "youtube", "artist", channel, f"https://www.youtube.com/channel/{channel}"
            )
        if host != "youtu.be" and HANDLE.fullmatch(handle):
            handle = handle.lower()
            return Source("youtube", "artist", handle, f"https://www.youtube.com/{handle}")
    match = BANDCAMP.fullmatch(host)
    if match and match[1] not in {
        "www",
        "api",
        "get",
        "blog",
        "daily",
        "status",
        "help",
        "support",
    }:
        if path in {"", "/music"}:
            return Source("bandcamp", "artist", match[1], f"https://{host}")
        for kind in ("track", "album"):
            prefix = f"/{kind}/"
            if path.startswith(prefix) and SLUG.fullmatch(path.removeprefix(prefix)):
                return Source("bandcamp", kind, f"{match[1]}{path}", f"https://{host}{path}")
    raise ValueError("Enter a supported artist, track, or album URL")

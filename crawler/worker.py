"""Stateless public metadata worker. Shared files carry jobs and bounded results."""

import json
import os
import re
import time
from collections import defaultdict
from datetime import UTC
from html.parser import HTMLParser
from http.client import HTTPException as HTTPProtocolError
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from jams.sources import BANDCAMP, CHANNEL, canonical_source

JOB = re.compile(r"[a-f0-9]{32}\.json")
MAX_PAGE = 3 * 1024 * 1024
MAX_TRACKS = 20
SOURCE_INTERVAL = {
    "www.youtube.com": 1.0,
    "bandcamp.com": 1.0,
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class MetadataHTTP:
    def __init__(self):
        self.opener = build_opener(NoRedirect())
        self.last_request = defaultdict(float)

    def get(self, url: str) -> bytes:
        endpoint = urlsplit(url)
        host = endpoint.hostname or ""
        if (
            endpoint.scheme != "https"
            or endpoint.netloc != host
            or (host != "www.youtube.com" and BANDCAMP.fullmatch(host) is None)
        ):
            raise ValueError("Metadata endpoint is outside the source allowlist")
        service = "bandcamp.com" if host.endswith(".bandcamp.com") else host
        delay = SOURCE_INTERVAL[service] - (time.monotonic() - self.last_request[service])
        if delay > 0:
            time.sleep(delay)
        self.last_request[service] = time.monotonic()
        request = Request(  # noqa: S310 - HTTPS allowlist checked above.
            url,
            headers={
                "User-Agent": "JAMS/1.0 public metadata reader",
                "Accept-Encoding": "identity",
            },
        )
        with self.opener.open(request, timeout=12) as response:
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("Unsupported response encoding")
            # More than a socket timeout is needed to bound trickling responses.
            deadline = time.monotonic() + 12
            contents = bytearray()
            while time.monotonic() < deadline:
                remaining = MAX_PAGE + 1 - len(contents)
                chunk = response.read1(min(65536, remaining))
                if not chunk:
                    return bytes(contents)
                contents.extend(chunk)
                if len(contents) > MAX_PAGE:
                    raise ValueError("Metadata response too large")
            raise TimeoutError("Metadata response timed out")


class Page(HTMLParser):
    def __init__(self, data: bytes):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.links = []
        self.tralbum = {}
        self.feed(data.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "meta" and fields.get("content"):
            key = fields.get("property") or fields.get("name") or fields.get("itemprop")
            if key:
                self.meta[key] = fields["content"][:1000]
        if tag == "a" and fields.get("href") and len(self.links) < 2500:
            self.links.append(fields["href"])
        if fields.get("data-tralbum"):
            value = json.loads(fields["data-tralbum"])
            if isinstance(value, dict):
                self.tralbum = value


def item(source, title=None, artist=None, **kwargs):
    return {
        "url": source.url,
        "title": title,
        "artist": artist,
        **kwargs,
    }


def youtube(http, source):
    if source.kind == "track":
        endpoint = "https://www.youtube.com/oembed?" + urlencode(
            {"url": source.url, "format": "json"}
        )
        reply = json.loads(http.get(endpoint))
        return {"items": [item(source, reply.get("title"), reply.get("author_name"))]}
    channel = source.key
    if channel.startswith("@"):
        page = http.get(source.url)
        match = re.search(rb'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"', page)
        if not match:
            raise ValueError("YouTube channel ID unavailable")
        channel = match[1].decode("ascii")
    if not CHANNEL.fullmatch(channel):
        raise ValueError("Invalid channel ID")
    data = http.get(
        "https://www.youtube.com/feeds/videos.xml?" + urlencode({"channel_id": channel})
    )
    # Decode before inspecting declarations so alternate XML encodings cannot bypass the check.
    feed = data.decode("utf-8-sig")
    if "<!DOCTYPE" in feed.upper() or "<!ENTITY" in feed.upper():
        raise ValueError("Unsafe channel feed")
    root = ElementTree.fromstring(feed)  # noqa: S314 - bounded UTF-8 without DTDs or entities.
    ns = {
        "a": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }
    artist = root.findtext("a:author/a:name", namespaces=ns)
    items = []
    for entry in root.findall("a:entry", namespaces=ns)[:MAX_TRACKS]:
        video = entry.findtext("yt:videoId", namespaces=ns)
        try:
            track = canonical_source(f"https://www.youtube.com/watch?v={video}")
        except ValueError:
            continue
        items.append(
            item(
                track,
                entry.findtext("a:title", namespaces=ns),
                artist,
                release_date=entry.findtext("a:published", namespaces=ns),
            )
        )
    return {"artist": artist, "items": items}


def valid_links(source, page, kinds):
    seen = set()
    for href in page.links:
        try:
            link = canonical_source(urljoin(source.url + "/", href))
        except ValueError:
            continue
        if link.service != source.service or link.kind not in kinds or link.url in seen:
            continue
        if urlsplit(link.url).hostname != urlsplit(source.url).hostname:
            continue
        seen.add(link.url)
        yield link
        if len(seen) == MAX_TRACKS:
            return


def bandcamp(http, source):
    url = source.url + "/music" if source.kind == "artist" else source.url
    page = Page(http.get(url))
    artist = page.tralbum.get("artist") or page.meta.get("og:site_name")
    if source.kind == "artist":
        items = []
        for linked in valid_links(source, page, {"album", "track"}):
            try:
                entries = bandcamp(http, linked)["items"]
            except (OSError, ValueError, TypeError, RecursionError, HTTPProtocolError):
                continue
            items.extend(entries[: MAX_TRACKS - len(items)])
            if len(items) >= MAX_TRACKS:
                break
        return {"artist": artist or source.key, "items": items}
    title = page.meta.get("og:title")
    current = page.tralbum.get("current") or {}
    date_text = page.tralbum.get("album_release_date") or current.get("release_date")
    if date_text:
        from email.utils import parsedate_to_datetime

        try:
            date_text = parsedate_to_datetime(date_text).astimezone(UTC).date().isoformat()
        except (ValueError, TypeError, OverflowError):
            date_text = None
    if source.kind == "track":
        tracks = page.tralbum.get("trackinfo") or []
        first = tracks[0] if tracks else {}
        album = page.tralbum.get("album") or page.meta.get("music:album:title")
        return {
            "items": [
                item(
                    source,
                    first.get("title") or title,
                    artist,
                    album=album,
                    duration=first.get("duration"),
                    release_date=date_text,
                )
            ]
        }
    items = []
    for track in (page.tralbum.get("trackinfo") or [])[:MAX_TRACKS]:
        try:
            track_source = canonical_source(urljoin(source.url, track.get("title_link") or ""))
        except ValueError:
            continue
        if (
            track_source.kind != "track"
            or track_source.service != "bandcamp"
            or (urlsplit(track_source.url).hostname != urlsplit(source.url).hostname)
        ):
            continue
        items.append(
            item(
                track_source,
                track.get("title"),
                artist,
                album=title,
                duration=track.get("duration"),
                release_date=date_text,
            )
        )
    return {"items": items}


ADAPTERS = {"youtube": youtube, "bandcamp": bandcamp}


def run_job(http, job):
    source = canonical_source(job["url"])
    return ADAPTERS[source.service](http, source)


def atomic_json(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=True, allow_nan=False)
    os.replace(temporary, path)


def process_jobs(staging, http):
    incoming, results = staging / "pending", staging / "results"
    incoming.mkdir(parents=True, exist_ok=True)
    results.mkdir(parents=True, exist_ok=True)
    for job_path in sorted(incoming.iterdir()):
        if not JOB.fullmatch(job_path.name) or job_path.is_symlink() or not job_path.is_file():
            continue
        result_path = results / job_path.name
        try:
            if not result_path.exists():
                with job_path.open("rb") as stream:
                    data = stream.read(4097)
                if len(data) > 4096:
                    raise ValueError("Job too large")
                try:
                    result = run_job(http, json.loads(data))
                    result["ok"] = True
                except HTTPError as exc:
                    result = {
                        "ok": False,
                        "retry": exc.code in {429, 500, 502, 503, 504},
                        "reason": f"Source returned HTTP {exc.code}",
                    }
                except (OSError, HTTPProtocolError):
                    result = {
                        "ok": False,
                        "retry": True,
                        "reason": "Source temporarily unavailable",
                    }
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    RecursionError,
                    ElementTree.ParseError,
                ):
                    result = {
                        "ok": False,
                        "retry": False,
                        "reason": "Source metadata unavailable",
                    }
                atomic_json(result_path, result)
            job_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue


def main():
    staging = Path(os.environ.get("JAMS_STAGING_DIR", "/staging"))
    http = MetadataHTTP()
    while True:
        process_jobs(staging, http)
        time.sleep(2)


if __name__ == "__main__":
    main()

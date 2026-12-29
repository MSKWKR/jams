import html
import json

import pytest

from crawler.worker import MetadataHTTP, process_jobs, run_job


class FakeHTTP:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        return self.pages[url]


def test_youtube_feed_discovers_tracks_without_audio():
    url = "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"
    feed_url = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"
    feed = b"""
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
      <author><name>Fixture Artist</name></author>
      <entry><yt:videoId>lQabQf19Q0o</yt:videoId><title>Fixture Track</title>
      <published>2026-12-29T00:00:00Z</published></entry>
    </feed>
    """
    http = FakeHTTP({feed_url: feed})
    assert run_job(http, {"url": url}) == {
        "artist": "Fixture Artist",
        "items": [
            {
                "url": "https://www.youtube.com/watch?v=lQabQf19Q0o",
                "title": "Fixture Track",
                "artist": "Fixture Artist",
                "release_date": "2026-12-29T00:00:00Z",
            }
        ],
    }
    assert http.calls == [feed_url]


def test_bandcamp_uses_track_metadata_and_ignores_preview_file():
    url = "https://fixture.bandcamp.com/album/demo"
    data = {
        "artist": "Fixture Artist",
        "trackinfo": [
            {
                "title": "Fixture Track",
                "title_link": "/track/demo",
                "duration": 123,
                "file": {"mp3-128": "https://audio.invalid/protected"},
            },
            {
                "title": "Other artist",
                "title_link": "https://other.bandcamp.com/track/foo",
            },
        ],
    }
    page = (
        '<meta property="og:title" content="Fixture Album">'
        f'<script data-tralbum="{html.escape(json.dumps(data), quote=True)}"></script>'
    )
    http = FakeHTTP({url: page.encode()})
    assert run_job(http, {"url": url}) == {
        "items": [
            {
                "url": "https://fixture.bandcamp.com/track/demo",
                "title": "Fixture Track",
                "artist": "Fixture Artist",
                "album": "Fixture Album",
                "duration": 123,
                "release_date": None,
            }
        ]
    }
    assert http.calls == [url]


def test_queue_carries_safe_result_for_invalid_source(tmp_path):
    queue = tmp_path / "pending"
    queue.mkdir()
    path = queue / ("0" * 32 + ".json")
    path.write_text(json.dumps({"url": "https://127.0.0.1/private"}))
    http = FakeHTTP({})
    process_jobs(tmp_path, http)
    assert not path.exists()
    assert json.loads((tmp_path / "results" / path.name).read_text()) == {
        "ok": False,
        "retry": False,
        "reason": "Source metadata unavailable",
    }
    assert not http.calls


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "http://www.youtube.com/feed",
        "https://www.youtube.com@evil.test/",
        "https://www.youtube.com:443/",
        "https://abc.bandcamp.com.evil.test/",
    ],
)
def test_http_rejects_non_allowlisted_endpoint(url):
    with pytest.raises(ValueError, match="allowlist"):
        MetadataHTTP().get(url)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_channel_feed_rejects_dtds_in_supported_and_alternate_encodings(encoding):
    channel = "UCabcdefghijklmnopqrstuv"
    feed = '<!DOCTYPE feed [<!ENTITY label "fixture">]><feed>&label;</feed>'
    http = FakeHTTP(
        {
            "https://www.youtube.com/feeds/videos.xml?channel_id=" + channel: feed.encode(encoding),
        }
    )
    with pytest.raises(ValueError):
        run_job(http, {"url": "https://www.youtube.com/channel/" + channel})

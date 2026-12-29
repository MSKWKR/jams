"""The crawler can reach only approved public endpoints, even if DNS changes."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from crawler.proxy import tunnel


class Writer:
    def __init__(self):
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)


async def request(host, address):
    reader = asyncio.StreamReader()
    reader.feed_data(f"CONNECT {host} HTTP/1.1\r\n\r\n".encode())
    writer = Writer()
    records = [(None, None, None, None, (address, 443))]
    with (
        patch.object(
            asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=records)
        ) as resolve,
        patch.object(asyncio, "open_connection", AsyncMock(side_effect=OSError)) as connect,
    ):
        try:
            await tunnel(reader, writer)
        except OSError:
            pass
        return resolve, connect, writer.data


@pytest.mark.parametrize(
    "host", ["127.0.0.1:443", "www.youtube.com:80", "foo.bandcamp.com.evil:443"]
)
def test_proxy_rejects_other_hosts_and_ports(host):
    resolve, connect, reply = asyncio.run(request(host, "8.8.8.8"))
    assert b"403" in reply
    resolve.assert_not_called()
    connect.assert_not_called()


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "10.0.0.1", "224.0.0.1"])
def test_proxy_rejects_nonpublic_addresses(address):
    resolve, connect, _ = asyncio.run(request("www.youtube.com:443", address))
    resolve.assert_awaited_once()
    connect.assert_not_called()


def test_proxy_connects_to_the_verified_ip():
    resolve, connect, _ = asyncio.run(request("example.bandcamp.com:443", "8.8.8.8"))
    resolve.assert_awaited_once()
    connect.assert_awaited_once_with("8.8.8.8", 443)

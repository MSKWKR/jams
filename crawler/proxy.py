"""HTTPS CONNECT relay. The crawler runs on an internal-only Docker network."""

import asyncio
import ipaddress
import re
import socket
from contextlib import suppress

HOST = re.compile(rb"CONNECT (www\.youtube\.com|[a-z0-9-]{1,63}\.bandcamp\.com):443 HTTP/1\.[01]")
SLOTS = asyncio.Semaphore(12)


async def copy(reader, writer):
    while data := await reader.read(32768):
        writer.write(data)
        await writer.drain()


async def tunnel(reader, writer):
    header = await reader.readuntil(b"\r\n\r\n")
    match = HOST.fullmatch(header.split(b"\r\n", 1)[0])
    if not match:
        writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        return
    host = match[1].decode("ascii")
    records = await asyncio.get_running_loop().getaddrinfo(
        host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    # Connect directly to the validated address so DNS can't change between checks.
    address = records[0][4][0]
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        return
    upstream, out = await asyncio.open_connection(address, 443)
    tasks = []
    try:
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        tasks = [
            asyncio.create_task(copy(reader, out)),
            asyncio.create_task(copy(upstream, writer)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        out.close()


async def handle(reader, writer):
    try:
        if not SLOTS.locked():
            async with SLOTS, asyncio.timeout(25):
                await tunnel(reader, writer)
    except (
        OSError,
        ValueError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        pass
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 3128, limit=8192)  # noqa: S104
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

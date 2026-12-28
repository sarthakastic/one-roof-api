"""A small stand-in for Supabase's transaction pooler.

Clients share a few database connections, and each transaction gets a random one. That is what
breaks prepared statements that are reused, or named the same by two clients.
"""

import asyncio
import random
import struct


def _packet(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("!I", len(body) + 4) + body


async def _read(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    kind = await reader.readexactly(1)
    size = struct.unpack("!I", await reader.readexactly(4))[0]
    return kind, await reader.readexactly(size - 4)


class TransactionPooler:
    def __init__(self, host: str, port: int, user: str, database: str, size: int = 3) -> None:
        self.target = (host, port)
        self.user, self.database, self.size = user, database, size
        self.idle: list = []
        self.free = asyncio.Condition()
        self.greeting = b""
        self.used: set[int] = set()

    async def start(self, port: int) -> asyncio.Server:
        for _ in range(self.size):
            reader, writer = await asyncio.open_connection(*self.target)
            params = f"user\0{self.user}\0database\0{self.database}\0\0".encode()
            writer.write(struct.pack("!II", len(params) + 8, 196608) + params)
            greeting = b""
            while True:
                kind, body = await _read(reader)
                assert kind != b"E", body
                assert kind != b"R" or body == b"\0\0\0\0", "The test database must not need a password"
                greeting += _packet(kind, body)
                if kind == b"Z":
                    break
            self.greeting = greeting
            self.idle.append((reader, writer))
        return await asyncio.start_server(self._serve, "127.0.0.1", port)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                size, code = struct.unpack("!II", await reader.readexactly(8))
                await reader.readexactly(size - 8)
                if code == 196608:
                    break
                writer.write(b"N")  # no encryption here
            writer.write(self.greeting)
            message = asyncio.ensure_future(_read(reader))
            while (await message)[0] != b"X":
                message = await self._transaction(message, reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def _transaction(self, message, reader, writer):
        """Pass messages both ways until the transaction ends. Returns the client's next message."""
        async with self.free:
            await self.free.wait_for(lambda: self.idle)
            server = self.idle.pop(random.randrange(len(self.idle)))
        self.used.add(id(server))
        server_reader, server_writer = server
        waiting = 0  # simple queries and syncs the server hasn't finished answering
        answer = asyncio.ensure_future(_read(server_reader))
        while True:
            await asyncio.wait({message, answer}, return_when=asyncio.FIRST_COMPLETED)
            if answer.done():
                kind, body = answer.result()
                writer.write(_packet(kind, body))
                if kind == b"Z":
                    waiting -= 1
                    if body == b"I" and not waiting:
                        break
                answer = asyncio.ensure_future(_read(server_reader))
            elif message.done():
                kind, body = message.result()
                waiting += kind in (b"Q", b"S")
                server_writer.write(_packet(kind, body))
                message = asyncio.ensure_future(_read(reader))
        async with self.free:
            self.idle.append(server)
            self.free.notify()
        return message

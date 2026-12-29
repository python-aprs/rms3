"""
Answer calls through a modem with VARA's TCP interface.

VARA HF and VARA FM take connections themselves: the modem does the
connected mode, and a program gets a command port (lines ended by CR) and,
one port up, a data port that carries a session's bytes both ways. Modems
that copy the interface (VardeFM, xara) work the same.

``VaraLink`` hands each incoming session to ``serve(reader, writer)``, as
``ax253.link`` does with an AX.25 one: the reader is an
``asyncio.StreamReader``, and the writer has the part of ``StreamWriter``
that the gateway uses. What it needs of the interface:

- ``MYCALL <call>`` and ``LISTEN ON``: answer calls to us
- ``CONNECTED <from> <to> ...``: a session starts
- ``BUFFER <n>``: bytes that the modem still has to send
- ``DISCONNECT``: end the session once they are sent
- ``ABORT``: end it now
- ``DISCONNECTED``: it ended, whoever did it
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)

DEFAULT_PORT = 8300
HIGH_WATER = 4096  # bytes waiting in the modem that hold back the writer
REPORT_WAIT = 5.0  # s to wait for the BUFFER that follows a write
IAMALIVE = 150.0  # s; the modem says so every 60


class VaraError(Exception):
    """The modem is gone, or can't go on."""


class VaraTransport:
    """What ``writer.transport`` is: only ``abort()``."""

    def __init__(self, writer: VaraWriter):
        self.writer = writer

    def abort(self) -> None:
        self.writer.abort()


class VaraWriter:
    """The sending side of one session."""

    def __init__(self, link: VaraLink, peer: str, data: asyncio.StreamWriter):
        self.link = link
        self.peer = peer
        self.data = data
        self.transport = VaraTransport(self)
        self.buffered = 0  # as far as we know: what we wrote, then what BUFFER says
        self.reported = asyncio.Event()  # a BUFFER came since the last write
        self.reported.set()
        self.changed = asyncio.Event()
        self.ended = asyncio.Event()
        self.closing: asyncio.Task | None = None

    def get_extra_info(self, name: str, default: object = None) -> object:
        return self.peer if name == "peername" else default

    def write(self, data: bytes) -> None:
        if not data or self.ended.is_set() or self.closing is not None:
            return
        self.buffered += len(data)
        self.reported.clear()
        self.data.write(data)

    async def drain(self) -> None:
        await self.data.drain()
        while self.buffered > HIGH_WATER and not self.ended.is_set():
            self.changed.clear()
            await self.changed.wait()
        if self.ended.is_set():
            raise ConnectionResetError("the VARA session is over")

    def close(self) -> None:
        if self.closing is None:
            self.closing = asyncio.ensure_future(self._finish())

    async def _finish(self) -> None:
        # Commands and data are two connections, so a DISCONNECT could pass
        # the last bytes. BUFFER says that they have arrived.
        try:
            await self.data.drain()
            async with asyncio.timeout(REPORT_WAIT):
                await self.reported.wait()
        except TimeoutError:
            pass
        if not self.ended.is_set():
            self.link.command("DISCONNECT")

    async def wait_closed(self) -> None:
        await self.ended.wait()

    def abort(self) -> None:
        if not self.ended.is_set():
            self.link.command("ABORT")

    # From the command port.

    def on_buffer(self, n: int) -> None:
        self.buffered = n
        self.reported.set()
        self.changed.set()

    def on_end(self) -> None:
        self.ended.set()
        self.reported.set()
        self.changed.set()


class VaraLink:
    """One connection to a modem: ``open()`` it, then ``run()``."""

    def __init__(self, call: str, serve: Callable[..., Awaitable[None]]):
        self.call = call.upper()
        self.serve = serve
        self.session: VaraWriter | None = None
        self.reader: asyncio.StreamReader | None = None
        self.tasks: set[asyncio.Task] = set()

    async def open(self, host: str, port: int = DEFAULT_PORT) -> None:
        """Connect to the modem's two ports and have it answer calls."""
        self.cmd_in, self.cmd = await asyncio.open_connection(host, port)
        try:
            self.data_in, self.data = await asyncio.open_connection(host, port + 1)
        except OSError:
            self.cmd.close()
            raise
        self.command(f"MYCALL {self.call}")
        self.command("LISTEN ON")
        log.info("listening for %s on the modem at %s:%d", self.call, host, port)

    async def run(self) -> None:
        """Serve sessions until the modem goes away, which raises."""
        loops = [
            asyncio.ensure_future(self.read_commands(self.cmd_in)),
            asyncio.ensure_future(self.read_data(self.data_in)),
        ]
        try:
            done, _ = await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            for t in loops:
                t.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            self.end_session()
            self.cmd.close()
            self.data.close()

    def command(self, line: str) -> None:
        log.debug("> %s", line)
        self.cmd.write(line.encode() + b"\r")

    async def read_commands(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                # Not wait_for: Python 3.11's can swallow a cancellation.
                async with asyncio.timeout(IAMALIVE):
                    raw = await reader.readuntil(b"\r")
            except TimeoutError:
                raise VaraError("the modem went silent") from None
            except asyncio.IncompleteReadError:
                raise VaraError("the modem closed its command port") from None
            self.on_line(raw.decode("latin1").strip())

    async def read_data(self, reader: asyncio.StreamReader) -> None:
        while data := await reader.read(4096):
            if self.reader is not None:
                self.reader.feed_data(data)
        raise VaraError("the modem closed its data port")

    def on_line(self, line: str) -> None:
        if not line.startswith(("PTT", "IAMALIVE", "BUFFER")):
            log.debug("< %s", line)
        words = line.split()
        if not words:
            return
        if words[0] == "CONNECTED" and len(words) >= 3:
            self.start_session(words[1].upper(), " ".join(words[3:]))
        elif words[0] == "DISCONNECTED":
            self.end_session()
        elif (
            words[0] == "BUFFER"
            and self.session
            and len(words) > 1
            and words[1].isdigit()
        ):
            self.session.on_buffer(int(words[1]))
        elif words[0] == "WRONG":
            log.warning("the modem didn't take a command")
        elif line == "MISSING SOUNDCARD":
            raise VaraError("the modem lost its audio")

    def start_session(self, peer: str, how: str) -> None:
        self.end_session()
        log.info("call from %s %s", peer, how)
        self.reader = asyncio.StreamReader()
        self.session = VaraWriter(self, peer, self.data)
        task = asyncio.ensure_future(self.serve(self.reader, self.session))
        self.tasks.add(task)
        task.add_done_callback(self._served)

    def _served(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (e := task.exception()) is not None:
            log.error("session failed", exc_info=e)

    def end_session(self) -> None:
        if self.session is not None:
            self.session.on_end()
        if self.reader is not None:
            self.reader.feed_eof()
        self.session = self.reader = None

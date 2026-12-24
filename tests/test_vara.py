"""The gateway behind a modem with VARA's TCP interface, here a stand-in."""

import asyncio
import random

import pytest
from test_rms import GW, PASSWORD, FakeCms, _free_port

from rms import RmsGateway, cli, vara


class FakeModem:
    """A modem's command and data ports, with the far station under our control."""

    def __init__(self) -> None:
        self.port = 0
        self.commands: list[str] = []
        self.heard: asyncio.Queue[str] = asyncio.Queue()
        self.sent = bytearray()  # what the gateway gave us to transmit
        self.report = True  # answer data with BUFFER lines, at once empty
        self.writers: list[asyncio.StreamWriter] = []

    async def start(self) -> int:
        while True:
            port = _free_port()
            try:
                self.servers = [
                    await asyncio.start_server(self._command, "127.0.0.1", port),
                    await asyncio.start_server(self._data, "127.0.0.1", port + 1),
                ]
                return port
            except OSError:
                continue

    def say(self, *lines: str) -> None:
        self.command.write("".join(f"{x}\r" for x in lines).encode())

    async def _command(self, reader, writer) -> None:
        self.command = writer
        self.writers.append(writer)
        try:
            while True:
                line = (await reader.readuntil(b"\r")).decode().strip()
                self.commands.append(line)
                self.heard.put_nowait(line)
                self.say("OK")
                if line in ("DISCONNECT", "ABORT"):
                    self.say("DISCONNECTED")
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    async def _data(self, reader, writer) -> None:
        self.data = writer
        self.writers.append(writer)
        while data := await reader.read(4096):
            self.sent += data
            if self.report:
                self.say(f"BUFFER {len(data)}", "BUFFER 0")
        writer.close()

    async def ready(self) -> None:
        """The gateway is listening."""
        await self.until("LISTEN ON")

    async def until(self, command: str) -> None:
        while await asyncio.wait_for(self.heard.get(), 5) != command:
            pass

    async def transmitted(self, end: bytes) -> bytes:
        async with asyncio.timeout(5):
            while not self.sent.endswith(end):
                await asyncio.sleep(0.005)
        got = bytes(self.sent)
        self.sent.clear()
        return got

    def drop(self) -> None:
        for w in self.writers:
            w.close()
        self.writers.clear()

    def stop(self) -> None:
        self.drop()
        for s in self.servers:
            s.close()


@pytest.fixture
async def modem():
    m = FakeModem()
    m.port = await m.start()
    yield m
    m.stop()


async def stop(task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_relays_a_station_to_the_cms(modem):
    fake = FakeCms()
    gw = RmsGateway(GW, PASSWORD, cms_servers=[await fake.start()], grid="CN87")
    task = asyncio.ensure_future(gw.run_vara("127.0.0.1", modem.port))
    await modem.ready()
    assert modem.commands == [f"MYCALL {GW}", "LISTEN ON"]
    assert gw.interface_up
    modem.say("PENDING", f"CONNECTED w7dg {GW} NARROW", "SN 12.0")
    greeting = await modem.transmitted(b">\r")
    assert greeting.startswith(f"{GW} - Winlink RMS gateway (CN87)\r".encode())
    assert fake.logins == [f"W7DG {GW}"]
    payload = random.Random(7).randbytes(3000).replace(b"BYE", b"") + b"BYE\r"
    modem.data.write(payload)
    assert await modem.transmitted(b"BYE\r") == payload
    # The CMS hung up, so the gateway does once the modem has everything.
    await modem.until("DISCONNECT")
    await asyncio.wait_for(gw.wait_idle(0, poll=0.01), 5)
    # And the next station gets through.
    modem.say(f"CONNECTED N7DEM {GW}")
    await modem.transmitted(b">\r")
    assert fake.logins[-1] == f"N7DEM {GW}"
    modem.say("DISCONNECTED")
    await asyncio.wait_for(gw.wait_idle(0, poll=0.01), 5)
    await stop(task)
    assert not gw.interface_up
    fake.close()


async def test_a_full_modem_holds_the_writer_back(modem):
    modem.report = False
    sessions: asyncio.Queue = asyncio.Queue()

    async def serve(reader, writer):
        sessions.put_nowait((reader, writer))

    link = vara.VaraLink(GW, serve)
    await link.open("127.0.0.1", modem.port)
    task = asyncio.ensure_future(link.run())
    await modem.ready()
    modem.say(f"CONNECTED W7DG {GW}")
    reader, writer = await asyncio.wait_for(sessions.get(), 5)
    assert writer.get_extra_info("peername") == "W7DG"
    assert writer.get_extra_info("socket", 1) == 1
    writer.write(bytes(vara.HIGH_WATER + 1))
    draining = asyncio.ensure_future(writer.drain())
    await asyncio.sleep(0.05)
    assert not draining.done()
    modem.say("BUFFER 100")
    await asyncio.wait_for(draining, 5)
    writer.transport.abort()
    await asyncio.wait_for(writer.wait_closed(), 5)
    assert "ABORT" in modem.commands and await reader.read() == b""
    writer.write(b"too late")
    with pytest.raises(ConnectionResetError):
        await writer.drain()
    await stop(task)


async def test_hangs_up_even_without_a_buffer_report(modem, monkeypatch):
    monkeypatch.setattr(vara, "REPORT_WAIT", 0.05)
    modem.report = False

    async def serve(reader, writer):
        writer.write(b"bye")
        writer.close()
        writer.close()  # once is enough
        writer.write(b"after")

    link = vara.VaraLink(GW, serve)
    await link.open("127.0.0.1", modem.port)
    task = asyncio.ensure_future(link.run())
    await modem.ready()
    modem.say(f"CONNECTED W7DG {GW}")
    await modem.until("DISCONNECT")
    assert await modem.transmitted(b"bye") == b"bye"
    await stop(task)


@pytest.mark.parametrize("how", ["closes", "sound", "silent"])
async def test_reconnects_to_the_modem(modem, how, monkeypatch, caplog):
    if how == "silent":
        monkeypatch.setattr(vara, "IAMALIVE", 0.1)
    failed = []

    async def serve(reader, writer):
        failed.append(await reader.read())  # the lost modem ends the session
        raise RuntimeError("a session's own trouble")

    gw = RmsGateway(GW, PASSWORD)
    monkeypatch.setattr(gw, "serve", serve)
    task = asyncio.ensure_future(gw.run_vara("127.0.0.1", modem.port, retry=0.05))
    await modem.ready()
    modem.say("WRONG", "", f"CONNECTED W7DG {GW}")
    if how == "closes":
        await asyncio.sleep(0.05)
        modem.drop()
    elif how == "sound":
        modem.say("MISSING SOUNDCARD")
    await modem.ready()
    assert failed == [b""] and "session failed" in caplog.text
    await stop(task)


async def test_retries_until_the_modem_is_there():
    port = _free_port()
    gw = RmsGateway(GW, PASSWORD)
    task = asyncio.ensure_future(gw.run_vara("127.0.0.1", port, retry=0.02))
    # Only the command port: not a VARA modem yet.
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", port)
    await asyncio.sleep(0.1)
    assert not task.done() and not gw.interface_up
    await stop(task)
    server.close()


def test_cli(tmp_path, capsys):
    argv = ["--call", GW, "--post-office", "always", "--vara", "127.0.0.1:1"]
    argv += ["--store", str(tmp_path / "po.sqlite"), "--idle-exit", "0.002"]
    assert cli.main(argv) == 0
    with pytest.raises(SystemExit):
        cli.parse_args([*argv, "--beacon-every", "10"])
    assert "not --vara" in capsys.readouterr().err


async def test_several_modems_on_one_gateway(modem, tmp_path):
    """--kiss and --vara together: a call on one, and either can go away."""
    tncs = []

    async def tnc(reader, writer):
        tncs.append(writer)
        await reader.read()

    server = await asyncio.start_server(tnc, "127.0.0.1", 0)
    kiss_port = server.sockets[0].getsockname()[1]
    fake = FakeCms()
    argv = ["--call", GW, "--post-office", "off", "--cms", await fake.start()]
    argv += ["--kiss", f"127.0.0.1:{kiss_port}", "--vara", f"127.0.0.1:{modem.port}"]
    args = cli.parse_args(argv)
    gw = cli.make_gateway(args, PASSWORD)
    task = asyncio.ensure_future(cli.run(gw, args))
    await modem.ready()
    async with asyncio.timeout(5):
        while not (tncs and gw.is_up("127.0.0.1", kiss_port)):
            await asyncio.sleep(0.005)
        assert gw.is_up("127.0.0.1", modem.port)
        tncs[0].close()
        while gw.is_up("127.0.0.1", kiss_port):
            await asyncio.sleep(0.005)
    assert gw.interface_up  # the VARA one still is, and takes calls
    modem.say(f"CONNECTED W7DG {GW}")
    await modem.transmitted(b">\r")
    assert fake.logins == [f"W7DG {GW}"]
    modem.say("DISCONNECTED")
    await asyncio.wait_for(gw.wait_idle(0, poll=0.01), 5)
    await stop(task)
    assert not gw.interface_up
    server.close()
    fake.close()

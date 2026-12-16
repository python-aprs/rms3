"""Beacons on the gateway's interface and the Winlink gateway directory."""

import asyncio
import functools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs, urlparse

import pytest
from ax253 import Frame

from rms import Beacon, Channel, RmsGateway, WinlinkApi, cli, directory, keep_registered
from rms.beacon import send_beacons
from rms.directory import ApiError

GW = "N0CALL-10"

# -- beacons ---------------------------------------------------------------


def test_beacon_frame():
    frame = Beacon(path=("WIDE1-1",)).frame(GW, "N0CALL-10 - Winlink RMS gateway (CN87)")
    assert str(frame) == "N0CALL-10>ID,WIDE1-1:N0CALL-10 - Winlink RMS gateway (CN87)"
    frame = Beacon(text="QRV 145.050", destination="BEACON").frame(GW, "unused")
    assert str(frame) == "N0CALL-10>BEACON:QRV 145.050"
    with pytest.raises(ValueError):
        Beacon(interval=0)


async def test_send_beacons_repeats_and_survives_errors():
    sent = []

    def write(frame):
        sent.append(frame)
        if len(sent) == 2:
            raise OSError("TNC went away")

    beacon = Beacon(text="hi", interval=0.01, initial_delay=0)
    task = asyncio.ensure_future(send_beacons(write, GW, beacon))
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(sent) >= 4
    assert all(bytes(f) == bytes(sent[0]) for f in sent)


def unkiss(data: bytes) -> list[Frame]:
    """The AX.25 frames in a KISS byte stream."""
    frames = []
    for chunk in data.split(b"\xc0"):
        if len(chunk) > 1:
            body = chunk[1:].replace(b"\xdb\xdc", b"\xc0").replace(b"\xdb\xdd", b"\xdb")
            frames.append(Frame.from_bytes(body))
    return frames


async def test_run_kiss_beacons_while_connected():
    heard = bytearray()
    got_two = asyncio.Event()
    gw = RmsGateway(
        GW, "pw", grid="CN87", beacon=Beacon(interval=0.05, initial_delay=0.01)
    )

    async def tnc(reader, writer):
        while data := await reader.read(1024):
            heard.extend(data)
            if heard.count(b"\xc0") >= 4:
                got_two.set()
                break
        writer.close()

    server = await asyncio.start_server(tnc, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    assert not gw.interface_up
    task = asyncio.ensure_future(gw.run_kiss("127.0.0.1", port, retry=10))
    await asyncio.wait_for(got_two.wait(), 5)
    assert gw.interface_up
    frames = unkiss(bytes(heard))
    assert [str(f) for f in frames[:2]] == [
        "N0CALL-10>ID:N0CALL-10 - Winlink RMS gateway (CN87)"
    ] * 2
    await asyncio.sleep(0.1)  # the TNC hung up
    assert not gw.interface_up
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    server.close()


# -- the gateway directory -------------------------------------------------


def test_channel_record():
    ch = Channel(callsign="n0call-10", grid="CN87AA", frequency=145_050_000, power=25)
    assert ch.record() == {
        "BaseCallsign": "N0CALL",
        "Callsign": "N0CALL-10",
        "GridSquare": "CN87AA",
        "Frequency": 145050000,
        "Mode": 0,
        "Baud": 1200,
        "Power": 25,
        "Height": 0,
        "Gain": 0,
        "Direction": 0,
        "Hours": "24/7",
        "ServiceCode": "PUBLIC",
    }
    assert Channel(callsign=GW, grid="CN87", frequency=1, baud=9600).mode == 3
    assert Channel(callsign=GW, grid="CN87", frequency=1, baud=300, mode=0).mode == 0
    with pytest.raises(ValueError):
        Channel(callsign=GW, grid="CN87", frequency=1, baud=300)


class FakeApi:
    """api.winlink.org on localhost: records requests, answers from a list."""

    def __init__(self):
        self.requests = []
        self.answers = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                url = urlparse(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                api.requests.append(
                    (url.path, parse_qs(url.query), body, dict(self.headers))
                )
                status, answer = api.answers.pop(0) if api.answers else (200, {})
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.root = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_api():
    api = FakeApi()
    yield api
    api.close()


async def test_api_posts_channel_and_version(fake_api):
    api = WinlinkApi("KEY123", root=fake_api.root)
    ch = Channel(callsign=GW, grid="CN87AA", frequency=145_050_000)
    fake_api.answers = [(200, {"ResponseStatus": None}), (200, {"ResponseStatus": {}})]
    await api.add_channel(ch)
    await api.add_version(GW, version="1.2.3", comments="test")
    (path, query, body, headers), (vpath, _, vbody, _) = fake_api.requests
    assert path == "/channel/add"
    assert query == {"key": ["KEY123"], "format": ["json"]}
    assert body == {**ch.record(), "Key": "KEY123"}
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"].startswith("rms3/")
    assert vpath == "/version/add"
    assert vbody == {
        "Callsign": GW,
        "Program": "rms3",
        "Version": "1.2.3",
        "Comments": "test",
        "Key": "KEY123",
    }


async def test_api_errors(fake_api):
    api = WinlinkApi("KEY123", root=fake_api.root)
    fake_api.answers = [
        (200, {"ResponseStatus": {"ErrorCode": "Unauthorized", "Message": "bad key"}}),
        (500, {"ResponseStatus": {"Message": "boom"}}),
        (404, []),
    ]
    with pytest.raises(ApiError, match="Unauthorized: bad key"):
        await api.add_version(GW)
    with pytest.raises(ApiError, match="HTTP 500: boom"):
        await api.add_version(GW)
    with pytest.raises(ApiError, match="HTTP 404"):
        await api.add_version(GW)
    with pytest.raises(ValueError):
        WinlinkApi("")


class RecordingApi:
    def __init__(self, fail=0):
        self.calls = []
        self.fail = fail

    async def add_version(self, callsign):
        self.calls.append("version")

    async def add_channel(self, channel):
        if self.fail:
            self.fail -= 1
            raise ApiError("try later")
        self.calls.append("channel")


async def test_keep_registered_schedule():
    api = RecordingApi(fail=1)
    up = False
    ch = Channel(callsign=GW, grid="CN87", frequency=145_050_000)
    task = asyncio.ensure_future(
        keep_registered(
            cast(WinlinkApi, api),
            ch,
            ready=lambda: up,
            channel_interval=0.1,
            version_interval=10,
            retry=0.02,
            poll=0.01,
        )
    )
    await asyncio.sleep(0.1)
    assert api.calls == []  # the interface is down: nothing posted
    up = True
    await asyncio.sleep(0.35)
    up = False
    await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    # The version once, the channel after one failed try and then every 0.1 s.
    assert api.calls[0] == "version"
    assert api.calls.count("version") == 1
    assert 2 <= api.calls.count("channel") <= 4


def test_program_version():
    assert directory.program_version()


# -- the command line ------------------------------------------------------


def test_cli_beacon_and_channel(monkeypatch, capsys, tmp_path):
    args = cli.parse_args(["--call", GW, "--post-office", "off"])
    assert cli.make_beacon(args) is None and cli.make_channel(args) is None
    args = cli.parse_args(
        ["--call", GW, "--grid", "CN87AA", "--beacon-every", "10", "--beacon-path",
         "WIDE1-1, WIDE2-1", "--frequency", "145.05", "--power", "25", "--baud", "9600"]
    )  # fmt: skip
    assert cli.make_beacon(args) == Beacon(
        text="", destination="ID", path=["WIDE1-1", "WIDE2-1"], interval=600
    )
    channel = cli.make_channel(args)
    assert channel is not None
    assert (channel.frequency, channel.mode, channel.power) == (145_050_000, 3, 25)
    with pytest.raises(SystemExit):
        cli.parse_args(["--call", GW, "--frequency", "145.05"])  # needs --grid
    with pytest.raises(SystemExit):
        cli.parse_args(["--call", GW, "--beacon-every", "-1"])
    monkeypatch.setenv("WINLINK_GW_PASSWORD", "pw")
    monkeypatch.delenv("WINLINK_API_KEY", raising=False)
    argv = ["--call", GW, "--grid", "CN87", "--frequency", "145.05"]
    assert cli.main([*argv, "--store", str(tmp_path / "po")]) == 2
    assert "WINLINK_API_KEY" in capsys.readouterr().err


def test_cli_registers_while_the_interface_is_up(fake_api, monkeypatch):
    """--frequency with a key: the gateway lists itself once its TNC answers."""
    monkeypatch.setattr(
        cli, "keep_registered", functools.partial(keep_registered, poll=0.01)
    )

    async def main():
        async def tnc(reader, writer):
            await reader.read()
            writer.close()

        server = await asyncio.start_server(tnc, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        args = cli.parse_args(
            ["--call", GW, "--grid", "CN87", "--frequency", "145.05", "--post-office",
             "off", "--kiss", f"127.0.0.1:{port}", "--idle-exit", "0.01"]
        )  # fmt: skip
        gw = cli.make_gateway(args, "pw")
        await cli.run(gw, args, WinlinkApi("KEY", root=fake_api.root))
        server.close()

    asyncio.run(main())
    assert [r[0] for r in fake_api.requests] == ["/version/add", "/channel/add"]

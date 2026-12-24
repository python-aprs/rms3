# rms3

A Winlink RMS gateway for Python, with a B2F post office for when the
internet is down. It runs AX.25 connected mode with
[ax253](https://github.com/python-aprs/ax253) over a KISS TNC such as Dire
Wolf ([kiss3](https://github.com/python-aprs/kiss3)).

```sh
pip install rms3
```

## The gateway

`RmsGateway` answers connections to the gateway callsign. Each station is
logged in to the Winlink CMS under its own callsign (Secure Gateway Login,
as the Linux RMS Gateway does), and its session is relayed both ways:

```python
import asyncio
from rms import RmsGateway, Store

gw = RmsGateway(
    "N0CALL-10",
    password,  # the gateway callsign's Winlink password
    grid="CN87",
    store=Store("postoffice.sqlite"),
)
asyncio.run(gw.run_kiss("localhost", 8001))
```

`run_kiss` connects to a KISS TCP port and reconnects when it drops. To use
a `LinkEndpoint` you already have (another TNC, a KISS port number, APRS on
the same radio), call `gw.attach(endpoint)` instead. `gw.serve` is an
`asyncio.start_server`-style callback, so a gateway can answer over TCP too.

### Other modems

Any modem with a KISS TCP port works as it is. For
[Modem73](https://github.com/RFnexus/modem73), pick the AX.25 settings to
match its frames: `--paclen 238` fills a 256-byte one (16 bytes of AX.25
header and 2 of length), and its slower turnaround wants `--t1 25`.

A modem with VARA's TCP interface (VARA HF, VARA FM, or one compatible with
them) does the connected mode itself. `run_vara` answers its calls:

```python
asyncio.run(gw.run_vara("localhost", 8300))  # the data port is 8301
```

### Several modems at once

One gateway can answer on any number of modems in one process:

```python
await asyncio.gather(
    gw.run_kiss("localhost", 8001),
    gw.run_kiss("localhost", 8002, config=LinkConfig(n1=238, t1=25)),
    gw.run_vara("localhost", 8300),
)
```

They share the CMS login and the post office, and a beacon goes out on each
KISS port. The gateway doesn't keep modems that share a channel from sending
at the same time; that is up to their own carrier sense.

## Beacons

With a `Beacon`, `run_kiss` sends a UI frame from the gateway callsign on
its KISS interface every `interval` seconds, so stations scanning the
channel know it's there:

```python
from rms import Beacon

gw = RmsGateway("N0CALL-10", password, grid="CN87", beacon=Beacon(interval=600))
# N0CALL-10>ID:N0CALL-10 - Winlink RMS gateway (CN87)
```

`Beacon(text=..., destination=..., path=("WIDE1-1",))` changes what's sent.
`rms.beacon.send_beacons(write, call, beacon)` sends one on any interface
you write frames to yourself.

## The gateway directory

`rms.directory` keeps the gateway listed in the Winlink gateway directory
(the channel list Winlink Express, Pat and the winlink.org map show), as
the Linux RMS Gateway's `rmsgw_aci` does: it posts the channel record to
api.winlink.org every two hours less a minute, and the program version
daily, but only while the radio interface is up.

```python
from rms import Channel, WinlinkApi, keep_registered

channel = Channel(callsign="N0CALL-10", grid="CN87AA", frequency=145_050_000, power=25)
api = WinlinkApi(key)  # your Winlink web service access key
await keep_registered(api, channel, ready=lambda: gw.interface_up)
```

The Winlink web API needs an access key, which the Winlink Development Team
issues per program. rms3 doesn't come with one, so you'll need to ask the
WDT for a key and pass it in.

## Post office mode

With a `Store`, the gateway becomes a post office when no CMS can be
reached, like RMS Relay's post office:

- It answers B2F itself and keeps every message a station sends, in SQLite.
- Mail for a callsign (`W7DG`, `W7DG@winlink.org`) is handed over when that
  station connects to the gateway, as itself or by asking for the account
  with `;FW` (Winlink Express and Pat do this for extra accounts).
- Mail for anything else (email addresses, stations that never connect)
  stays in the store until it expires. It isn't sent on to the CMS later.

`post_office="fallback"` (the default) does this only when every CMS is
unreachable; a CMS that refuses the login still gets a "Sorry" and a hang
up. `post_office="always"` answers every connection locally, with no CMS or
password, and `"off"` turns it off.

## The parts

- `rms.cms.login` logs a user in through the gateway and returns a
  `CmsSession` (streams with the CMS keepalives taken out).
- `rms.postoffice.serve` runs the CMS side of a B2F session over any
  asyncio streams, with a `Store` for the mail.
- `rms.vara` answers calls through a modem with VARA's TCP interface.
- `rms.lzhuf` is the B2 compression Winlink uses, byte for byte the same as
  wl2k-go's.

## Command line

```sh
WINLINK_GW_PASSWORD=... rms-gateway --call N0CALL-10 --kiss localhost:8001 --grid CN87
rms-gateway --list --store postoffice.sqlite        # the post office's mail
```

Answer calls through a VARA modem instead of a KISS one:

```sh
WINLINK_GW_PASSWORD=... rms-gateway --call N0CALL-10 --vara localhost:8300 --grid CN87
```

Or through several, with AX.25 settings for one KISS port after commas (the
options of the same names set them for the rest):

```sh
WINLINK_GW_PASSWORD=... rms-gateway --call N0CALL-10 --grid CN87 \
    --kiss localhost:8001 --kiss localhost:8002,paclen=238,t1=25 --vara localhost:8300
```

Beacon every 10 minutes and stay listed in the gateway directory:

```sh
WINLINK_GW_PASSWORD=... WINLINK_API_KEY=... rms-gateway --call N0CALL-10 \
    --grid CN87AA --beacon-every 10 --frequency 145.05 --power 25 --height 30
```

`rms-gateway --help` lists the AX.25 settings (`--paclen`, `--window`,
`--t1`, `--retries`), `--cms` fallbacks, `--banner`, `--post-office`, the
beacon and directory settings, and `--idle-exit`, which stops the gateway
after a quiet spell.

## Development

```sh
uv sync
uv run pytest       # the wl2k-go interop tests need Go, and are skipped without it
uv run ruff check && uv run ruff format --check && uv run ty check
```

The interop tests build `tests/b2fclient`, a client on wl2k-go's fbb
package (the B2F code Pat uses), and swap mail through the gateway with it.

The LZHUF code is ported from wl2k-go's lzhuf package, Copyright (c)
2014-2017 Martin Hebnes Pedersen (LA5NTA), MIT license.

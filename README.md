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
- `rms.lzhuf` is the B2 compression Winlink uses, byte for byte the same as
  wl2k-go's.

## Command line

```sh
WINLINK_GW_PASSWORD=... rms-gateway --call N0CALL-10 --kiss localhost:8001 --grid CN87
rms-gateway --list --store postoffice.sqlite        # the post office's mail
```

`rms-gateway --help` lists the AX.25 settings (`--paclen`, `--window`,
`--t1`, `--retries`), `--cms` fallbacks, `--banner`, `--post-office`, and
`--idle-exit`, which stops the gateway after a quiet spell.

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

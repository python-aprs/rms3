"""
Run a Winlink RMS gateway on a Dire Wolf (or any KISS TCP) port.

Stations that connect to ``--call`` are logged in to the Winlink CMS under
their own callsigns, and their sessions are relayed both ways::

    $ WINLINK_GW_PASSWORD=... rms-gateway --call N0CALL-10 \\
        --kiss localhost:8001 --grid CN87

The password is the gateway callsign's Winlink password. When no CMS can be
reached, the gateway answers B2F itself as a post office (``--post-office
fallback``, the default): mail is kept in ``--store`` and handed to each
addressed station when it connects here. ``--post-office always`` needs no
CMS or password at all. List the post office's mail with ``--list``.

``--beacon-every 10`` sends an ID beacon on the KISS interface every 10
minutes. With ``--frequency`` (MHz) and a ``WINLINK_API_KEY``, the gateway
keeps itself listed in the Winlink gateway directory while its interface is
up::

    $ WINLINK_API_KEY=... rms-gateway --call N0CALL-10 --grid CN87AA \\
        --frequency 145.05 --power 25 --height 30 --beacon-every 10

``--vara localhost:8300`` answers calls through a modem with VARA's TCP
interface instead of AX.25 over KISS. One gateway can serve several modems:
repeat ``--kiss`` and ``--vara``, giving a KISS port AX.25 settings of its
own after commas::

    $ rms-gateway --call N0CALL-10 --kiss localhost:8001 \\
        --kiss localhost:8002,paclen=238,t1=25 --vara localhost:8300

With ``--idle-exit``, it exits after that many minutes without a connection.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any

from ax253.link import LinkConfig

from .beacon import Beacon
from .cms import DEFAULT_SERVER
from .directory import Channel, WinlinkApi, keep_registered
from .gateway import RmsGateway
from .postoffice import Store, decode_subject

LINK_SETTINGS = {"paclen": int, "window": int, "t1": float, "retries": int}


@dataclass(frozen=True)
class Port:
    """A modem's TCP address, with the AX.25 settings given for it."""

    host: str
    port: int
    settings: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> Port:
        """``[host:]port``, for ``--vara``."""
        host, _, port = text.rpartition(":")
        if not port.isdecimal() or not 0 < int(port) < 65536:
            raise argparse.ArgumentTypeError(f"{text!r} isn't HOST:PORT")
        return cls(host or "localhost", int(port))

    @classmethod
    def parse_kiss(cls, text: str) -> Port:
        """``[host:]port[,paclen=238,...]``."""
        address, *rest = text.split(",")
        settings: dict[str, Any] = {}
        for item in rest:
            name, _, value = item.strip().partition("=")
            try:
                settings[name] = LINK_SETTINGS[name](value)
            except (KeyError, ValueError):
                raise argparse.ArgumentTypeError(
                    f"{item!r} isn't one of {', '.join(LINK_SETTINGS)}, = and a number"
                ) from None
        at = cls.parse(address)
        return cls(at.host, at.port, settings)

    def link_config(self, args: argparse.Namespace) -> LinkConfig:
        """Its own settings, and the command line's for the others."""
        s = {name: getattr(args, name) for name in LINK_SETTINGS} | self.settings
        return LinkConfig(n1=s["paclen"], k=s["window"], t1=s["t1"], n2=s["retries"])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="rms-gateway", description=(__doc__ or "").strip().splitlines()[0]
    )
    p.add_argument("--call", help="gateway callsign with SSID, e.g. N0CALL-10")
    p.add_argument(
        "--kiss",
        action="append",
        type=Port.parse_kiss,
        metavar="HOST:PORT[,SETTING=N...]",
        help="KISS TCP port (default localhost:8001, without --vara), repeat for more; "
        "settings are paclen, window, t1 and retries, for this port only",
    )
    p.add_argument(
        "--vara",
        action="append",
        type=Port.parse,
        metavar="HOST:PORT",
        help="command port of a VARA modem, repeat for more",
    )
    p.add_argument(
        "--cms",
        action="append",
        help=f"CMS host[:port], repeat for fallbacks (default {DEFAULT_SERVER})",
    )
    p.add_argument("--grid", default="", help="grid square for the greeting")
    p.add_argument("--banner", help="file of extra lines for the greeting")
    p.add_argument(
        "--post-office",
        choices=["off", "fallback", "always"],
        default="fallback",
        help="answer B2F locally: when no CMS can be reached (default), always, or never",
    )
    p.add_argument("--store", default="postoffice.sqlite", help="post office mail file")
    p.add_argument("--keep-days", type=float, default=30, help="post office mail expiry")
    p.add_argument(
        "--list", action="store_true", help="list the post office's mail and exit"
    )
    p.add_argument("--waiting", action="store_true", help="with --list: undelivered only")
    p.add_argument("--paclen", type=int, default=128, help="bytes per I frame")
    p.add_argument("--window", type=int, default=4, help="I frames outstanding (1-7)")
    p.add_argument("--t1", type=float, default=6.0, help="base retry time, seconds")
    p.add_argument("--retries", type=int, default=10, help="tries before dropping a link")
    p.add_argument(
        "--idle-exit", type=float, default=0, help="exit after this many idle minutes"
    )
    b = p.add_argument_group("beacon")
    b.add_argument(
        "--beacon-every", type=float, default=0, help="minutes between beacons (0: none)"
    )
    b.add_argument("--beacon-text", default="", help="default: the greeting's first line")
    b.add_argument("--beacon-to", default="ID", help="beacon destination (default ID)")
    b.add_argument("--beacon-path", default="", help="digipeaters, comma separated")
    d = p.add_argument_group(
        "gateway directory",
        "List the gateway on winlink.org while the (first) KISS interface is up. Needs the "
        "web service access key the Winlink Development Team issued you, in "
        "WINLINK_API_KEY, and --frequency.",
    )
    d.add_argument("--frequency", type=float, help="channel frequency, MHz")
    d.add_argument("--baud", type=int, default=1200, help="1200, 2400, 4800 or 9600")
    d.add_argument("--power", type=int, default=0, help="watts")
    d.add_argument("--height", type=int, default=0, help="antenna height, feet")
    d.add_argument("--gain", type=int, default=0, help="antenna gain, dBi")
    d.add_argument("--direction", type=int, default=0, help="antenna azimuth, 0 = omni")
    d.add_argument("--hours", default="24/7", help="hours of operation")
    d.add_argument("--service-code", default="PUBLIC", help="e.g. PUBLIC or EMCOMM")
    p.add_argument("-v", "--verbose", action="count", default=0)
    args = p.parse_args(argv)
    if not args.list and not args.call:
        p.error("--call is required")
    args.vara = args.vara or []
    if not args.kiss:
        args.kiss = [] if args.vara else [Port("localhost", 8001)]
    ports = [(x.host, x.port) for x in args.kiss + args.vara]
    if len(set(ports)) < len(ports):
        p.error("the same --kiss or --vara port twice")
    if not all(1 <= x.settings.get("window", args.window) <= 7 for x in args.kiss):
        p.error("--window must be 1-7")
    if args.frequency is not None and not args.grid:
        p.error("--frequency (the gateway directory) needs --grid")
    if not args.kiss and (args.frequency is not None or args.beacon_every):
        p.error("--beacon-every and --frequency are for packet channels, not --vara")
    if args.beacon_every < 0:
        p.error("--beacon-every can't be negative")
    return args


def make_beacon(args: argparse.Namespace) -> Beacon | None:
    if not args.beacon_every:
        return None
    return Beacon(
        text=args.beacon_text,
        destination=args.beacon_to,
        path=[c.strip() for c in args.beacon_path.split(",") if c.strip()],
        interval=args.beacon_every * 60,
    )


def make_channel(args: argparse.Namespace) -> Channel | None:
    if args.frequency is None:
        return None
    return Channel(
        callsign=args.call,
        grid=args.grid,
        frequency=round(args.frequency * 1_000_000),
        baud=args.baud,
        power=args.power,
        height=args.height,
        gain=args.gain,
        direction=args.direction,
        hours=args.hours,
        service_code=args.service_code,
    )


def when(t: float | None) -> str:
    if t is None:
        return "waiting"
    return datetime.datetime.fromtimestamp(t, datetime.UTC).strftime("%Y-%m-%d %H:%MZ")


def list_mail(store: Store, waiting: bool) -> None:
    for mid, received, via, sender, subject, address, delivered in store.listing():
        if waiting and delivered is not None:
            continue
        print(
            f"{mid:12}  {when(received)}  via {via:9}  {sender} -> {address}  "
            f"[{when(delivered)}]  {decode_subject(subject)}"
        )


def make_gateway(args: argparse.Namespace, password: str) -> RmsGateway:
    store = None
    if args.post_office != "off":
        store = Store(args.store)
        if n := store.expire(args.keep_days):
            logging.info("post office: expired %d messages", n)
    banner = []
    if args.banner:
        with open(args.banner) as f:
            banner = f.read().splitlines()
    return RmsGateway(
        args.call,
        password,
        cms_servers=args.cms or [DEFAULT_SERVER],
        store=store,
        post_office=args.post_office,
        grid=args.grid,
        banner=banner,
        beacon=make_beacon(args),
    )


async def run(
    gw: RmsGateway, args: argparse.Namespace, api: WinlinkApi | None = None
) -> None:
    modems = [gw.run_kiss(x.host, x.port, config=x.link_config(args)) for x in args.kiss]
    modems += [gw.run_vara(x.host, x.port) for x in args.vara]
    tasks = [asyncio.ensure_future(m) for m in modems]
    channel = make_channel(args)
    if api is not None and channel is not None:
        first = args.kiss[0]
        tasks.append(
            asyncio.ensure_future(
                keep_registered(
                    api, channel, ready=lambda: gw.is_up(first.host, first.port)
                )
            )
        )
    if args.idle_exit > 0:
        await gw.wait_idle(args.idle_exit * 60)
        logging.info("no connections for %g min, exiting", args.idle_exit)
        for t in tasks:
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=args.idle_exit > 0)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list:
        with Store(args.store) as store:
            list_mail(store, args.waiting)
        return 0
    logging.basicConfig(
        level=logging.DEBUG if args.verbose > 1 else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.verbose:
        logging.getLogger("ax253.link").setLevel(logging.DEBUG)
    password = os.environ.get("WINLINK_GW_PASSWORD", "")
    if not password and args.post_office != "always":
        print(
            "set WINLINK_GW_PASSWORD to the gateway's Winlink password", file=sys.stderr
        )
        return 2
    api = None
    if args.frequency is not None:
        key = os.environ.get("WINLINK_API_KEY", "")
        if not key:
            print(
                "set WINLINK_API_KEY to your Winlink web service access key "
                "to list the gateway (--frequency)",
                file=sys.stderr,
            )
            return 2
        api = WinlinkApi(key)
    gw = None
    try:
        gw = make_gateway(args, password)
        asyncio.run(run(gw, args, api))
    except KeyboardInterrupt:
        pass
    finally:
        if gw is not None and gw.store is not None:
            gw.store.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

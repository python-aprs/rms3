"""
Register a gateway in the Winlink gateway directory.

The Winlink web API (api.winlink.org) keeps the channel list that Winlink
Express, Pat and winlink.org's map show. A gateway posts its channel record
(``/channel/add``) about every two hours to stay listed, and the program and
version it runs (``/version/add``) daily, as the Linux RMS Gateway's
``rmsgw_aci`` does. ``keep_registered`` does both on that schedule.

Every request needs a web service access key. The Winlink Development Team
issues one per program, so rms3 doesn't ship one: pass the key you were
issued (``WinlinkApi(key)``). No HTTP library is needed; requests go
through ``urllib`` in a worker thread.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import urlencode

log = logging.getLogger(__name__)

API_ROOT = "https://api.winlink.org"
CHANNEL_INTERVAL = 7140.0
"""Seconds between channel updates: rmsgw's two hours less a minute."""
VERSION_INTERVAL = 86400.0
"""Seconds between version updates: daily."""

PACKET_MODES = {1200: 0, 2400: 1, 4800: 2, 9600: 3}
"""Winlink's mode codes for packet channels, by baud rate."""


def program_version() -> str:
    try:
        return version("rms3")
    except PackageNotFoundError:  # pragma: no cover - running from a checkout
        return "0"


class ApiError(Exception):
    """The Winlink API answered with an error."""


@dataclass(kw_only=True)
class Channel:
    """A gateway channel, as the directory lists it."""

    callsign: str
    """The gateway callsign with SSID."""
    grid: str
    """Maidenhead grid square, 6 characters if you know them."""
    frequency: int
    """In Hz."""
    baud: int = 1200
    mode: int | None = None
    """Winlink's mode code; by default the packet mode for ``baud``."""
    power: int = 0
    """Watts."""
    height: int = 0
    """Antenna height, feet."""
    gain: int = 0
    """Antenna gain, dBi."""
    direction: int = 0
    """Antenna direction in degrees, 0 for omnidirectional."""
    hours: str = "24/7"
    service_code: str = "PUBLIC"

    def __post_init__(self) -> None:
        self.callsign = self.callsign.upper()
        if self.mode is None:
            if self.baud not in PACKET_MODES:
                raise ValueError(f"no packet mode for {self.baud} baud; pass mode=")
            self.mode = PACKET_MODES[self.baud]

    @property
    def base_callsign(self) -> str:
        return self.callsign.split("-", 1)[0]

    def record(self) -> dict[str, Any]:
        """The ``/channel/add`` request body (without the key)."""
        return {
            "BaseCallsign": self.base_callsign,
            "Callsign": self.callsign,
            "GridSquare": self.grid,
            "Frequency": self.frequency,
            "Mode": self.mode,
            "Baud": self.baud,
            "Power": self.power,
            "Height": self.height,
            "Gain": self.gain,
            "Direction": self.direction,
            "Hours": self.hours,
            "ServiceCode": self.service_code,
        }


class WinlinkApi:
    """The parts of api.winlink.org a gateway uses."""

    def __init__(
        self,
        key: str,
        *,
        root: str = API_ROOT,
        timeout: float = 30.0,
        user_agent: str | None = None,
    ) -> None:
        if not key:
            raise ValueError("the Winlink API needs a web service access key")
        self.key = key
        self.root = root.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent or f"rms3/{program_version()}"

    async def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST ``body`` as JSON; returns the response, raising ``ApiError``."""
        return await asyncio.to_thread(self._post, path, body)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.root}{path}?{urlencode({'key': self.key, 'format': 'json'})}"
        request = urllib.request.Request(
            url,
            data=json.dumps({**body, "Key": self.key}).encode(),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                text = response.read()
        except urllib.error.HTTPError as e:
            raise ApiError(
                f"{path}: HTTP {e.code}: {_message(e.read()) or e.reason}"
            ) from e
        answer = json.loads(text or b"{}")
        if status := answer.get("ResponseStatus"):
            if status.get("ErrorCode") or status.get("Message"):
                raise ApiError(
                    f"{path}: {status.get('ErrorCode')}: {status.get('Message')}"
                )
        return answer

    async def add_channel(self, channel: Channel) -> None:
        """List (or update) ``channel`` in the gateway directory."""
        await self.post("/channel/add", channel.record())

    async def add_version(
        self,
        callsign: str,
        program: str = "rms3",
        version: str | None = None,
        comments: str = "",
    ) -> None:
        """Tell the directory which program ``callsign`` runs."""
        body = {
            "Callsign": callsign.upper(),
            "Program": program,
            "Version": version or program_version(),
        }
        if comments:
            body["Comments"] = comments
        await self.post("/version/add", body)


def _message(text: bytes) -> str:
    try:
        status = json.loads(text).get("ResponseStatus") or {}
    except (ValueError, AttributeError):
        return ""
    return str(status.get("Message") or "")


async def keep_registered(
    api: WinlinkApi,
    channel: Channel,
    *,
    ready: Callable[[], bool] = lambda: True,
    channel_interval: float = CHANNEL_INTERVAL,
    version_interval: float = VERSION_INTERVAL,
    retry: float = 300.0,
    poll: float = 5.0,
) -> None:
    """Keep ``channel`` listed, forever.

    Posts the channel every ``channel_interval`` and the version every
    ``version_interval``, but only while ``ready()`` is true (the gateway's
    radio interface is up), so a gateway that's off the air drops out of the
    directory. While it's down, ``ready()`` is checked every ``poll``
    seconds. A failed post is tried again after ``retry`` seconds.
    """
    loop = asyncio.get_running_loop()
    next_channel = next_version = loop.time()
    while True:
        now = loop.time()
        wait = min(next_channel, next_version) - now
        if wait > 0:
            await asyncio.sleep(wait)
            continue
        if not ready():
            log.debug("directory: interface down, not posting")
            await asyncio.sleep(poll)
            continue
        try:
            if now >= next_version:
                await api.add_version(channel.callsign)
                log.info("directory: posted version for %s", channel.callsign)
                next_version = now + version_interval
            if now >= next_channel:
                await api.add_channel(channel)
                log.info("directory: posted channel %s", channel.callsign)
                next_channel = now + channel_interval
        except (ApiError, OSError, ValueError) as e:
            log.warning("directory: %s", e)
        # A post that failed is tried again after `retry`.
        if next_version <= now:
            next_version = now + retry
        if next_channel <= now:
            next_channel = now + retry

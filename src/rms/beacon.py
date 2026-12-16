"""
Beacons: UI frames that tell stations listening on the channel the gateway
is there.

A beacon is an AX.25 UI frame from the gateway's callsign, by default to
``ID`` with text like ``N0CALL-10 Winlink RMS gateway (CN87)``, sent every
``interval`` seconds. ``RmsGateway(beacon=Beacon(...))`` sends it on its
KISS interface; ``send_beacons`` sends it anywhere frames can be written.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ax253 import Frame

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class Beacon:
    """What to send and how often."""

    text: str = ""
    """The frame's text; empty means the gateway's greeting line."""
    destination: str = "ID"
    path: Sequence[str] = ()
    """Digipeaters, e.g. ``("WIDE1-1",)``."""
    interval: float = 600.0
    """Seconds between beacons."""
    initial_delay: float = 5.0
    """Seconds before the first one, so a TNC that just connected is ready."""

    def __post_init__(self) -> None:
        if self.interval <= 0:
            raise ValueError("a beacon interval must be positive")

    def frame(self, source: str, default_text: str = "") -> Frame:
        """The UI frame from ``source``."""
        text = self.text or default_text
        return Frame.ui(
            destination=self.destination,
            source=source,
            path=list(self.path),
            info=text.encode("latin1", "replace"),
        )


async def send_beacons(
    write: Callable[[Frame], object],
    source: str,
    beacon: Beacon,
    default_text: str = "",
) -> None:
    """Write ``beacon`` from ``source`` every ``beacon.interval``, forever."""
    frame = beacon.frame(source, default_text)
    await asyncio.sleep(beacon.initial_delay)
    while True:
        log.debug("beacon: %s", frame)
        try:
            write(frame)
        except (OSError, RuntimeError) as e:  # the interface just went away
            log.warning("beacon not sent: %r", e)
        await asyncio.sleep(beacon.interval)

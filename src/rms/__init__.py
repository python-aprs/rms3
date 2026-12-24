"""
Winlink over AX.25: an RMS gateway, CMS login, and a B2F post office.

``RmsGateway`` answers AX.25 connected-mode calls (``ax253.link``, usually
over Dire Wolf's KISS port) or calls to a VARA modem (``vara``), and relays each station to a Winlink CMS with
Secure Gateway Login, like the Linux RMS Gateway. When no CMS can be
reached it can act as a post office instead, answering B2F itself and
holding mail for stations that connect later::

    from rms import RmsGateway, Store

    gw = RmsGateway("N0CALL-10", password, store=Store("postoffice.sqlite"))
    await gw.run_kiss("localhost", 8001)

The parts work on their own too: ``cms.login`` gives a logged-in CMS
connection, ``postoffice.serve`` runs a B2F session over any asyncio
streams, and ``lzhuf`` is the B2 compression Winlink uses. ``Beacon`` sends
ID beacons on the gateway's interface, and ``directory`` lists the gateway
in the Winlink gateway directory. ``rms-gateway``
(or ``python -m rms``) is a command-line gateway.
"""

from . import beacon, cms, directory, lzhuf, postoffice, vara
from .beacon import Beacon
from .cms import CmsServer, CmsSession, LoginError, Unreachable
from .directory import Channel, WinlinkApi, keep_registered
from .gateway import PostOfficeMode, RmsGateway
from .postoffice import Store

__all__ = [
    "Beacon",
    "Channel",
    "CmsServer",
    "CmsSession",
    "LoginError",
    "PostOfficeMode",
    "RmsGateway",
    "Store",
    "Unreachable",
    "WinlinkApi",
    "beacon",
    "cms",
    "directory",
    "keep_registered",
    "lzhuf",
    "postoffice",
    "vara",
]

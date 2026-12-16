"""The rms-gateway command."""

import subprocess
import sys

import pytest

from rms import Store, cli


def test_lists_mail(tmp_path, capsys):
    path = str(tmp_path / "po.sqlite")
    with Store(path) as store:
        raw = b"Mid: M1\r\nFrom: W7DG\r\nTo: N7DEM\r\nTo: a@example.com\r\nSubject: Hi\r\n\r\nx"
        store.add(raw, via="W7DG", now=0)
        store.delivered("M1", ["N7DEM"], now=60)
    assert cli.main(["--list", "--store", path]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "M1            1970-01-01 00:00Z  via W7DG       W7DG -> N7DEM  [1970-01-01 00:01Z]  Hi",
        "M1            1970-01-01 00:00Z  via W7DG       W7DG -> a@example.com  [waiting]  Hi",
    ]
    assert cli.main(["--list", "--waiting", "--store", path]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_args(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        cli.parse_args([])  # --call is required
    with pytest.raises(SystemExit):
        cli.parse_args(["--call", "N0CALL-10", "--window", "9"])
    monkeypatch.delenv("WINLINK_GW_PASSWORD", raising=False)
    assert cli.main(["--call", "N0CALL-10"]) == 2
    assert "WINLINK_GW_PASSWORD" in capsys.readouterr().err
    banner = tmp_path / "banner.txt"
    banner.write_text("Welcome\nto the gateway\n")
    args = cli.parse_args(
        ["--call", "n0call-10", "--banner", str(banner), "--store", str(tmp_path / "po")]
    )
    gw = cli.make_gateway(args, "secret")
    assert gw.call == "N0CALL-10" and gw.post_office == "fallback"
    assert (
        gw.greeting() == b"N0CALL-10 - Winlink RMS gateway\rWelcome\rto the gateway\r\r"
    )
    assert str(gw.servers[0]) == "cms.winlink.org:8772"
    assert gw.store is not None
    gw.store.close()


def test_idle_exit(tmp_path):
    """With nothing to connect to, --idle-exit ends the gateway."""
    argv = ["--call", "N0CALL-10", "--post-office", "always", "--kiss", "127.0.0.1:1"]
    argv += ["--store", str(tmp_path / "po.sqlite"), "--idle-exit", "0.002"]
    assert cli.main(argv) == 0


def test_python_dash_m(tmp_path):
    out = subprocess.run(
        [sys.executable, "-m", "rms", "--list", "--store", str(tmp_path / "po.sqlite")],
        capture_output=True,
        check=True,
    )
    assert out.stdout == b""

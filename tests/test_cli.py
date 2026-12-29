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


def test_modem_ports(capsys):
    base = ["--call", "N0CALL-10", "--paclen", "200"]
    args = cli.parse_args(base)
    assert args.kiss == [cli.Port("localhost", 8001)] and args.vara == []
    args = cli.parse_args([*base, "--vara", ":8300"])
    assert args.kiss == [] and args.vara == [cli.Port("localhost", 8300)]
    kiss = ["--kiss", "tnc:8001", "--kiss", "8002,paclen=238, t1=25,window=2,retries=9"]
    args = cli.parse_args([*base, *kiss, "--vara", "pc:8300", "--beacon-every", "10"])
    assert [(x.host, x.port) for x in args.kiss] == [("tnc", 8001), ("localhost", 8002)]
    one, two = (x.link_config(args) for x in args.kiss)
    assert (one.n1, one.k, one.t1, one.n2) == (200, 4, 6.0, 10)
    assert (two.n1, two.k, two.t1, two.n2) == (238, 2, 25.0, 9)
    for bad, why in [
        (["--kiss", "tnc"], "isn't HOST:PORT"),
        (["--vara", "pc:99999"], "isn't HOST:PORT"),
        (["--kiss", "8001,frack=3"], "isn't one of paclen"),
        (["--kiss", "8001,t1=soon"], "isn't one of paclen"),
        (["--kiss", "8001,window=9"], "--window must be 1-7"),
        (["--kiss", "8001", "--vara", "localhost:8001"], "twice"),
    ]:
        with pytest.raises(SystemExit):
            cli.parse_args([*base, *bad])
        assert why in capsys.readouterr().err

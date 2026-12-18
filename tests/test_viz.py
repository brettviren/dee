import shutil

import pytest
from click.testing import CliRunner

from dee import config
from dee.cli import cli
from dee.tun.viz import split_forward, to_dot


def test_split_forward():
    assert split_forward("local", "22001:localhost:22000") == ("22001", ("localhost", "22000"))
    assert split_forward("local", "127.0.0.1:22001:intranet:80") == ("22001", ("intranet", "80"))
    assert split_forward("local", "[::1]:8080:[::1]:80") == ("8080", ("::1", "80"))
    assert split_forward("local", "8080:/run/app.sock") == ("8080", ("localhost", "/run/app.sock"))
    assert split_forward("local", "/tmp/a.sock:/run/b.sock") == ("/tmp/a.sock", ("localhost", "/run/b.sock"))
    assert split_forward("remote", "1080") == ("1080", None)
    assert split_forward("dynamic", "127.0.0.1:1080") == ("1080", None)


def test_dot_of_example(example):
    tun = config.load().tun
    dot = to_dot(tun, groups=["home", "work"])
    # -L: entrance -> service; -R: declared client -> server, drawn reversed
    assert '"haiku":p22011 -> "wcgpu0":p22000' in dot and "dir=forward" in dot
    assert '"haiku":p22 -> "wcgpu0":p2222' in dot and "dir=back" in dot
    assert 'subgraph "cluster_home"' in dot and "CLASH" not in dot
    only = to_dot(tun, ["bnl"])
    assert "p22000" not in only and "wcgpu0" not in only


def test_clash_and_external_target(tmp_path):
    cfg = config.parse('[hosts.a]\n[hosts.b]\n[hosts.c]\n[tunnels.x]\nfrom = "a"\nto = "b, c"\n'
                       'local = ["8080:intranet:80"]\n', tmp_path / "c.toml")  # fmt: skip
    dot = to_dot(cfg.tun)
    assert dot.count("CLASH") == 1
    assert '"intranet (via b)"' in dot and '"intranet (via c)"' in dot


@pytest.mark.skipif(not shutil.which("dot"), reason="needs GraphViz")
def test_draw_command(example, tmp_path):
    for name in ("t.png", "t.pdf", "t.svg", "t.dot"):
        r = CliRunner().invoke(cli, ["draw", "-o", str(tmp_path / name), "-g", "home,work"])
        assert r.exit_code == 0, r.output
    assert (tmp_path / "t.png").read_bytes().startswith(b"\x89PNG")
    r = CliRunner().invoke(cli, ["draw"])
    assert r.output.startswith("digraph dee_tun {")

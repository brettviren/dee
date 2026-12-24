"""The daemon, run in a thread and driven through its control socket, with a fake ssh."""

import asyncio
import socket
import sys
import threading
import time

import pytest
from click.testing import CliRunner
from test_supervise import fake  # noqa: F401 - a fixture

from dee import config, paths
from dee.cli import cli
from dee.daemon import client
from dee.daemon.server import Daemon
from dee.web import peers


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def daemon(fake):  # noqa: F811
    p = config.config_path()
    p.write_text(p.read_text() + f'\n[hosts.there]\n[web]\non = "haiku"\npeers = "there"\nport = {free_port()}\n'
                 'autotunnel = false\n')  # fmt: skip
    d = Daemon(p, "haiku", time_scale=0.01, watch_session=False)
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_until_complete, args=(d.run(),), daemon=True)
    t.start()
    assert wait_for(client.running)
    yield d
    loop.call_soon_threadsafe(d.stopping.set)
    t.join(15)
    assert not t.is_alive()


def call(op, **args):
    return client.call(op, autostart=False, **args)


def test_ping_and_status(daemon):
    st = call("status")
    assert st["host"] == "haiku" and st["pid"] and st["web"]["listening"]
    assert [t["link"] for t in st["tunnels"]] == ["st.w"]
    assert paths.control_socket().is_socket()


def test_always_link_runs_and_can_be_held(daemon, fake):  # noqa: F811
    (fake / "mode").write_text("up")
    assert wait_for(lambda: call("status")["tunnels"][0]["state"].startswith(("up", "retry", "connecting")))
    assert call("tun.stop", names=["st"]) == ["st.w: stopped"]
    assert wait_for(lambda: call("status")["tunnels"][0]["state"] == "held")
    daemon.tunnels.reconcile()  # a held link isn't restarted
    assert call("status")["tunnels"][0]["state"] == "held"
    assert call("tun.start", names=["st.w"]) == ["st.w: started"]
    assert wait_for(lambda: call("status")["tunnels"][0]["state"].startswith("up"))
    assert "asked it to retry now" in call("tun.start", names=["st"])[0]


def test_manifest_change_stops_removed_link(daemon, fake):  # noqa: F811
    assert wait_for(lambda: "st.w" in daemon.tunnels.sups)
    p = config.config_path()
    p.write_text(p.read_text().replace("[tunnels.st]", "[tunnels.other]"))
    assert call("reload") is True
    assert wait_for(lambda: "st.w" not in daemon.tunnels.sups)
    assert "other.w" in daemon.tunnels.sups


def test_hosts_file_change_is_noticed(daemon, tmp_path):
    (tmp_path / "hosts.toml").write_text('[hosts.third]\n')
    assert call("reload") is True and "third" in daemon.manifest.hosts
    (tmp_path / "hosts.toml").write_text("[hosts")  # broken: the good one stays in use
    call("reload")
    assert "third" in daemon.manifest.hosts


def test_unknown_and_bad_requests(daemon):
    with pytest.raises(client.DaemonError, match="unknown request"):
        call("nope")
    with pytest.raises(client.DaemonError, match="no tunnel 'zzz'"):
        call("tun.start", names=["zzz"])


def test_web_instance_start_and_stop(daemon, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("hi\n")
    r = call("web.start", service="files", name="site", dir=str(site))
    assert r["up"] and r["url"].startswith("http://site.files.haiku.localhost:")
    assert call("status")["jobs"]["web/files/site"]["running"]
    assert call("web.ensure")["front"].endswith("/dee/web/front.sock")
    r = call("web.stop", service="files", name="site", forget=True)
    assert r == {"stopped": True, "forgot": True, "declared": False}
    with pytest.raises(client.DaemonError, match="no instance"):
        call("web.stop", service="files", name="site")


def test_peer_link_asks_the_far_side(daemon, fake):  # noqa: F811
    (fake / "mode").write_text("up")
    peer = daemon.web().hosts["there"]
    daemon.tunnels._spawn_peer(peer)

    def peer_attempt():
        return [ln for ln in (fake / "attempts").read_text().splitlines() if ln.endswith(" there")] \
            if (fake / "attempts").exists() else []  # fmt: skip

    assert wait_for(peer_attempt)
    assert "there ~/.local/bin/dee start web --print-socket" in (fake / "ensures").read_text()
    line = peer_attempt()[0]
    assert f"-L {daemon.web().host_socket('there')}:/run/user/4242/dee/web/front.sock there" in line
    assert "StreamLocalBindMask=0177" in line
    assert peers.link_name("there") in {t["link"] for t in call("status")["tunnels"]}
    assert call("tun.stop", names=["web.there"]) == ["web.there: stopped"]


def test_cli_against_daemon(daemon):
    r = CliRunner().invoke(cli, ["--host", "haiku", "status", "tun"])
    assert r.exit_code == 0 and "st.w" in r.output, r.output
    r = CliRunner().invoke(cli, ["--host", "haiku", "start", "web", "--print-socket"])
    assert r.exit_code == 0 and r.output.strip().endswith("/dee/web/front.sock"), r.output
    r = CliRunner().invoke(cli, ["--host", "haiku", "status", "daemon"])
    assert r.exit_code == 0 and "daemon: pid" in r.output


def test_cli_without_daemon():
    r = CliRunner().invoke(cli, ["status", "tun"])
    assert r.exit_code == 1 and "not running" in r.output
    r = CliRunner().invoke(cli, ["stop", "tun", "--all"])
    assert r.exit_code == 0 and "not running" in r.output


def test_autostart_as_a_process(fake, monkeypatch):  # noqa: F811
    """With no systemd units here, `dee` starts `dee run daemon` in the background."""
    monkeypatch.setattr(client, "dee_argv", lambda: [sys.executable, "-m", "dee"])
    assert not client.running()
    st = client.call("status", config=config.config_path(), host="haiku")
    assert st["host"] == "haiku" and st["pid"] != __import__("os").getpid()
    assert client.stop_daemon() and not client.running()
    assert "dee" in (paths.log_dir() / "daemon.log").read_text()

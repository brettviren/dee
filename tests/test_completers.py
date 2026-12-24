import json
import logging
import subprocess

import pytest
from click.shell_completion import ShellComplete

from dee.cli import cli
from dee.daemon import client


@pytest.fixture(autouse=True)
def quiet(monkeypatch, capfd):
    """Completing runs nothing, does not talk to the daemon and prints nothing."""

    def never(*args, **kwargs):
        raise AssertionError("not while completing")

    monkeypatch.setattr(subprocess, "Popen", never)
    monkeypatch.setattr(client, "_request", never)
    yield
    assert capfd.readouterr() == ("", "")


def items(line, incomplete=""):
    return ShellComplete(cli, {}, "dee", "").get_completions(line.split(), incomplete)


def complete(line, incomplete=""):
    return [i.value for i in items(line, incomplete)]


MANIFEST = """
[units.sync]
unit = "syncthing.service"
on = "*"
[units.lamp]
on = "seat"
keep = "session"
[units.far]
on = "farbox"
unit = "far.timer"
[tools.myweb]
on = "nearbox"
active = ["myweb-sync.timer"]
start = "true"

[tunnels.mail]
from = "seat"
to = "work"
description = "Mail,\\nboth ways"
local = ["1143:localhost:143"]
[tunnels.back]
from = "work"
to = "seat"
remote = ["2222:localhost:22"]

[web]
on = "*"
[services.maggie]
command = ["maggie", "--token", "hush"]
marker = ".beads"
[services.gui]
connect = "127.0.0.1:8384"
[instances.xero]
on = "nearbox"
service = "maggie"
dir = "/x/xero"
"""
HOSTS = """
[tags]
home.tags = ["all"]
[hosts.nearbox]
tags = ["home", "seat"]
aliases = ["nb"]
[hosts.farbox]
tags = ["work"]
account = "me"
[hosts.farther]
tags = ["work"]
"""


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text(MANIFEST)
    (tmp_path / "hosts.toml").write_text(HOSTS)
    monkeypatch.setenv("DEE_HOST", "nearbox")
    return p


HOST_NAMES = ["farbox", "farther", "nearbox"]


def test_hosts(manifest):
    for line in ("list unit", "list units", "show host", "status unit", "survey", "add host", "remove host",
                 "logs --on"):  # fmt: skip
        assert complete(line) == HOST_NAMES, line
    assert complete("status unit farbox", "f") == ["farther"]
    assert complete("--host", "n") == ["nb", "nearbox"]
    assert complete("show web maggie --host") == HOST_NAMES
    assert [i.help for i in items("show host", "farb")] == ["me@farbox"]


def test_tags(manifest):
    assert complete("add tun x -f", "home+!s") == ["home+!seat"]
    terms = ("all", "farbox", "farther", "home", "nearbox", "seat", "work")
    assert complete("add tun x --to", "seat,") == [f"seat,{t}" for t in terms]
    assert [i.help for i in items("add tun x -t", "wo")] == ["tag of farbox farther"]
    assert complete("add host nearbox -t") == ["all", "work"]
    assert complete("add host nearbox -t all -t") == ["work"]
    assert complete("add host nearbox --untag") == ["home", "seat"]
    assert complete("add host new --untag") == []
    assert complete("draw -g", "home,") == ["home,all", "home,seat", "home,work"]
    assert complete("add host new --tags", "home,s") == ["home,seat"]


def test_units(manifest, tmp_path):
    for line in ("start unit", "stop unit", "restart unit", "logs unit"):
        assert complete(line) == ["lamp", "myweb-sync.timer", "sync"], line
        assert complete(f"{line} sync") == ["lamp", "myweb-sync.timer"], line
    assert complete("--host farbox start unit") == ["far", "sync"]
    assert complete("show unit") == ["far", "lamp", "sync"]
    assert complete("show unit", "syncth") == ["syncthing.service"]
    units = tmp_path / "units"
    units.mkdir()
    for name in ("other.service", "other@.service", "other.txt"):
        (units / name).touch()
    (units / "other.service.d").mkdir()
    assert complete("start unit", "syncth") == ["syncthing.service"]
    assert complete("start unit", "oth") == ["other.service"]
    assert complete("logs --on farbox unit", "oth") == []


def test_pending_units(manifest, tmp_path):
    assert complete("restart unit --pending") == []
    assert not (tmp_path / "state").exists()
    from dee.sync import state_path

    units = {"syncthing.service": {"name": "sync", "keep": "always", "pending": True},
             "lamp.service": {"name": "lamp", "keep": "session"}}  # fmt: skip
    state_path().parent.mkdir()
    state_path().write_text(json.dumps({"units": units}))
    assert complete("restart unit --pending") == ["sync"]


def test_tunnels(manifest):
    mine = ["mail", "mail.farbox", "mail.farther"]
    assert complete("show tun") == mine
    assert complete("run tun") == mine[1:]
    for line in ("start tun", "stop tunnels", "restart tun", "logs tun"):
        assert complete(line) == [*mine, "web.farbox", "web.farther"], line
    assert complete("stop tun mail.farbox", "mail.") == ["mail.farther"]
    for line in ("remove tun", "draw", "add tun --replace"):
        assert complete(line) == ["back", "mail"], line
    assert complete("add tun") == []
    assert [i.help for i in items("draw")] == ["work -> seat", "Mail, both ways"]


def test_web(manifest, tmp_path):
    for verb in ("start", "stop", "restart", "show"):
        assert complete(f"{verb} web") == ["files", "gui", "maggie"]
        assert [(i.type, i.value) for i in items(f"{verb} web maggie", "s")] == [("dir", "s")]
    assert "hush" not in str([i.help for i in items("start web")])
    assert complete("run web") == complete("logs web") == ["files", "maggie"]
    rec = tmp_path / "state" / "web" / "instances" / "maggie" / "maggie.json"
    rec.parent.mkdir(parents=True)
    rec.write_text('{"service": "maggie", "name": "maggie", "dir": "/x/maggie"}')
    assert complete("stop web maggie -n") == ["maggie", "xero"]
    assert complete("stop web files -n") == []
    assert complete("stop web -n") == ["maggie", "xero"]
    assert complete("logs web maggie") == ["maggie", "xero"]
    assert complete("logs web maggie xero") == []
    rec.write_text("{")
    assert complete("stop web maggie -n") == ["xero"]


def test_logs(manifest):
    assert complete("logs") == ["daemon", "lamp", "myweb-sync.timer", "sync", "tun", "unit", "web"]
    assert complete("logs daemon") == []
    assert complete("logs --on farbox unit") == ["far", "sync"]


def test_config_option(manifest, tmp_path, monkeypatch):
    alt = tmp_path / "alt.toml"
    alt.write_text(MANIFEST.replace("lamp", "candle"))
    assert complete(f"--config {alt} start unit", "c") == ["candle"]
    monkeypatch.setenv("DEE_CONFIG", str(alt))
    assert complete("start unit", "c") == ["candle"]


LINES = ("--host", "list unit", "add tun x -f", "add host x -u", "draw -g", "show unit", "start unit", "show tun",
         "stop tun", "remove tun", "start web", "stop web maggie -n", "logs", "logs web")  # fmt: skip


@pytest.mark.parametrize("text", [None, "not [valid toml", '[units.x]\non = "nosuch"\n'])
def test_no_manifest(tmp_path, text):
    if text is not None:
        (tmp_path / "config.toml").write_text(text)
    before = sorted(tmp_path.rglob("*"))
    for line in LINES:
        assert complete(line) == [], line
    assert sorted(tmp_path.rglob("*")) == before


def test_warnings_are_not_shown(manifest, tmp_path):
    hosts = tmp_path / "hosts.toml"
    hosts.write_text(hosts.read_text() + '[hosts.odd]\ncolour = "red"\n')
    assert "odd" in complete("show host")
    assert logging.root.manager.disable == logging.NOTSET

import os
import pwd
import socket
from pathlib import Path

import pytest

from dee import fleet
from dee.config import ConfigError, Host, config_path, load, parse

P = Path("m.toml")
HOSTS = '[hosts.a]\ntags = ["home", "seat"]\n[hosts.b]\ntags = ["work"]\naccount = "bv2"\n'


def test_defaults(monkeypatch, tmp_path):
    monkeypatch.delenv("DEE_CONFIG")
    monkeypatch.delenv("DEE_HOST")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_path() == tmp_path / ".config" / "dee" / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    assert config_path() == tmp_path / "x" / "dee" / "config.toml"


def test_this_host(monkeypatch, tmp_path):
    login = pwd.getpwuid(os.getuid()).pw_name
    text = f'[hosts.box]\naccount = "{login}"\naliases = ["b2"]\n[hosts.box-too]\nhostname = "box"\naccount = "x"\n'
    monkeypatch.delenv("DEE_HOST")
    monkeypatch.setattr(socket, "gethostname", lambda: "box.example.org")
    cfg = parse("", tmp_path / "m.toml", text)
    assert cfg.host().name == "box" and cfg.host("b2").name == "box"
    assert cfg.host("box-too").destination == "x@box"
    monkeypatch.setenv("TELI_HOST", "box-too")
    assert cfg.host().name == "box-too"
    monkeypatch.setenv("DEE_HOST", "box")
    assert cfg.host().name == "box"
    monkeypatch.delenv("TELI_HOST")
    monkeypatch.delenv("DEE_HOST")
    monkeypatch.setattr(socket, "gethostname", lambda: "other.example.org")
    assert cfg.host() == Host("other", declared=False)


def test_example(example):
    cfg = load()
    assert cfg.path == example
    assert set(cfg.hosts) == {"hokum", "haiku", "heather", "yobox", "yozen", "wcgpu0", "hierocles"}
    assert cfg.host().name == "haiku" and cfg.host("hierocles").destination == "bviren@hierocles"
    spec = cfg.units

    def where(name):
        return {h.name for h in cfg.hosts.values() if name in {u.name for u in spec.for_host(h)}}

    assert where("arbtt") == {"haiku", "heather", "hierocles"}
    assert where("grasp-server") == {"hokum", "haiku", "heather", "hierocles"}
    assert where("syncthing") == set(cfg.hosts) == where("vcsh-fetch")
    assert where("buku-grasp-sync") == {"hokum"} and where("update-doxy") == {"hierocles"}
    assert spec.units["arbtt"].keep == "session" and spec.units["syncthing"].keep == "always"
    assert spec.units["emacs-sticky"].on_change == "defer"  # by its tag
    assert spec.units["backup"].unit == "backup.timer" and spec.units["promnesia"].unit == "promnesia.service"
    assert "ExecStart=" in spec.units["syncthing"].dropin
    assert spec.is_foreign("messnet.service") and not spec.is_foreign("dee.service")
    assert spec.is_foreign("myweb-sync.timer") and not spec.is_foreign("syncthing.service")
    names = [u.name for u in spec.for_host(cfg.host("yozen")) if u.keep != "masked"]
    assert names == ["syncthing", "emacs-org-mcp", "recoll-index", "backup", "vcsh-fetch"]
    masked = {u.unit for u in spec.for_host(cfg.host("yozen")) if u.keep == "masked"}
    assert masked == {"ssh-agent.socket", "gcr-ssh-agent.socket", "gcr-ssh-agent.service", "gpg-agent-ssh.socket"}


def test_undeclared_host():
    cfg = parse(HOSTS, P)
    h = cfg.host("zz")
    assert not h.declared and h.tags == [] and cfg.units.for_host(h) == []


def test_overrides():
    cfg = parse(HOSTS + '[units.x]\non = "*"\n[[override]]\non = "home"\nunits = ["x"]\nhost_dropin = "[Service]\\n"\n'
                '[[exclude]]\non = "b"\nunits = ["x"]\n', P)  # fmt: skip
    [x] = cfg.units.for_host(cfg.host("a"))
    assert x.host_dropin == "[Service]\n" and cfg.units.find("x", cfg.host("a")) is x
    assert cfg.units.for_host(cfg.host("b")) == [] and cfg.units.find("x", cfg.host("b")).host_dropin is None


@pytest.mark.parametrize(
    "text, msg",
    [
        ("[hosts", "m.toml"),
        ("[bogus]\n", "bogus"),
        ('[overrides.a.x]\ndropin = ""\n', "overrides"),
        ('[hosts."a.b"]\n', "a.b"),
        ('[hosts.a]\ncolor = "red"\n', "color"),
        ('[hosts.a]\ntags = "home"\n', "tags"),
        ("[hosts.a]\naccount = 3\n", "account"),
        ("[units.x]\n", "on"),
        ('[units.x]\non = "a+"\n', "a+"),
        ('[units.x]\non = "nowhere"\n', "nowhere"),
        ('[units.x]\non = "*"\nkeep = "sometimes"\n', "keep must be one of always, session, manual"),
        ('[units.x]\non = "*"\non_change = "explode"\n', "on_change must be one of"),
        ('[units.x]\non = "*"\nunit = "x.conf"\n', "is not a unit name"),
        ('[units.x]\non = "*"\nwatch = [1]\n', "watch"),
        ('[units.x]\non = "*"\nwhen = 1\n', "when"),
        ('[units.x]\non = "*"\n[[override]]\non = "zz"\nunits = ["x"]\nkeep = "manual"\n', "zz"),
        ('[[override]]\non = "a"\nunits = ["y"]\nhost_dropin = ""\n', "y"),
        ("[foreign]\nunit = []\n", "the only key is units"),
        ('[foreign.t]\non = "*"\nunits = ["t.timer"]\nstart = "t"\n', "a tool with commands is a [tools.NAME]"),
        ('[tools.t]\nactive = ["t.timer"]\nstart = "t"\n', "on"),
        ('[tools.t]\non = "*"\nstart = "t"\n', "needs `active`"),
        ('[tools.t]\non = "*"\nactive = ["t.timer"]\n', "needs `start`"),
        (
            '[units.t]\nunit = "t.timer"\non = "*"\n[tools.t]\non = "*"\nactive = ["t.timer"]\nstart = "t"\n',
            "is a [foreign] unit or a tool's",
        ),
        ('[units.ssh-tun-x]\non = "*"\n[foreign]\nunits = ["ssh-tun-*"]\n', "is a [foreign] unit"),
    ],
)
def test_errors(text, msg):
    with pytest.raises(ConfigError) as e:
        parse(HOSTS + text if not text.startswith("[hosts") else text, P)
    print(e.value)
    assert msg in str(e.value) and "m.toml" in str(e.value)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="no such file"):
        load(tmp_path / "nope.toml")


def test_fleet_argv():
    a, b = Host("a"), Host("b", account="bv2")
    assert fleet.argv(a, ["dee", "status"], local="a") == ["dee", "status"]
    got = fleet.argv(b, ["dee", "show", "it's"], local="a")
    assert got[0] == "ssh" and got[-3:] == ["bv2@b", "--", "dee show 'it'\"'\"'s'"]
    assert Host("c", account="x", ssh="c.example.org").destination == "c.example.org"


def test_fleet_run_local():
    [r] = fleet.run([Host("a")], ["echo", "hi"], local="a")
    assert r.ok and r.stdout == "hi\n"


def test_load_makes_path_absolute(example, monkeypatch):
    monkeypatch.chdir(example.parent)
    from dee import config

    assert config.load(type(example)("config.toml")).path == example

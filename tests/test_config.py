from pathlib import Path

import pytest

from dee import fleet
from dee.config import ConfigError, Host, config_path, load, local_hostname, parse

P = Path("m.toml")
HOSTS = '[hosts.a]\ntags = ["home", "seat"]\n[hosts.b]\ntags = ["work"]\naccount = "bv2"\n'


def test_defaults(monkeypatch, tmp_path):
    monkeypatch.delenv("DEE_CONFIG")
    monkeypatch.delenv("DEE_HOST")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_path() == tmp_path / ".config" / "dee" / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    assert config_path() == tmp_path / "x" / "dee" / "config.toml"
    assert local_hostname() and "." not in local_hostname()


def test_example(example):
    cfg = load()
    assert cfg.path == example
    assert set(cfg.hosts) == {"hokum", "haiku", "hal", "heather", "yobox", "yozen", "wcgpu0", "hierocles"}
    assert cfg.host().name == "haiku" and cfg.host("hierocles").destination == "bviren@hierocles"
    spec = cfg.units

    def where(name):
        return {h.name for h in cfg.hosts.values() if h.matches(spec.units[name].on)}

    assert where("arbtt") == {"haiku", "heather", "hierocles"}
    assert where("grasp-server") == {"hokum", "haiku", "heather", "hierocles"}
    assert where("syncthing") == set(cfg.hosts) == where("vcsh-fetch")
    assert where("buku-grasp-sync") == {"hokum"} and where("update-doxy") == {"hierocles"}
    assert "llama-cpp-embedding" not in spec.units
    assert spec.units["arbtt"].keep == "session" and spec.units["syncthing"].keep == "always"
    assert spec.units["backup"].unit == "backup.timer" and spec.units["promnesia"].unit == "promnesia.service"
    assert "ExecStart=" in spec.units["syncthing"].dropin
    assert spec.is_foreign("ssh-tun-pg.haiku.service") and spec.is_foreign("messnet.service")
    assert not spec.is_foreign("syncthing.service")
    names = [u.name for u in spec.for_host(cfg.host("hal")) if u.keep != "masked"]
    assert names == ["syncthing", "emacs-org-mcp", "recoll-index", "backup", "vcsh-fetch"]
    masked = {u.unit for u in spec.for_host(cfg.host("hal")) if u.keep == "masked"}
    assert masked == {"ssh-agent.socket", "gcr-ssh-agent.socket", "gcr-ssh-agent.service", "gpg-agent-ssh.socket"}


def test_undeclared_host():
    cfg = parse(HOSTS, P)
    h = cfg.host("zz")
    assert not h.declared and h.tags == [] and cfg.units.for_host(h) == []


def test_overrides():
    cfg = parse(HOSTS + '[units.x]\non = "home"\n[overrides.a.x]\ndropin = "[Service]\\n"\n', P)
    assert cfg.units.override("a", "x").dropin == "[Service]\n"
    assert cfg.units.override("b", "x") is None


@pytest.mark.parametrize(
    "text, msg",
    [
        ("[hosts", "m.toml"),
        ("[bogus]\n", "unknown top-level keys ['bogus']"),
        ('[hosts."a.b"]\n', "names may only use"),
        ('[hosts.a]\ncolor = "red"\n', "unknown keys ['color']"),
        ('[hosts.a]\ntags = "home"\n[hosts.b]\ntags = [1]\n', "tags must be a list of strings"),
        ('[hosts.a]\ntags = ["*"]\n', "bad tags"),
        ("[hosts.a]\naccount = 3\n", "account must be a non-empty string"),
        ("[units.x]\n", "needs `on`"),
        ('[units.x]\non = "a+"\n', "bad selector"),
        ('[units.x]\non = "nowhere"\n', "nowhere: not a declared host or tag"),
        ('[units.x]\non = "*"\nkeep = "sometimes"\n', "keep must be one of always, session, manual"),
        ('[units.x]\non = "*"\non_change = "explode"\n', "on_change must be one of"),
        ('[units.x]\non = "*"\nunit = "x.conf"\n', "is not a unit name"),
        ('[units.x]\non = "*"\nwatch = [1]\n', "watch must be a list of strings"),
        ('[units.x]\non = "*"\nwhen = 1\n', "unknown keys ['when']"),
        ('[overrides.zz.x]\ndropin = ""\n', "zz is not a declared host"),
        ('[overrides.a.y]\ndropin = ""\n', "y is not a [units.*] entry"),
        ('[units.x]\non = "*"\n[overrides.a.x]\nother = 1\n', "needs exactly one key, dropin"),
        ('[units.x]\non = "work"\n[overrides.a.x]\ndropin = ""\n', "x is not selected on a"),
        ("[foreign]\nunit = []\n", "the only plain key of [foreign] is units"),
        ('[foreign.t]\nunits = ["t.timer"]\nstart = "t"\n', "needs `on`"),
        ('[foreign.t]\non = "*"\nstart = "t"\n', "needs `units`"),
        ('[foreign.t]\non = "*"\nunits = ["t.timer"]\n', "needs `start`"),
        ('[foreign.t]\non = "*"\nunits = ["t.timer"]\nstart = "t"\nstopp = "x"\n', "unknown keys"),
        (
            '[units.t]\nunit = "t.timer"\non = "*"\n[foreign.t]\non = "*"\nunits = ["t.timer"]\nstart = "t"\n',
            "matches a [foreign] glob",
        ),
        ('[units.ssh-tun-x]\non = "*"\n[foreign]\nunits = ["ssh-tun-*"]\n', "matches a [foreign] glob"),
    ],
)
def test_errors(text, msg):
    with pytest.raises(ConfigError) as e:
        parse(HOSTS + text if not text.startswith("[hosts") else text, P)
    assert msg in str(e.value) and str(e.value).startswith("m.toml: ")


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

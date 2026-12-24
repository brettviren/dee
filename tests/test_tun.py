import pytest

from dee import config
from dee.config import ConfigError
from dee.tun.config import evaluate, expand, listener


def cfg_of(text, tmp_path):
    return config.parse(text, tmp_path / "c.toml")


def test_expressions():
    names = {"from_id": 3, "to_id": 1, "from": "hokum"}
    assert evaluate("22000 + 10*to_id + from_id", names, "t") == 22013
    assert expand("{22000 + from_id}:localhost:{22000}", names, "t") == "22003:localhost:22000"
    assert expand("{from}", names, "t") == "hokum"
    for bad in ["__import__('os')", "from_id ** 2", "a.b", "'x'", "1/2", "from + 1"]:
        with pytest.raises(ConfigError):
            evaluate(bad, names, "t")
    with pytest.raises(ConfigError, match="give the host an `id`"):
        evaluate("to_id", {"to_id": None}, "t")


def test_listeners():
    assert listener("local", "22001:localhost:22000", "t") == "tcp:22001"
    assert listener("local", "127.0.0.1:22001:localhost:22000", "t") == "tcp:22001"
    assert listener("local", "[::1]:22001:localhost:22000", "t") == "tcp:22001"
    assert listener("local", "/run/x.sock:/run/y.sock", "t") == "unix:/run/x.sock"
    assert listener("local", "8080:/run/y.sock", "t") == "tcp:8080"
    assert listener("remote", "1080", "t") == "tcp:1080"
    assert listener("dynamic", "127.0.0.1:1080", "t") == "tcp:1080"
    for kind, bad in [("local", "x:localhost:1"), ("local", "99999:h:1"), ("local", "1080"), ("local", "a:b:c:d:e")]:
        with pytest.raises(ConfigError):
            listener(kind, bad, "t")


def test_example(example):
    cfg = config.load()
    tun = cfg.tun
    ports = {(lk.src.name, lk.dst.name): lk.forwards[0][1].split(":")[0]
             for lk in tun.all_links() if lk.tunnel.name == "sshst"}  # fmt: skip
    # 22000 + 10*(to_id - 4) + from_id: haiku 1, heather 2 -> hierocles 4, wcgpu0 5
    assert ports == {("haiku", "hierocles"): "22001", ("haiku", "wcgpu0"): "22011",
                     ("heather", "hierocles"): "22002", ("heather", "wcgpu0"): "22012"}  # fmt: skip
    assert tun.collisions() == []
    assert [lk.name for lk in tun.links(cfg.host("hierocles"))] == []
    assert [lk.name for lk in tun.links(cfg.host("haiku"))] == [
        "gitea-home.wcgpu0", "gitea-home.hierocles", "bnl.hierocles", "sshst.wcgpu0", "sshst.hierocles",
        "bnl-brain.hierocles"]
    assert tun.links(cfg.host("unknown")) == []
    [block] = tun.aliases_on(cfg.host("wcgpu0"))
    assert "Host gitea-home\n    HostName localhost\n    Port 2222" in block
    assert tun.aliases_on(cfg.host("haiku")) == []
    assert [lk.name for lk in tun.select(["sshst"], cfg.host("haiku"))] == ["sshst.wcgpu0", "sshst.hierocles"]
    with pytest.raises(ConfigError, match="no tunnel"):
        tun.select(["nope"], cfg.host("haiku"))
    with pytest.raises(ConfigError, match="no link from"):
        tun.select(["bnl"], cfg.host("wcgpu0"))


def test_link_ssh_destination_uses_account(tmp_path):
    text = '[hosts.a]\n[hosts.w]\naccount = "bv"\n[tunnels.s]\nfrom = "a"\nto = "w"\nlocal = ["1:h:1"]\n'
    cfg = cfg_of(text, tmp_path)
    [lk] = cfg.tun.links(cfg.host("a"))
    from dee.tun import ssh

    assert ssh.tunnel_argv(lk, cfg.tun.settings)[-1] == "bv@w"


def test_collisions(tmp_path):
    cfg = cfg_of("""
[hosts.a]
tags = ["home"]
[hosts.b]
tags = ["home"]
[hosts.w]
[tunnels.git]
from = "home"
to = "w"
remote = ["2222:localhost:22"]
""", tmp_path)
    [msg] = cfg.tun.collisions()
    assert "w: tcp:2222" in msg and "git.w (from a)" in msg and "(from b)" in msg


def test_missing_id_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="to_id is not set"):
        cfg_of('[hosts.a]\nid = 1\n[hosts.w]\n[tunnels.s]\nfrom = "a"\nto = "w"\n'
               'local = ["{22000 + to_id}:localhost:22000"]\n', tmp_path)  # fmt: skip


@pytest.mark.parametrize("text,msg", [
    ("[tun]\nbackoff_min = 1", "at least 5"),
    ("[tun]\nattempt_gap = 0", "at least 5"),
    ("[tun]\nbogus = 1", "unknown key"),
    ("[hosts.a]\nid = 'x'", "id must be an integer"),
    ("[hosts.a]\n[hosts.b]\n[tunnels.t]\nfrom='a'\nto='b'", "at least one of"),
    ("[hosts.a]\n[hosts.b]\n[tunnels.t]\nfrom='a'\nto='b'\nlocal=['1:h:1']\nkeep='sometimes'", "keep must be"),
    ("[hosts.a]\n[hosts.b]\n[tunnels.'a.b']\nfrom='a'\nto='b'\nlocal=['1:h:1']", "not a good name"),
    ("[hosts.a]\n[hosts.b]\n[tunnels.t]\nfrom='a'\nto='b'\nlocal=['1:h:1']\nvars={p='open(1)'}", "only integers"),
    ("[hosts.a]\n[tunnels.t]\nfrom='a'\nto='nowhere'\nlocal=['1:h:1']", "nowhere: not a name or tag in hosts"),
])  # fmt: skip
def test_bad_configs(tmp_path, text, msg):
    with pytest.raises(ConfigError, match=msg):
        cfg_of(text, tmp_path)


def test_host_aliases(tmp_path):
    cfg = cfg_of('[hosts.a]\naliases = ["a2"]\n', tmp_path)
    assert cfg.host("a2").name == "a" and cfg.host("a2").declared


def test_low_local_ports(tmp_path, monkeypatch):
    from dee.tun import ssh

    monkeypatch.setattr(ssh, "unprivileged_port_start", lambda: 1024)
    cfg = cfg_of('[hosts.a]\n[hosts.w]\n[tunnels.b]\nfrom = "a"\nto = "w"\n'
                 'local = ["127.0.0.2:443:x:443", "8443:x:443"]\nremote = ["80:localhost:80"]\n', tmp_path)  # fmt: skip
    [link] = cfg.tun.links(cfg.host("a"))
    assert ssh.low_local_ports(link) == [443]


@pytest.mark.parametrize("raw,ok", [
    (bytes.fromhex("01000002" "00040000" "00000000" "00000000" "00000000"), True),  # cap_net_bind_service=ep
    (bytes.fromhex("00000002" "00040000" "00000000" "00000000" "00000000"), False),  # =p, not effective
    (bytes.fromhex("01000002" "00100000" "00000000" "00000000" "00000000"), False),  # cap_net_raw=ep
    (None, False),
])  # fmt: skip
def test_can_bind_low_reads_file_caps(monkeypatch, raw, ok):
    from dee.tun import ssh

    def getxattr(path, name):
        if raw is None:
            raise OSError(61, "No data available")
        return raw

    monkeypatch.setattr(ssh.os, "getxattr", getxattr)
    monkeypatch.setattr(ssh.os, "geteuid", lambda: 1000)
    assert ssh.can_bind_low("/usr/bin/ssh") == (ok, "/usr/bin/ssh")
    monkeypatch.setattr(ssh, "unprivileged_port_start", lambda: 1024)
    hint = ssh.low_port_hint([443], "/usr/bin/ssh")
    assert ("setcap cap_net_bind_service=+ep /usr/bin/ssh" in hint) is not ok


def test_values_of_one_link(tmp_path):
    cfg = cfg_of("""
[hosts.a]
[hosts.b]
[hosts.w]
[tun]
reclaim = false
[tunnels.t]
from = "a, b"
to = "w"
vars = { p = 8000 }
local = ["{p}:localhost:80"]
[[override]]
from = "b"
tunnels = ["t"]
keep = "always"
vars.p = 9000
[tunnels.u]
from = "a, b"
to = "w"
dynamic = ["1080"]
reclaim = true
[[exclude]]
from = "b"
to = "w"
tunnels = ["u"]
""", tmp_path)
    t, u = cfg.tun.links(cfg.host("a"))
    assert (t.tunnel.keep, t.forwards, t.tunnel.reclaim) == ("manual", [("local", "8000:localhost:80")], False)
    assert u.tunnel.reclaim
    [t] = cfg.tun.links(cfg.host("b"))
    assert (t.tunnel.keep, t.forwards) == ("always", [("local", "9000:localhost:80")])
    assert cfg.tun.tunnels["t"].keep == "manual"

from click.testing import CliRunner

from dee.cli import cli


def run(*args, code=0):
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == code, r.output
    return r


def test_help():
    out = run("--help").output
    for verb in ("list", "show", "status", "check", "start", "stop", "restart", "sync", "logs"):
        assert verb in out


def test_hosts(example):
    lines = run("list", "hosts").output.splitlines()
    assert lines[0].split() == ["HOST", "SSH", "ID", "TAGS"]
    [mine] = [ln for ln in lines if ln.startswith("*")]
    assert mine.split()[:3] == ["*", "haiku", "haiku"] and mine.split()[-1].startswith("home,seat,x11")
    assert any("bviren@wcgpu0" in ln for ln in lines)


def test_hosts_undeclared(example):
    r = run("--host", "elsewhere", "list", "host")
    assert "elsewhere, is not in" in r.output and not any(ln.startswith("*") for ln in r.output.splitlines())


def test_show_this_host(example):
    out = run("list", "units").output
    assert out.startswith("haiku (home,seat,x11")
    assert "arbtt.service" in out and "update-doxy" not in out
    assert [ln.split()[:4] for ln in out.splitlines() if ln.startswith("arbtt")] == [
        ["arbtt", "arbtt.service", "session", "restart"]
    ]
    assert "foreign (not managed): messnet.service" in out


def test_show_other_host(example):
    out = run("list", "unit", "hierocles").output
    assert "update-doxy.timer" in out and "arbtt" in out and "grasp-server" in out


def test_show_override(example):
    example.write_text(example.read_text() + '\n[overrides.haiku.backup]\ndropin = "[Timer]\\n"\n')
    assert "backup.timer+" in run("list", "unit").output


def test_show_unknown_host(example):
    assert "unknown host 'nope'" in run("list", "unit", "nope", code=1).output


def test_config_option(example, tmp_path, monkeypatch):
    monkeypatch.delenv("DEE_CONFIG")
    alt = tmp_path / "alt.toml"
    alt.write_text('[hosts.solo]\ntags = ["t"]\n')
    assert "solo" in run("--config", str(alt), "--host", "solo", "list", "unit").output


def test_bad_config(tmp_path):
    (tmp_path / "config.toml").write_text('[units.x]\non = "*"\nkeep = "no"\n')
    r = run("list", "unit", code=1)
    assert "keep must be one of" in r.output


def test_missing_config():
    assert "no such file" in run("list", "hosts", code=1).output


def test_tun_status_moves_reasons_below_the_table(capsys):
    from dee.cli import _print_tun

    up = {"link": "a.w", "keep": "always", "state": "up 1d", "forwards": ["-L 1:x:1"]}
    down = {"link": "b.w", "keep": "session", "state": "retry in 1m: couldn't listen on local port(s) 443 (why)",
            "forwards": ["-L 127.0.0.2:443:x:443"]}
    _print_tun({"session": True, "tunnels": [up, down, {**down, "link": "c.w", "state": "stopped: gone"}]})
    out = capsys.readouterr().out.splitlines()
    assert out[2].split()[:3] == ["a.w", "always", "up"]
    assert out[3].split()[:3] == ["b.w", "session", "[0]"] and out[4].split()[2] == "[1]"
    assert out[5:] == ["[0] retry in 1m: couldn't listen on local port(s) 443 (why)", "[1] stopped: gone"]

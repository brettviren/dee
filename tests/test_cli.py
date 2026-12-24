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
    assert mine.split()[:3] == ["*", "haiku", "bv@haiku"] and "seat,x11" in mine.split()[-1]
    assert any("bviren@wcgpu0" in ln for ln in lines)


def test_hosts_undeclared(example):
    r = run("--host", "elsewhere", "list", "host")
    assert "elsewhere, is not in" in r.output and not any(ln.startswith("*") for ln in r.output.splitlines())


def test_show_this_host(example):
    out = run("list", "units").output
    assert out.startswith("haiku (seat,x11")
    assert "arbtt.service" in out and "update-doxy" not in out
    assert [ln.split()[:4] for ln in out.splitlines() if ln.startswith("arbtt")] == [
        ["arbtt", "arbtt.service", "session", "restart"]
    ]
    assert "foreign (not managed): messnet.service" in out


def test_show_other_host(example):
    out = run("list", "unit", "hierocles").output
    assert "update-doxy.timer" in out and "arbtt" in out and "grasp-server" in out


def test_show_override(example):
    with open(example, "a") as f:
        f.write('\n[[override]]\non = "haiku"\nunits = ["backup"]\nhost_dropin = "[Timer]\\n"\n')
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


def test_add_and_remove_host(example, tmp_path):
    hosts, before = tmp_path / "hosts.toml", example.read_text()
    out = run("add", "host", "newbox", "--tags", "home,desktop", "--id", "9").output
    assert f"saved {hosts}" in out and example.read_text() == before
    text = hosts.read_text()
    assert text.startswith("# ~/.config/hosts.toml") and "account" not in text.split("newbox")[1]
    assert "bv@newbox" in run("list", "hosts").output
    run("add", "host", "haiku", "--untag", "seat")
    assert "seat" not in run("show", "host", "haiku").output
    run("remove", "host", "newbox")
    assert "newbox" not in hosts.read_text()
    text = hosts.read_text()  # the manifest names this one
    assert "not saved" in run("remove", "host", "hokum", code=1).output and hosts.read_text() == text


def test_warns_of_unknown_key_in_hosts_file(example, tmp_path):
    hosts = tmp_path / "hosts.toml"
    hosts.write_text(hosts.read_text() + '\n[hosts.odd]\ncolour = "red"\n')
    r = run("list", "hosts")
    assert "odd" in r.output and "colour" in r.output


def test_completions_command(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))
    (tmp_path / "config.toml").write_text("not [valid toml")
    invoke = CliRunner().invoke

    res = invoke(cli, ["completions", "-s", "bash"])
    assert res.exit_code == 0, res.output
    assert "_DEE_COMPLETE=bash_complete" in res.output

    out = tmp_path / "x" / "_dee"
    assert invoke(cli, ["completions", "-s", "zsh", "-o", str(out)]).exit_code == 0
    assert out.read_text().startswith("#compdef dee")
    res = invoke(cli, ["completions", "-s", "zsh", "-o", str(out)])
    assert res.exit_code != 0 and "--force" in res.output
    assert invoke(cli, ["completions", "-s", "zsh", "-o", str(out), "-f"]).exit_code == 0

    res = invoke(cli, ["completions", "-s", "fish", "-i"])
    path = tmp_path / "conf" / "fish" / "completions" / "dee.fish"
    assert res.exit_code == 0 and res.output.strip() == str(path)
    assert "fish_complete" in path.read_text()
    assert invoke(cli, ["completions", "-s", "fish", "-i"]).exit_code != 0

    res = invoke(cli, ["completions", "-s", "bash", "-i"])
    assert res.output.strip() == str(tmp_path / "data" / "bash-completion" / "completions" / "dee")

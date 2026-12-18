import subprocess

from click.testing import CliRunner

from dee import cli as cli_mod
from dee import fleet, status, survey
from dee.cli import Ctx, cli
from dee.config import Host
from dee.systemd import Systemctl

H = Host("wcgpu0", ["work"], "bviren")


def test_argv_local_and_remote(monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    monkeypatch.setenv(fleet.ENV_SSH_OPTIONS, "-F ~/.ssh/config -o 'ControlPath=none'")
    assert fleet.argv(H, ["ls", "a b"], local="wcgpu0") == ["ls", "a b"]
    a = fleet.argv(H, ["ls", "a b"], local="hokum")
    assert a[0] == "ssh" and "BatchMode=yes" in a and a[-3:] == ["bviren@wcgpu0", "--", "ls 'a b'"]
    assert "/home/me/.ssh/config" in a and "ControlPath=none" in a


def test_offline(monkeypatch):
    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 255, "", "Warning: No xauth data\nssh: connect to host x: timed out\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    r = fleet.run_one(H, ["true"], local="hokum")
    assert r.offline and r.why == "ssh: connect to host x: timed out"
    assert not fleet.run_one(H, ["true"], local="wcgpu0").offline  # a local failure is not "offline"


def test_survey_parse():
    sv = survey.Survey(H, facts=survey.parse("systemd=257\nfailed=a.service b.timer\ndee=-\njunk line\n"))
    assert sv.get("systemd") == "257" and sv.get("failed") == "2" and sv.get("dee_sync") == "-"
    assert sv.get("linger") == "-"


def test_survey_script_runs_here():
    sv = survey.survey(Host("here"), local="here")
    assert sv.online and sv.facts["journal"] in ("persistent", "volatile") and "missing" in sv.facts


SHOW = "Id=syncthing.service\nLoadState=loaded\nActiveState=active\nSubState=running\n\n" \
       "Id=graphical-session.target\nLoadState=loaded\nActiveState=inactive\nSubState=dead\n"  # fmt: skip
STATE = '{"version": 1, "units": {"syncthing.service": {"name": "syncthing", "keep": "always", "pending": true}}}'


def remote_runner(calls, offline=False):
    def run(argv):
        calls.append(list(argv))
        if offline:
            return fleet.Result(H, 255, "", "ssh: no route")
        if argv[0] == "sh":
            return fleet.Result(H, 0, STATE, "")
        return fleet.Result(H, 0, SHOW if "show" in argv else "", "")

    return run


def test_remote_status(tmp_path):
    from dee import config

    p = tmp_path / "c.toml"
    p.write_text('[hosts.wcgpu0]\naccount = "bviren"\n[units.syncthing]\non = "*"\n')
    cfg = config.load(p)
    calls = []
    st = status.collect(cfg, cfg.hosts["wcgpu0"], Systemctl(runner=remote_runner(calls)))
    assert st.online and st.synced and not st.session
    assert [(r.unit, r.state, r.note) for r in st.rows] == [("syncthing.service", "active/running", "pending")]
    assert calls[0][:2] == ["sh", "-c"] and calls[1][:3] == ["systemctl", "--user", "show"]
    off = status.collect(cfg, cfg.hosts["wcgpu0"], Systemctl(runner=remote_runner([], offline=True)))
    assert not off.online and off.why == "ssh: no route"


def test_cli_status_offline_exit(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text('[hosts.haiku]\n[hosts.wcgpu0]\naccount = "bviren"\n[units.syncthing]\non = "*"\n')
    monkeypatch.setattr(Ctx, "systemctl_for", lambda self, h: Systemctl(runner=remote_runner([], offline=True)))
    r = CliRunner().invoke(cli, ["status", "unit", "--all"])
    assert r.exit_code == 1 and "haiku (haiku): offline" in r.output and "wcgpu0 (bviren@wcgpu0): offline" in r.output


def test_cli_logs(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text('[hosts.haiku]\n[hosts.wcgpu0]\naccount = "bviren"\n'
                 '[units.sync]\nunit = "syncthing.service"\non = "*"\n')
    ran = []
    monkeypatch.setattr(cli_mod, "_exec", ran.append)
    assert CliRunner().invoke(cli, ["logs", "-n", "5", "sync"]).exit_code == 0
    assert ran[-1] == ["journalctl", "--user", "-n", "5", "-u", "syncthing.service"]
    assert CliRunner().invoke(cli, ["logs", "--on", "wcgpu0", "-f"]).exit_code == 0
    assert ran[-1][0] == "ssh" and "bviren@wcgpu0" in ran[-1]
    assert ran[-1][-1].endswith("-f -u dee-sync.service -u dee-pending.service --no-pager")
    assert CliRunner().invoke(cli, ["logs", "--on", "nowhere"]).exit_code == 1

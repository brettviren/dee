import os
import subprocess
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from dee import config, sync
from dee.cli import Ctx, cli
from dee.systemd import SESSION_TARGET, UnitInfo, parse_show

MANIFEST = """
[hosts.haiku]
tags = ["home", "x11"]
[hosts.hal]
tags = ["home"]

[units.syncthing]
on = "*"
on_change = "restart"
dropin = '''
[Service]
Environment=STNORESTART=1
'''

[units.sticky]
unit = "emacs@sticky.service"
on = "x11"
keep = "session"
on_change = "defer"

[units.backup]
unit = "backup.timer"
on = "home"

[units.tool]
on = "haiku"
keep = "manual"

[[override]]
on = "haiku"
units = ["backup"]
host_dropin = '''
[Timer]
OnCalendar=04:13
'''
"""


class FakeSystemctl:
    """Just enough of systemctl --user: unit states, `cat` text, and a call log."""

    local = True
    runner = None

    def __init__(self, units=(), running=(), session=False):
        self.units = {u: UnitInfo(u, "loaded") for u in units}
        for u in running:
            self.units[u].active, self.units[u].sub = "active", "running"
        self.units[SESSION_TARGET] = UnitInfo(SESSION_TARGET, "loaded", "active" if session else "inactive")
        self.text = {u: f"# {u}\n" for u in units}
        self.calls = []
        self.unmet = set()  # units whose Condition*= fails: start/restart skip them

    def run(self, *args, check=True):
        self.calls.append(args)
        verb, names = args[0], [a for a in args[1:] if not a.startswith("-")]
        if verb == "daemon-reload":  # load the unit files dee wrote
            for f in root().glob("*.*"):
                if f.is_file() and f.name not in self.units:
                    self.units[f.name] = UnitInfo(f.name, "loaded")
        for n in names:
            if n not in self.units:
                return subprocess.CompletedProcess(args, 5, "", f"Unit {n} not found.")
            if verb in ("start", "restart") and n in self.unmet:
                self.units[n].condition_unmet = True
            elif verb in ("start", "restart") or (verb == "try-restart" and self.units[n].running):
                self.units[n].active, self.units[n].sub = "active", "running"
                self.units[n].since = time.time()
            elif verb == "stop":
                self.units[n].active, self.units[n].sub = "inactive", "dead"
        return subprocess.CompletedProcess(args, 0, "", "")

    def show(self, units):
        return {u: self.units.get(u, UnitInfo(u)) for u in units}

    def cat(self, unit):
        return self.text.get(unit, "")

    def list_units(self, patterns):
        return {}

    def verbs(self):
        return [c[0] for c in self.calls]


ALL = ["syncthing.service", "emacs@sticky.service", "backup.timer", "tool.service"]


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(MANIFEST)
    return config.load(p)


def root() -> Path:
    from dee.systemd import unit_dir

    return unit_dir()


def do_sync(cfg, fake, host="haiku", **kw):
    state = sync.State.load()
    p = sync.plan(cfg, cfg.host(host), fake, state)
    return p, sync.execute(cfg, p, fake, state, **kw)


def test_generate(cfg):
    files = sync.generate(cfg, cfg.host("haiku"))
    assert all(t.startswith(sync.MARK) for t in files.values())
    assert "Wants=dee-sync.path\nWants=syncthing.service\nWants=backup.timer\n" in files["dee-always.target"]
    assert "tool.service" not in files["dee-always.target"]  # manual
    assert "Wants=emacs@sticky.service" in files["dee-session.target"]
    assert "Wants=dee-always.target" in files["default.target.d/50-dee.conf"]
    assert "Wants=dee-session.target" in files["graphical-session.target.d/50-dee.conf"]
    assert "PartOf=graphical-session.target" in files["emacs@sticky.service.d/50-dee.conf"]
    assert "STNORESTART" in files["syncthing.service.d/50-dee.conf"]
    assert "04:13" in files["backup.timer.d/60-dee-host.conf"]
    hal = sync.generate(cfg, cfg.host("hal"))
    assert "backup.timer.d/60-dee-host.conf" not in hal and "emacs@sticky.service" not in hal[sync.SESSION]


def test_first_sync_then_noop(cfg):
    fake = FakeSystemctl(ALL)
    p, out = do_sync(cfg, fake)
    assert not out.errors
    assert sorted(p.start) == ["backup.timer", "dee-sync.path", "syncthing.service"]  # no session; tool is manual
    assert "enable" not in fake.verbs()
    assert (root() / "dee-always.target").is_file()
    assert fake.verbs().index("daemon-reload") < fake.verbs().index("start")
    again = sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load())
    assert again.empty, again.lines()


def test_session_units_start_with_session(cfg):
    fake = FakeSystemctl(ALL, session=True)
    p, _ = do_sync(cfg, fake)
    assert "emacs@sticky.service" in p.start


def test_adopt_running(cfg):
    fake = FakeSystemctl(ALL, running=["syncthing.service"])
    p, _ = do_sync(cfg, fake)
    assert p.adopt == ["syncthing.service"] and "syncthing.service" not in p.start
    assert not p.changed  # first sight is not a change, however it was started


def test_failed_not_restarted(cfg):
    fake = FakeSystemctl(ALL)
    fake.units["backup.timer"].active = "failed"
    p, _ = do_sync(cfg, fake)
    assert "backup.timer" not in p.start


def test_missing_unit(cfg):
    fake = FakeSystemctl([u for u in ALL if u != "backup.timer"])
    p, _ = do_sync(cfg, fake)
    assert "backup.timer" in p.missing and "backup.timer" not in p.start
    assert any("backup.timer: no such unit" in ln for ln in p.lines())


def test_deselected_is_stopped_before_files_go(cfg, tmp_path):
    fake = FakeSystemctl(ALL)
    do_sync(cfg, fake)
    assert (root() / "syncthing.service.d/50-dee.conf").exists()
    text = MANIFEST.replace('[units.syncthing]\non = "*"', '[units.syncthing]\non = "hal"')
    cfg2 = config.parse(text, tmp_path / "config.toml")
    fake.calls.clear()
    p, out = do_sync(cfg2, fake)
    assert p.stop == ["syncthing.service"] and "syncthing.service" in p.forget
    assert fake.calls[0] == ("stop", "--", "syncthing.service")
    assert not (root() / "syncthing.service.d").exists()
    assert "syncthing.service" not in sync.State.load().units


@pytest.mark.parametrize(("old", "new"), [
    ('[units.syncthing]\non = "*"', '[units.syncthing]\non = "!*"'),
    ("[[override]]", '[[exclude]]\non = "*"\nunits = ["syncthing"]\n\n[[override]]'),
])  # fmt: skip
def test_disabled_everywhere(cfg, tmp_path, old, new):
    """The ways docs/howto/disable-units.md gives to disable a unit but keep its definition."""
    fake = FakeSystemctl(ALL)
    do_sync(cfg, fake)
    assert old in MANIFEST
    cfg2 = config.parse(MANIFEST.replace(old, new, 1), tmp_path / "config.toml")
    assert "syncthing" in cfg2.units.units
    assert not any(u.name == "syncthing" for h in cfg2.hosts.values() for u in cfg2.units.for_host(h))
    p, _ = do_sync(cfg2, fake)
    assert p.stop == ["syncthing.service"]


def test_unrelated_files_left_alone(cfg):
    mine = root() / "ssh-tun-x.service"
    mine.parent.mkdir(parents=True)
    mine.write_text("# Generated by ssh-tun\n")
    do_sync(cfg, FakeSystemctl(ALL))
    assert mine.read_text() == "# Generated by ssh-tun\n"


def test_on_change_restart_and_defer(cfg):
    fake = FakeSystemctl(ALL, running=ALL[:2], session=True)
    do_sync(cfg, fake)
    fake.text["syncthing.service"] += "ExecStart=/new\n"
    fake.text["emacs@sticky.service"] += "ExecStart=/new\n"
    fake.calls.clear()
    p, out = do_sync(cfg, fake)
    assert p.changed == {"syncthing.service": "restart", "emacs@sticky.service": "defer"}
    assert ("try-restart", "--", "syncthing.service") in fake.calls
    assert ("try-restart", "--", "emacs@sticky.service") not in fake.calls
    state = sync.State.load()
    assert state.units["emacs@sticky.service"].pending and not state.units["syncthing.service"].pending
    p = sync.plan(cfg, cfg.host("haiku"), fake, state)  # still pending: nothing for a sync to do
    assert p.empty and not p.changed and p.deferred == ["emacs@sticky.service"]
    assert any("`dee restart unit --pending`" in ln for ln in p.lines())
    out = sync.apply_pending(fake, state, ["sticky"])
    assert out.done == ["restart emacs@sticky.service"]
    assert sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).empty


def test_dropin_edit_counts_as_change(cfg, tmp_path):
    fake = FakeSystemctl(ALL, running=["syncthing.service"])
    do_sync(cfg, fake)
    cfg2 = config.parse(MANIFEST.replace("STNORESTART=1", "STNORESTART=0"), tmp_path / "config.toml")
    p = sync.plan(cfg2, cfg2.host("haiku"), fake, sync.State.load())
    assert p.changed == {"syncthing.service": "restart"} and p.need_reload


def test_watch_file(tmp_path, monkeypatch):
    watched = tmp_path / "app.toml"
    watched.write_text("a = 1\n")
    text = f'[hosts.haiku]\n[units.app]\non = "*"\non_change = "reload"\nwatch = ["{watched}"]\n'
    cfg = config.parse(text, tmp_path / "config.toml")
    fake = FakeSystemctl(["app.service"], running=["app.service"])
    do_sync(cfg, fake)
    assert sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).empty
    watched.write_text("a = 2\n")
    p, _ = do_sync(cfg, fake)
    assert p.changed == {"app.service": "reload"} and ("reload", "--", "app.service") in fake.calls


def test_parse_show():
    text = "Id=a.service\nLoadState=loaded\nActiveState=active\nSubState=running\n\nId=b.timer\nLoadState=not-found\n"
    info = parse_show(text, ["a.service", "b.timer", "c.service"])
    assert info["a.service"].running and not info["b.timer"].loaded and info["c.service"].load == "not-found"


# ---- CLI -------------------------------------------------------------------------------


@pytest.fixture
def cli_fake(cfg, monkeypatch):
    fake = FakeSystemctl(ALL)
    monkeypatch.setenv("DEE_CONFIG", str(cfg.path))
    monkeypatch.setattr(Ctx, "systemctl", lambda self: fake)
    return fake


def invoke(*args, code=0):
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == code, r.output
    return r.output


def test_cli_diff_sync_status(cli_fake):
    assert "start syncthing.service" in invoke("sync", "-n", code=1)
    assert "start backup.timer" in invoke("sync", "--dry-run", code=1)
    assert not (root() / "dee-always.target").exists()
    assert "start syncthing.service" in invoke("sync")
    assert "up to date" in invoke("sync", "-n")
    assert invoke("sync") == ""
    out = invoke("status", "units")
    assert "graphical session inactive" in out
    assert any(ln.split()[:4] == ["syncthing", "syncthing.service", "always", "active/running"]
               for ln in out.splitlines())  # fmt: skip
    assert "nothing pending" in invoke("restart", "unit", "--pending")


def test_cli_start_skipped_by_condition(cli_fake):
    cli_fake.unmet.add("syncthing.service")
    cli_fake.text["syncthing.service"] = "[Unit]\nConditionPathExists=%h/.config/syncthing/config.xml\n"
    r = CliRunner().invoke(cli, ["restart", "unit", "syncthing"])
    assert r.exit_code == 1
    assert "not started, a condition is not met: ConditionPathExists=%h/.config/syncthing/config.xml" in r.output
    assert "restart backup.timer" in invoke("restart", "unit", "backup")


def test_cli_refuses_undeclared_host(cli_fake):
    assert "is not in" in invoke("--host", "elsewhere", "sync", code=1)


# ---- dee-sync.path, hooks, install -------------------------------------------------------


def test_sync_units(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    watched = tmp_path / ".config" / "app.toml"
    text = MANIFEST + f'[units.app]\non = "haiku"\nwatch = ["{watched}", "%h/x.toml"]\n'
    cfg = config.parse(text, tmp_path / ".config" / "dee" / "config.toml")
    files = sync.generate(cfg, cfg.host("haiku"), argv=[str(tmp_path / ".local/bin/dee")])
    path, svc = files[sync.SYNC_PATH], files[sync.SYNC_SERVICE]
    assert "PathChanged=%h/.config/dee/config.toml\n" in path
    assert "PathModified=%h/.config/systemd/user\n" in path
    assert "PathChanged=%h/.config/app.toml\n" in path and "PathChanged=%h/x.toml\n" in path
    assert "ExecStart=%h/.local/bin/dee --config %h/.config/dee/config.toml -l info sync\n" in svc
    assert "Type=oneshot" in svc


def test_exec_line_escapes():
    assert sync.exec_line(["/a b/dee", "50%", "$X"]) == "'/a b/dee' 50%% '$$X'"


def test_install_hooks(tmp_path):
    repo = tmp_path / "dots.git"
    (repo / "hooks").mkdir(parents=True)
    theirs = repo / "hooks" / "post-checkout"
    theirs.write_text("#!/bin/sh\necho mine\n")
    out = sync.install_hooks([repo])
    assert [ln.rsplit("/", 1)[1] for ln in out.done] == ["post-merge", "post-rewrite"]
    assert "isn't dee's" in out.errors[0] and theirs.read_text() == "#!/bin/sh\necho mine\n"
    hook = repo / "hooks" / "post-merge"
    assert hook.stat().st_mode & 0o111 and "start --no-block dee-sync.service" in hook.read_text()
    assert sync.install_hooks([repo]).done == []  # idempotent


def test_cli_install(cli_fake, tmp_path, monkeypatch):
    repo = tmp_path / "repo.d" / "dots.git"
    repo.mkdir(parents=True)
    monkeypatch.setenv("VCSH_REPO_D", str(repo.parent))
    out = invoke("install")
    assert "hook " in out and "start dee-sync.path" in out
    assert (repo / "hooks" / "post-merge").exists()
    assert invoke("install") == ""


def test_deferred_change_applied_by_any_restart(cfg):
    fake = FakeSystemctl(ALL, running=ALL[:2], session=True)
    do_sync(cfg, fake)
    fake.text["emacs@sticky.service"] += "ExecStart=/new\n"
    do_sync(cfg, fake)
    assert sync.State.load().units["emacs@sticky.service"].pending
    fake.units["emacs@sticky.service"].since = time.time() + 1  # e.g. logout and login again
    p, _ = do_sync(cfg, fake)
    assert p.applied == ["emacs@sticky.service"] and not p.changed
    assert not sync.State.load().units["emacs@sticky.service"].pending


def test_apply_pending_skips_restarted(cfg):
    fake = FakeSystemctl(ALL, running=ALL[:2], session=True)
    do_sync(cfg, fake)
    fake.text["emacs@sticky.service"] += "x\n"
    do_sync(cfg, fake)
    fake.units["emacs@sticky.service"].since = time.time() + 1
    fake.calls.clear()
    out = sync.apply_pending(fake, sync.State.load(), [])
    assert "nothing to do" in out.done[0] and not any(c[0] == "try-restart" for c in fake.calls)


def test_session_target_wants_pending_service(cfg):
    files = sync.generate(cfg, cfg.host("haiku"), argv=["/bin/dee"])
    assert f"Wants={sync.PENDING_SERVICE}" in files[sync.SESSION]
    assert "restart unit --pending" in files[sync.PENDING_SERVICE]


def test_show_timestamps_and_binary_newer(tmp_path):
    exe = tmp_path / "prog"
    exe.write_text("")
    os.utime(exe, (2000, 2000))
    text = f"Id=a.service\nLoadState=loaded\nActiveState=active\nActiveEnterTimestamp=@1000\n" \
           f"ExecStart={{ path={exe} ; argv[]={exe} --x ; ignore_errors=no }}\n"  # fmt: skip
    i = parse_show(text, ["a.service"])["a.service"]
    assert i.since == 1000 and i.exec_path == str(exe) and i.binary_newer
    os.utime(exe, (500, 500))
    assert not i.binary_newer


def test_vcsh_repos_default(tmp_path, monkeypatch):
    monkeypatch.delenv("VCSH_REPO_D", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "vcsh" / "repo.d" / "dots.git").mkdir(parents=True)
    assert sync.vcsh_repos() == [tmp_path / "vcsh" / "repo.d" / "dots.git"]


def test_cli_install_warns_without_repos(cli_fake, tmp_path, monkeypatch):
    monkeypatch.setenv("VCSH_REPO_D", str(tmp_path / "nowhere"))
    r = CliRunner().invoke(cli, ["install", "--no-sync"])
    assert r.exit_code == 0 and "no vcsh repos found" in r.output


# ---- masking ----------------------------------------------------------------------------

MASKING = """
[hosts.haiku]
[units.gpg-ssh]
unit = "gpg-agent-ssh.socket"
on = "*"
keep = "masked"
[units.syncthing]
on = "*"
"""


def test_mask_then_noop_then_unmask(tmp_path):
    cfg = config.parse(MASKING, tmp_path / "config.toml")
    fake = FakeSystemctl(["gpg-agent-ssh.socket", "syncthing.service"], running=["gpg-agent-ssh.socket"])
    files = sync.generate(cfg, cfg.host("haiku"), argv=["/bin/dee"])
    assert "gpg-agent-ssh.socket" not in files[sync.ALWAYS] and not any("gpg-agent-ssh" in f for f in files)
    p, out = do_sync(cfg, fake)
    assert p.mask == ["gpg-agent-ssh.socket"] and p.halt == ["gpg-agent-ssh.socket"]
    link = root() / "gpg-agent-ssh.socket"
    assert link.is_symlink() and os.readlink(link) == os.devnull
    verbs = fake.verbs()
    assert verbs.index("daemon-reload") < fake.calls.index(("stop", "--", "gpg-agent-ssh.socket"))
    assert "gpg-agent-ssh.socket" not in p.start
    assert sync.State.load().units["gpg-agent-ssh.socket"].keep == "masked"
    assert sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).empty
    cfg2 = config.parse(MASKING.replace('keep = "masked"', 'keep = "manual"'), tmp_path / "config.toml")
    fake.calls.clear()
    p, _ = do_sync(cfg2, fake)
    assert p.unmask == ["gpg-agent-ssh.socket"] and not link.is_symlink()
    assert ("stop", "--", "gpg-agent-ssh.socket") not in fake.calls
    assert sync.State.load().units["gpg-agent-ssh.socket"].keep == "manual"


def test_mask_deselected_is_unmasked_and_forgotten(tmp_path):
    cfg = config.parse(MASKING, tmp_path / "config.toml")
    fake = FakeSystemctl(["gpg-agent-ssh.socket", "syncthing.service"])
    do_sync(cfg, fake)
    cfg2 = config.parse(MASKING.replace('on = "*"\nkeep', 'on = "nohost"\nkeep').replace(
        "[hosts.haiku]", "[hosts.haiku]\n[hosts.nohost]"), tmp_path / "config.toml")
    p, _ = do_sync(cfg2, fake)
    assert p.unmask == ["gpg-agent-ssh.socket"] and "gpg-agent-ssh.socket" in p.forget and not p.stop
    assert "gpg-agent-ssh.socket" not in sync.State.load().units


def test_mask_blocked_by_real_file(tmp_path):
    cfg = config.parse(MASKING, tmp_path / "config.toml")
    real = root() / "gpg-agent-ssh.socket"
    real.parent.mkdir(parents=True)
    real.write_text("[Socket]\n")
    p = sync.plan(cfg, cfg.host("haiku"), FakeSystemctl(["gpg-agent-ssh.socket"]), sync.State.load())
    assert p.blocked == ["gpg-agent-ssh.socket"] and not p.mask
    assert any("real file" in ln for ln in p.lines())


def test_unseen_unit_file_triggers_reload_and_start(cfg, monkeypatch, tmp_path):
    vcsh_dir = tmp_path / "vcsh-units"
    vcsh_dir.mkdir()
    monkeypatch.setattr(sync, "unit_file_exists", lambda name: (vcsh_dir / name).exists())
    fake = FakeSystemctl([u for u in ALL if u != "backup.timer"])
    do_sync(cfg, fake)
    assert sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).missing == ["backup.timer"]
    (vcsh_dir / "backup.timer").write_text("[Timer]\n")  # vcsh pulls it in; systemd still says not-found
    p = sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load())
    assert p.unseen == ["backup.timer"] and p.need_reload and "backup.timer" in p.start and not p.missing
    assert "systemd hasn't seen backup.timer yet" in "\n".join(p.lines())
    orig = fake.run

    def run(*args, check=True):  # the reload is what makes systemd find it
        if args[0] == "daemon-reload":
            fake.units["backup.timer"] = sync.UnitInfo("backup.timer", "loaded")
        return orig(*args, check=check)

    fake.run = run
    sync.execute(cfg, p, fake, sync.State.load())
    assert fake.units["backup.timer"].running


def test_unit_file_exists_template(tmp_path):
    from dee.systemd import unit_file_exists

    (tmp_path / "emacs@.service").write_text("")
    assert unit_file_exists("emacs@sticky.service", [tmp_path])
    assert not unit_file_exists("other.service", [tmp_path])


def test_dee_argv_prefers_running_script(tmp_path, monkeypatch):
    script = tmp_path / "bin" / "dee"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr("sys.argv", [str(script), "sync"])
    monkeypatch.setenv("PATH", "/nonexistent")
    assert sync.dee_argv() == [str(script)]
    monkeypatch.setattr("sys.argv", ["/usr/lib/python3/runpy.py"])
    assert sync.dee_argv()[1:] == ["-m", "dee"]


# ---- [tools.NAME] -----------------------------------------------------------------------


def tool_cfg(tmp_path, on="haiku", stop=True):
    marks = tmp_path / "marks"
    marks.mkdir(exist_ok=True)
    text = (
        MANIFEST
        + f"""
[tools.myweb]
on = "{on}"
active = ["myweb-sync.timer"]
start = "echo up >> {marks}/start"
"""
        + (f'stop = "echo down >> {marks}/stop"\n' if stop else "")
    )
    return config.parse(text, tmp_path / "config.toml"), marks


def test_foreign_tool_started_once_then_stopped(tmp_path):
    cfg, marks = tool_cfg(tmp_path)
    fake = FakeSystemctl(ALL)
    p, out = do_sync(cfg, fake)
    assert "myweb" in p.tool_start and not out.errors
    assert any(d.startswith("start foreign myweb: ran") for d in out.done)
    assert (marks / "start").read_text() == "up\n"
    assert sync.State.load().tools == {"myweb": f"echo down >> {marks}/stop"}
    # the tool left its timer active: nothing more to do, and dee still never touches it
    fake.units["myweb-sync.timer"] = UnitInfo("myweb-sync.timer", "loaded", "active", "waiting")
    p = sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load())
    assert not p.tool_start and not p.tool_stop
    assert not any("myweb" in " ".join(c) for c in fake.calls if c[0] in ("start", "stop"))
    # deselected: the remembered stop command runs, even though the entry's stop was since edited
    cfg2, _ = tool_cfg(tmp_path, on="hal")
    p, out = do_sync(cfg2, fake)
    assert list(p.tool_stop) == ["myweb"] and not out.errors
    assert (marks / "stop").read_text() == "down\n"
    assert sync.State.load().tools == {}
    assert sync.plan(cfg2, cfg2.host("haiku"), fake, sync.State.load()).empty


def test_foreign_tool_already_up_is_adopted(tmp_path):
    cfg, marks = tool_cfg(tmp_path)
    fake = FakeSystemctl(ALL)
    fake.units["myweb-sync.timer"] = UnitInfo("myweb-sync.timer", "loaded", "active", "waiting")
    p, _ = do_sync(cfg, fake)
    assert not p.tool_start and "myweb" in p.tool_adopt and not (marks / "start").exists()
    assert "myweb" in sync.State.load().tools
    assert sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).tool_adopt == {}


def test_foreign_tool_failure_is_retried_and_failed_unit_left(tmp_path):
    cfg, marks = tool_cfg(tmp_path)
    cfg.units.tools_for_host(cfg.host("haiku"))[0].start = "echo no >&2; exit 3"
    fake = FakeSystemctl(ALL)
    p, out = do_sync(cfg, fake)
    assert out.errors == ["start foreign myweb: `echo no >&2; exit 3` exited 3: no"]
    assert sync.State.load().tools == {}
    assert "myweb" in sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).tool_start
    fake.units["myweb-sync.timer"] = UnitInfo("myweb-sync.timer", "loaded", "failed", "failed")
    assert not sync.plan(cfg, cfg.host("haiku"), fake, sync.State.load()).tool_start


def test_foreign_tool_without_stop_is_just_forgotten(tmp_path):
    cfg, marks = tool_cfg(tmp_path, stop=False)
    fake = FakeSystemctl(ALL)
    do_sync(cfg, fake)
    cfg2, _ = tool_cfg(tmp_path, on="hal", stop=False)
    p, out = do_sync(cfg2, fake)
    assert p.tool_forget == ["myweb"] and not p.tool_stop and sync.State.load().tools == {}


def test_foreign_tool_shown_in_diff(tmp_path, cli_fake):
    path = tmp_path / "config.toml"
    path.write_text(
        path.read_text() + '\n[tools.myweb]\non = "haiku"\nactive = ["myweb-sync.timer"]\nstart = "true"\n'
    )
    assert "run `true` (starts foreign myweb)" in invoke("sync", "-n", code=1)
    assert "foreign myweb" in invoke("list", "unit")


# ---- the daemon's units and the ssh aliases --------------------------------------------------

TUN = """
[hosts.w]
[tun]
ssh_include = "{inc}"
[tunnels.git]
from = "haiku"
to = "w"
keep = "always"
remote = ["2222:localhost:22"]
alias = {{ name = "gitea", port = 2222 }}
"""


def test_daemon_units_where_needed(tmp_path):
    plain = config.parse(MANIFEST, tmp_path / "c.toml")
    assert sync.DAEMON_SERVICE not in sync.generate(plain, plain.host("haiku"), argv=["/bin/dee"])
    cfg = config.parse(MANIFEST + TUN.format(inc="") + '[web]\non = "haiku"\nport = 8999\n', tmp_path / "c.toml")
    files = sync.generate(cfg, cfg.host("haiku"), argv=["/bin/dee"])
    svc = files[sync.DAEMON_SERVICE]
    assert "ExecStart=/bin/dee --config" in svc and "--host haiku -l info run daemon" in svc and "Type=notify" in svc
    assert "Requires=dee.socket" in svc and "Wants=dee-web.socket" in svc
    assert "ListenStream=%t/dee/dee.sock" in files[sync.DAEMON_SOCKET]
    web = files[sync.WEB_SOCKET]
    assert "ListenStream=%t/dee/web/front.sock" in web and "ListenStream=127.0.0.1:8999" in web
    assert "FileDescriptorName=web" in web
    assert "Wants=dee.socket\nWants=dee-web.socket\nWants=dee.service\n" in files[sync.ALWAYS]
    # w has neither tunnels from it nor a front door: no daemon
    assert sync.DAEMON_SERVICE not in sync.generate(cfg, cfg.host("w"), argv=["/bin/dee"])


def test_sync_starts_daemon_and_writes_ssh_aliases(tmp_path):
    inc = tmp_path / "ssh" / "config.dee"
    p = tmp_path / "config.toml"
    p.write_text(MANIFEST + TUN.format(inc=inc))
    cfg = config.load(p)
    fake = FakeSystemctl(ALL)
    plan, out = do_sync(cfg, fake, host="haiku")
    assert sync.DAEMON_SOCKET in plan.start and sync.DAEMON_SERVICE in plan.start
    assert sync.WEB_SOCKET not in plan.start  # no [web]
    assert not inc.exists()  # the alias lands on w, not haiku
    plan, out = do_sync(cfg, fake, host="w")
    assert "Host gitea\n    HostName localhost\n    Port 2222" in inc.read_text()
    assert inc.read_text().startswith(sync.MARK)
    inc.write_text("# mine\n")
    inc.write_text("# mine\n")
    plan = sync.plan(cfg, cfg.host("w"), fake, sync.State.load())
    assert plan.ssh_blocked == inc and plan.ssh_write is None
    inc.write_text("# Generated by ssh-tun\nold\n")  # ssh-tun's file is taken over
    assert sync.plan(cfg, cfg.host("w"), fake, sync.State.load()).ssh_write[0] == inc

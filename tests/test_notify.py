import json
import subprocess

import pytest
from click.testing import CliRunner

from dee import config, notify, sync
from dee.cli import Ctx, cli


@pytest.fixture
def fake_messnet(tmp_path, monkeypatch):
    """A messnet that records its argv as JSON lines."""
    log = tmp_path / "emitted.jsonl"
    exe = tmp_path / "messnet"
    exe.write_text(f'#!/bin/sh\npython3 -c \'import json,sys; print(json.dumps(sys.argv[1:]))\' "$@" >> {log}\n')
    exe.chmod(0o755)
    monkeypatch.setattr(notify, "find", lambda name: str(exe) if name == "messnet" else None)
    return lambda: [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []


def test_emit(fake_messnet):
    assert notify.emit("x.y.v1", "subj", {"a": "b", "n": 3, "l": ["p"]})
    [argv] = fake_messnet()
    assert argv[:6] == ["emit", "x.y.v1", "-s", "subj", "-P", "dee"]
    assert argv[6:] == ['a:="b"', "n:=3", 'l:=["p"]']


def test_emit_without_messnet():
    assert notify.emit("x.y.v1", "s", {}) is False  # conftest hides messnet


def test_sync_data():
    out = sync.Outcome(["write /u/a.target", "remove /u/b.conf", "daemon-reload", "start x.service"], ["e"])
    d = notify.sync_data("h", "/c.toml", out)
    assert d == {"host": "h", "config": "/c.toml", "actions": ["daemon-reload", "start x.service"], "files": 2,
                 "errors": ["e"]}  # fmt: skip


def test_on_failure_dropins(tmp_path):
    text = '[hosts.h]\n[units.a]\non = "*"\n[units.b]\nunit = "b.timer"\non = "*"\n' \
           '[units.t]\nunit = "t.target"\non = "*"\n'  # fmt: skip
    cfg = config.parse(text, tmp_path / "c.toml")
    files = sync.generate(cfg, cfg.host("h"), argv=["/bin/dee"])
    assert sync.ON_FAILURE in files["a.service.d/50-dee.conf"]
    assert sync.ON_FAILURE in files["b.service.d/50-dee.conf"] and "b.timer.d/50-dee.conf" not in files
    assert "t.target.d/50-dee.conf" not in files
    assert files["dee-notify@.service"].rstrip().endswith("notify-failed %i")
    assert sync.ON_FAILURE in files[sync.SYNC_SERVICE]
    off = config.parse(text + "[notify]\non_failure = false\n", tmp_path / "c.toml")
    assert "a.service.d/50-dee.conf" not in sync.generate(off, off.host("h"), argv=["/bin/dee"])


def test_notify_section_errors(tmp_path):
    with pytest.raises(config.ConfigError, match="allowed keys"):
        config.parse("[notify]\nmail = 'x'\n", tmp_path / "c.toml")


def test_notify_failed_cmd(tmp_path, monkeypatch, fake_messnet):
    p = tmp_path / "config.toml"
    p.write_text('[hosts.haiku]\n[units.a]\non = "*"\n')

    class Sysctl:
        def run(self, *args, check=True):
            return subprocess.CompletedProcess(args, 0, "Result=exit-code\nExecMainStatus=3\nNRestarts=5\n", "")

    monkeypatch.setattr(Ctx, "systemctl", lambda self: Sysctl())
    r = CliRunner().invoke(cli, ["notify-failed", "a.service"])
    assert r.exit_code == 0, r.output
    [argv] = fake_messnet()
    assert argv[1:4] == ["systemd.unit.failed.v1", "-s", "a.service"]
    assert 'result:="exit-code"' in argv and 'status:=3' in argv and 'host:="haiku"' in argv


def test_failure_numbers(monkeypatch):
    class Sys:
        def run(self, *args, check=True):
            return subprocess.CompletedProcess(args, 0, "Result=exit-code\nExecMainStatus=1\nNRestarts=\n", "")

    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "l1\nl2\n", ""))
    d = notify.failure(Sys(), "x.service")
    assert d == {"unit": "x.service", "result": "exit-code", "status": 1, "restarts": None, "log": ["l1", "l2"]}

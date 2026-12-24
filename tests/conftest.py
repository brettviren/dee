import shutil
import tempfile
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Keep every test away from the real manifest, hostname, messnet and mail."""
    from dee import notify, systemd

    monkeypatch.setattr(notify, "find", lambda exe: None)
    monkeypatch.setattr(systemd, "search_path", lambda: [tmp_path / "units"])
    monkeypatch.setenv("DEE_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("HOSTS_CONFIG", str(tmp_path / "hosts.toml"))
    (tmp_path / "hosts.toml").touch()  # most tests declare theirs in the manifest
    monkeypatch.setenv("DEE_HOST", "haiku")
    monkeypatch.delenv("TELI_HOST", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("DEE_UNIT_DIR", str(tmp_path / "units"))
    monkeypatch.setenv("DEE_STATE_DIR", str(tmp_path / "state"))
    home = tmp_path / "home"  # e.g. [tun] ssh_include defaults to ~/.ssh/config.dee
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    run = Path(tempfile.mkdtemp(prefix="dee-", dir="/tmp"))  # Unix socket paths must stay short
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.delenv("DEE_SOCKET", raising=False)
    yield
    shutil.rmtree(run, ignore_errors=True)


@pytest.fixture
def example(tmp_path) -> Path:
    p = tmp_path / "config.toml"
    p.write_text((EXAMPLES / "config.toml").read_text())
    (tmp_path / "hosts.toml").write_text((EXAMPLES / "hosts.toml").read_text())
    return p

"""A thin, fakeable wrapper over ``systemctl --user``.

Everything dee asks systemd goes through :class:`Systemctl`, so tests can hand
the sync logic a fake with the same three methods.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

ACTIVE = ("active", "activating", "reloading", "deactivating", "refreshing")
SHOW_PROPS = ("Id", "LoadState", "ActiveState", "SubState", "UnitFileState", "NeedDaemonReload", "FragmentPath",
              "ActiveEnterTimestamp", "ExecStart", "ConditionResult")
EXEC_PATH_RE = re.compile(r"\bpath=([^ ;]+)")
SESSION_TARGET = "graphical-session.target"


def unit_dir() -> Path:
    """Where dee writes: $DEE_UNIT_DIR, else $XDG_DATA_HOME/systemd/user (~/.local/share/systemd/user).

    systemd searches it like ~/.config/systemd/user (for units and *.d/ drop-ins),
    but it is not under vcsh, so generated files never travel between hosts.
    """
    if p := os.environ.get("DEE_UNIT_DIR"):
        return Path(p)
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "systemd" / "user"


class Ran(Protocol):
    """What running a command gives back (subprocess.CompletedProcess, dee.fleet.Result)."""

    returncode: int
    stdout: str
    stderr: str


def search_path() -> list[Path]:
    """The user unit directories systemd reads (systemd.unit(5)), highest priority first."""
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    dirs = [config / "systemd" / "user", Path("/etc/systemd/user")]
    if runtime:
        dirs.append(Path(runtime) / "systemd" / "user")
    dirs += [unit_dir(), Path("/usr/local/lib/systemd/user"), Path("/usr/lib/systemd/user")]
    return dirs


def unit_file_exists(name: str, dirs: list[Path] | None = None) -> bool:
    """Whether a file for ``name`` (or its template, for foo@bar.service) is on disk."""
    names = [name]
    if "@" in name:
        prefix, _, rest = name.partition("@")
        names.append(f"{prefix}@.{rest.rpartition('.')[2]}")
    return any((d / n).exists() for d in (dirs or search_path()) for n in names)


@dataclass
class UnitInfo:
    id: str
    load: str = "not-found"
    active: str = "inactive"
    sub: str = "dead"
    file_state: str = ""
    need_reload: bool = False
    fragment: str = ""
    since: float | None = None  # when it last became active (epoch seconds)
    exec_path: str = ""  # the first ExecStart= program
    condition_unmet: bool = False  # its last start was skipped: a Condition*= failed

    @property
    def binary_newer(self) -> bool:
        """True if the program it runs was replaced after it started (e.g. `uv tool upgrade`)."""
        if not (self.running and self.since and self.exec_path):
            return False
        try:
            return os.stat(self.exec_path).st_mtime > self.since
        except OSError:
            return False

    @property
    def loaded(self) -> bool:
        return self.load == "loaded"

    @property
    def running(self) -> bool:
        return self.active in ACTIVE

    @property
    def failed(self) -> bool:
        return self.active == "failed"


def parse_show(text: str, names: Sequence[str]) -> dict[str, UnitInfo]:
    """Parse ``systemctl show -p ... A B C``: one KEY=VALUE block per unit, in order."""
    blocks: list[dict[str, str]] = [{}]
    for line in text.splitlines():
        if not line.strip():
            if blocks[-1]:
                blocks.append({})
            continue
        k, _, v = line.partition("=")
        blocks[-1][k] = v
    blocks = [b for b in blocks if b]
    out = {}
    for name, b in zip(names, blocks, strict=False):
        m = EXEC_PATH_RE.search(b.get("ExecStart", ""))
        out[name] = UnitInfo(name, b.get("LoadState", "not-found"), b.get("ActiveState", "inactive"),
                             b.get("SubState", "dead"), b.get("UnitFileState", ""),
                             b.get("NeedDaemonReload") == "yes", b.get("FragmentPath", ""),
                             unix_time(b.get("ActiveEnterTimestamp", "")), m.group(1) if m else "",
                             b.get("ConditionResult") == "no")  # fmt: skip
    for name in names:
        out.setdefault(name, UnitInfo(name))
    return out


def conditions(text: str) -> list[str]:
    """The Condition*= lines of a unit's files (``systemctl cat`` text)."""
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith("Condition") and "=" in ln]


def unix_time(value: str) -> float | None:
    """A timestamp from ``systemctl show --timestamp=unix`` ("@1732600000"), or None."""
    if value.startswith("@"):
        try:
            return float(value[1:])
        except ValueError:
            return None
    return None


def first_word(line: str) -> str:
    words = line.replace("\u25cf", " ").split()  # failed units may carry a "●"
    return words[0] if words else ""


class Systemctl:
    """``systemctl --user`` here, or through ``runner`` (an argv -> result function, e.g. dee.fleet.runner)."""

    def __init__(self, exe: str = "systemctl", runner: Callable[[Sequence[str]], Ran] | None = None):
        self.exe = exe
        self.runner = runner

    @property
    def local(self) -> bool:
        """Whether files named by units (e.g. ExecStart programs) are on this machine."""
        return self.runner is None

    def run(self, *args: str, check: bool = True) -> Ran:
        argv = [self.exe, "--user", *args]
        log.debug("run: %s", " ".join(argv))
        if self.runner is None:
            p: Ran = subprocess.run(argv, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
        else:
            p = self.runner(argv)
        if check and p.returncode:
            raise SystemctlError(f"{' '.join(argv)}: {(p.stderr or p.stdout).strip()}")
        return p

    def show(self, units: Iterable[str]) -> dict[str, UnitInfo]:
        names = list(dict.fromkeys(units))
        if not names:
            return {}
        p = self.run("show", "--timestamp=unix", "-p", ",".join(SHOW_PROPS), "--", *names, check=False)
        return parse_show(p.stdout, names)

    def cat(self, unit: str) -> str:
        """The unit's files as systemd would load them now ('' if it has none)."""
        p = self.run("cat", "--", unit, check=False)
        return p.stdout if p.returncode == 0 else ""

    def list_units(self, patterns: Sequence[str]) -> dict[str, UnitInfo]:
        """Units matching globs, loaded or with a unit file."""
        if not patterns:
            return {}
        names: set[str] = set()
        for cmd in (("list-units", "--all"), ("list-unit-files",)):
            p = self.run(*cmd, "--plain", "--no-legend", "--", *patterns, check=False)
            names |= {first_word(line) for line in p.stdout.splitlines() if first_word(line)}
        return self.show(sorted(n for n in names if not n.endswith("@.service")))


class SystemctlError(Exception):
    pass

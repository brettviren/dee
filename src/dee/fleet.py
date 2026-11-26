"""Running a command on many accounts over ssh (manycron-style fan-out).

The current host runs commands directly; every other host goes through
``ssh -o BatchMode=yes [$DEE_SSH_OPTIONS] DEST -- CMD``.  Hosts run in
parallel and results come back in the order asked for.  A host ssh can't
reach (exit 255, or a timeout) is reported as offline rather than failing
the whole run.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from dee.config import Host

SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
ENV_SSH_OPTIONS = "DEE_SSH_OPTIONS"  # extra ssh arguments, shell-quoted (e.g. "-F ~/.ssh/config -o ControlPath=none")
SSH_FAILED = 255


@dataclass
class Result:
    host: Host
    returncode: int
    stdout: str
    stderr: str
    remote: bool = True

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def offline(self) -> bool:
        """ssh itself failed (unreachable, refused, no key) or the run timed out."""
        return self.remote and self.returncode in (SSH_FAILED, 124)

    @property
    def why(self) -> str:
        """The last line of stderr, which for ssh failures says what went wrong."""
        lines = [ln for ln in self.stderr.splitlines() if ln.strip() and "xauth" not in ln]
        return lines[-1].strip() if lines else f"exit {self.returncode}"


def ssh_options() -> list[str]:
    return [*SSH_OPTIONS, *[os.path.expanduser(w) for w in shlex.split(os.environ.get(ENV_SSH_OPTIONS, ""))]]


def argv(host: Host, cmd: Sequence[str], local: str | None = None, ssh: str = "ssh") -> list[str]:
    """The argv that runs ``cmd`` on ``host``; directly when it is ``local``."""
    if host.name == local:
        return list(cmd)
    return [ssh, *ssh_options(), host.destination, "--", shlex.join(cmd)]


def run_one(host: Host, cmd: Sequence[str], local: str | None = None, timeout: float = 120,
            input: str | None = None) -> Result:  # fmt: skip
    remote = host.name != local
    try:
        p = subprocess.run(argv(host, cmd, local), capture_output=True, text=True, timeout=timeout, check=False,
                           input=input, stdin=None if input is not None else subprocess.DEVNULL)  # fmt: skip
    except subprocess.TimeoutExpired:
        return Result(host, 124, "", f"timed out after {timeout:g}s", remote)
    except OSError as e:
        return Result(host, 127, "", str(e), remote)
    return Result(host, p.returncode, p.stdout, p.stderr, remote)


def runner(host: Host, local: str | None = None, timeout: float = 120) -> Callable[[Sequence[str]], Result]:
    """A function running an argv on ``host`` (for dee.systemd.Systemctl)."""
    return lambda cmd: run_one(host, cmd, local, timeout)


def run(hosts: Sequence[Host], cmd: Sequence[str], local: str | None = None, timeout: float = 120,
        jobs: int = 8, input: str | None = None) -> list[Result]:  # fmt: skip
    return each(hosts, lambda h: run_one(h, cmd, local, timeout, input), jobs)


def each[T](hosts: Sequence[Host], fn: Callable[[Host], T], jobs: int = 8) -> list[T]:
    """``fn(host)`` for every host, in parallel, results in order."""
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(hosts)))) as pool:
        return list(pool.map(fn, hosts))

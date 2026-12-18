"""Child processes the daemon runs (web service instances), each with its own log file.

A job is named like ``web/maggie/xero``.  Its output goes to
``$XDG_STATE_HOME/dee/logs/<name with / as .>.log`` (``dee logs web maggie xero``).
Children run in their own session, so a signal to the daemon's terminal
doesn't reach them, and are stopped (TERM, then KILL) when the daemon stops.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from dee import paths

log = logging.getLogger(__name__)
LOG_MAX = 4 * 1024 * 1024  # a log file this big is rotated (to .1) when its job starts


@dataclass
class Launch:
    name: str  # job name, e.g. web/maggie/xero
    argv: list[str]
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    description: str = ""


class RunnerError(Exception):
    pass


def log_file(name: str) -> Path:
    return paths.log_dir() / (name.replace("/", ".") + ".log")


@dataclass
class Job:
    launch: Launch
    proc: subprocess.Popen
    started: float = field(default_factory=time.time)


class Procs:
    """The daemon's children, by job name.  Safe to use from any thread."""

    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def is_active(self, name: str) -> bool:
        with self.lock:
            job = self.jobs.get(name)
            return job is not None and job.proc.poll() is None

    def start(self, launch: Launch) -> None:
        with self.lock:
            job = self.jobs.get(launch.name)
            if job and job.proc.poll() is None:
                log.debug("%s is already running", launch.name)
                return
            path = log_file(launch.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size > LOG_MAX:
                    path.replace(path.with_suffix(".log.1"))
            except OSError:
                pass
            with path.open("ab") as out:
                out.write(f"---- {time.strftime('%Y-%m-%d %H:%M:%S')} starting {launch.description or launch.name}: "
                          f"{' '.join(launch.argv)}\n".encode())  # fmt: skip
                out.flush()
                log.debug("running %s in %s with env %s, output to %s", launch.argv, launch.cwd, launch.env, path)
                try:
                    proc = subprocess.Popen(launch.argv, cwd=launch.cwd, env={**os.environ, **launch.env},
                                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                            start_new_session=True)  # fmt: skip
                except OSError as e:
                    log.error("cannot start %s for %s: %s", launch.argv[0], launch.name, e)
                    raise RunnerError(f"cannot start {launch.argv[0]}: {e}") from e
            self.jobs[launch.name] = Job(launch, proc)
            log.info("started %s (pid %d)", launch.name, proc.pid)

    def stop(self, name: str, grace: float = 5.0) -> bool:
        """Stop a job (TERM to its process group, KILL after ``grace``).  True if it was running."""
        with self.lock:
            job = self.jobs.pop(name, None)
        if job is None or job.proc.poll() is not None:
            return False
        _terminate(job.proc, grace)
        log.info("stopped %s", name)
        return True

    def stop_all(self, grace: float = 5.0) -> None:
        with self.lock:
            jobs, self.jobs = self.jobs, {}
        live = [j for j in jobs.values() if j.proc.poll() is None]
        for j in live:
            _signal(j.proc, signal.SIGTERM)
        deadline = time.monotonic() + grace
        for j in live:
            try:
                j.proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _signal(j.proc, signal.SIGKILL)
                j.proc.wait()

    def status(self) -> dict[str, dict]:
        with self.lock:
            return {n: {"pid": j.proc.pid, "running": j.proc.poll() is None, "exit": j.proc.returncode,
                        "since": j.started} for n, j in self.jobs.items()}  # fmt: skip


def _signal(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _terminate(proc: subprocess.Popen, grace: float) -> None:
    _signal(proc, signal.SIGTERM)
    try:
        proc.wait(grace)
    except subprocess.TimeoutExpired:
        log.warning("pid %d ignored SIGTERM; killing it", proc.pid)
        _signal(proc, signal.SIGKILL)
        proc.wait()

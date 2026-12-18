"""How ``dee`` talks to the daemon: one JSON request per connection on its Unix socket.

A request is one line, ``{"op": "tun.start", ...args}``; the answer is one
line, ``{"ok": true, "result": ...}`` or ``{"ok": false, "error": "..."}``.
The daemon only answers its own uid.

:func:`call` starts the daemon if it isn't running: through systemd when
``dee install`` (or ``dee sync``) wrote its units here, else as a detached
``dee run daemon``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from dee import paths

log = logging.getLogger(__name__)
START_WAIT = 15.0


class DaemonError(Exception):
    pass


class NotRunning(DaemonError):
    pass


def _request(path: Path, req: dict, timeout: float) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(path))
        s.sendall(json.dumps(req).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise DaemonError("the daemon closed the connection without answering (see: dee logs daemon)")
    return json.loads(buf)


def call(op: str, *, autostart: bool = True, timeout: float = 120.0, config: Path | None = None,
         host: str | None = None, **args):  # fmt: skip
    """Ask the daemon to do ``op``; its result, or DaemonError."""
    path = paths.control_socket()
    req = {"op": op, **args}
    try:
        resp = _request(path, req, timeout)
    except (FileNotFoundError, ConnectionRefusedError):
        if not autostart:
            raise NotRunning(f"the dee daemon is not running (no {path}); start it with: dee start daemon") from None
        start_daemon(config, host)
        resp = _request(path, req, timeout)
    except TimeoutError:
        raise DaemonError(f"the daemon did not answer {op} within {timeout:g}s") from None
    except OSError as e:
        raise DaemonError(f"{path}: {e}") from None
    if not resp.get("ok"):
        raise DaemonError(resp.get("error") or "the daemon failed (see: dee logs daemon)")
    return resp.get("result")


def running() -> bool:
    try:
        return _request(paths.control_socket(), {"op": "ping"}, 5).get("ok", False)
    except (OSError, ValueError):
        return False


def systemd_units_installed() -> bool:
    from dee.systemd import unit_dir

    return (unit_dir() / "dee.socket").exists() and shutil.which("systemctl") is not None


def dee_argv() -> list[str]:
    from dee.sync import dee_argv as argv

    return argv()


def start_daemon(config: Path | None = None, host: str | None = None) -> str:
    """Start the daemon and wait for its socket.  Returns how it was started."""
    how = ""
    if systemd_units_installed() and not os.environ.get("DEE_SOCKET"):
        r = subprocess.run(["systemctl", "--user", "start", "dee.socket", "dee.service"], capture_output=True,
                           text=True, check=False, stdin=subprocess.DEVNULL)  # fmt: skip
        if r.returncode == 0:
            how = "systemd"
        else:
            log.warning("systemctl --user start dee.service: %s", (r.stderr or r.stdout).strip())
    if not how:
        argv = dee_argv()
        if config:
            argv += ["--config", str(config)]
        if host:
            argv += ["--host", host]
        argv += ["-l", "info", "run", "daemon"]
        paths.log_dir().mkdir(parents=True, exist_ok=True)
        with open(paths.log_dir() / "daemon.log", "ab") as out:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True, close_fds=True)  # fmt: skip
        how = "process"
        log.info("started the daemon: %s", " ".join(argv))
    deadline = time.monotonic() + START_WAIT
    while time.monotonic() < deadline:
        if running():
            return how
        time.sleep(0.1)
    where = "journalctl --user -u dee.service" if how == "systemd" else str(paths.log_dir() / "daemon.log")
    raise DaemonError(f"the daemon did not start within {START_WAIT:g}s; see {where}")


def stop_daemon() -> bool:
    """Ask the daemon to exit.  False if it wasn't running."""
    if systemd_units_installed() and not os.environ.get("DEE_SOCKET"):
        r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "dee.service"], check=False)
        if r.returncode == 0:
            # (systemctl warns that dee.socket can start it again: that is the point)
            subprocess.run(["systemctl", "--user", "stop", "dee.service"], check=False, capture_output=True)
            return True
    try:
        call("shutdown", autostart=False)
    except NotRunning:
        return False
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and running():
        time.sleep(0.1)
    return True


if __name__ == "__main__":  # pragma: no cover - debugging aid
    print(json.dumps(call(sys.argv[1], autostart=False), indent=2))

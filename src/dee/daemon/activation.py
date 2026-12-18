"""systemd socket activation and readiness, without libsystemd.

``dee.socket`` hands the daemon its control socket (FileDescriptorName=control)
and ``dee-web.socket`` the web front door: front.sock and the loopback port
(FileDescriptorName=web).  Either one starts ``dee.service`` on first use.
"""

from __future__ import annotations

import logging
import os
import socket

log = logging.getLogger(__name__)
SD_LISTEN_FDS_START = 3


def listen_fds() -> dict[str, list[socket.socket]]:
    """The listening sockets systemd passed us, by FileDescriptorName, and forget them in the environment."""
    try:
        mine = int(os.environ.get("LISTEN_PID", "")) == os.getpid()
        count = int(os.environ.get("LISTEN_FDS", "0")) if mine else 0
    except ValueError:
        count = 0
    names = os.environ.get("LISTEN_FDNAMES", "").split(":") if count else []
    for var in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(var, None)  # children (instances) must not think they're activated
    out: dict[str, list[socket.socket]] = {}
    for i, fd in enumerate(range(SD_LISTEN_FDS_START, SD_LISTEN_FDS_START + count)):
        os.set_inheritable(fd, False)
        name = names[i] if i < len(names) and names[i] else "unknown"
        out.setdefault(name, []).append(socket.socket(fileno=fd))
    if out:
        log.debug("sockets from systemd: %s", {n: [s.getsockname() for s in v] for n, v in out.items()})
    return out


def notify(state: str) -> bool:
    """sd_notify: tell systemd our state (READY=1, STOPPING=1, STATUS=...), if it is listening."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(state.encode(), addr)
    except OSError as e:
        log.warning("sd_notify %r: %s", state, e)
        return False
    return True

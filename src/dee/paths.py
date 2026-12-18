"""Where dee keeps things on a host.

- runtime (sockets, per boot): ``$XDG_RUNTIME_DIR/dee`` (``/run/user/UID/dee``)
  - ``dee.sock``: the daemon's control socket (``dee`` talks to the daemon here)
  - ``tun/``: the tunnels' private ssh control sockets and the attempt gate
  - ``web/front.sock``: the web front door; ``web/hosts/HOST.sock``: other
    hosts' front doors, forwarded over ssh; ``web/SERVICE/NAME.sock``: instances
- state (kept): ``$XDG_STATE_HOME/dee`` (``~/.local/state/dee``)
  - ``units.json``: what ``dee sync`` manages; ``logs/``: the daemon's jobs' output
  - ``web/instances/SERVICE/NAME.json``: web instances registered with ``dee start web``
"""

from __future__ import annotations

import os
from pathlib import Path


def runtime_root() -> Path:
    """The per-user runtime dir, ``$XDG_RUNTIME_DIR`` or ``/run/user/<uid>``."""
    val = os.environ.get("XDG_RUNTIME_DIR")
    return Path(val) if val else Path(f"/run/user/{os.getuid()}")


def runtime_dir() -> Path:
    return runtime_root() / "dee"


def control_socket() -> Path:
    """$DEE_SOCKET, else $XDG_RUNTIME_DIR/dee/dee.sock."""
    if p := os.environ.get("DEE_SOCKET"):
        return Path(p)
    return runtime_dir() / "dee.sock"


def state_dir() -> Path:
    """$DEE_STATE_DIR, else $XDG_STATE_HOME/dee (~/.local/state/dee)."""
    if p := os.environ.get("DEE_STATE_DIR"):
        return Path(p)
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "dee"


def log_dir() -> Path:
    return state_dir() / "logs"


def private_dir(path: Path) -> Path:
    """Make ``path`` (and parents) and make it mode 0700."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path

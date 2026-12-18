"""Reaching other hosts' front doors: one ssh-forwarded Unix socket per peer.

``$XDG_RUNTIME_DIR/dee/web/hosts/<host>.sock`` here is forwarded to the peer's
``front.sock``, so every service and instance on that host rides one
connection.  The forward is a tunnel link, ``web.<host>``, kept up by the
daemon like any ``[tunnels]`` link.  Before each connection it runs
``dee start web --print-socket`` on the peer: that starts the peer's daemon
(and front door) if need be, and says where its front socket is.
"""

from __future__ import annotations

import logging
import shlex
import socket
import subprocess
from dataclasses import replace

from dee.config import Host
from dee.paths import runtime_root
from dee.select import Selector
from dee.tun import ssh
from dee.tun.config import Link, Settings, Tunnel
from dee.web.config import Peer, WebConfig

log = logging.getLogger(__name__)

TUNNEL = "web"
SOCKET_SUFFIX = "/dee/web/front.sock"


def link_name(host: str) -> str:
    return f"{TUNNEL}.{host}"


def default_remote_socket() -> str:
    """Where a peer's front socket is assumed to be when it doesn't say: the same path as here."""
    return f"{runtime_root()}{SOCKET_SUFFIX}"


def link(cfg: WebConfig, here: Host, peer: Peer, remote: str | None = None) -> Link:
    """The tunnel link that forwards ``peer``'s front door to hosts/<peer>.sock here."""
    t = Tunnel(TUNNEL, Selector.parse("*"), Selector.parse(peer.name), keep="manual",
               description=f"web front door of {peer.name}", reclaim=False,
               ssh_options=["-o", "StreamLocalBindMask=0177", *peer.ssh_options])  # fmt: skip
    dst = Host(peer.name, ssh=peer.ssh)
    spec = f"{cfg.host_socket(peer.name)}:{remote or default_remote_socket()}"
    return Link(t, here, dst, [("local", spec)], {"from": here.name, "to": peer.name})


def ensure_remote_argv(settings: Settings, peer: Peer) -> list[str]:
    """Ask the peer to start its front door if needed, and where its socket is."""
    return ssh.base_argv(settings, peer.ssh_options) + [peer.ssh, f"{peer.dee} start web --print-socket"]


def parse_front_socket(output: str) -> str | None:
    """The path printed by the peer's ``dee start web --print-socket``."""
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("/") and line.endswith(SOCKET_SUFFIX):
            return line
    return None


def prepare(peer: Peer):
    """A :class:`dee.tun.supervise.Supervisor` ``prepare``: start the peer's front door, point the forward at it."""

    def run(settings: Settings, lk: Link) -> Link:
        argv = ensure_remote_argv(settings, peer)
        log.debug("running %s", shlex.join(argv))
        try:
            r = subprocess.run(argv, timeout=90, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               env=ssh.env())  # fmt: skip
        except subprocess.TimeoutExpired:
            log.warning("timed out starting the front door on %s", peer.name)
            return lk
        remote = parse_front_socket(r.stdout)
        if r.returncode != 0 or remote is None:
            err = [ln for ln in r.stderr.splitlines() if ln.strip() and not ln.startswith("Authenticated to")]
            log.warning("%s did not report its front socket (exit %d%s); assuming %s", peer.name, r.returncode,
                        f": {err[-1]}" if err else "", lk.forwards[0][1].split(":", 1)[1])  # fmt: skip
            return lk
        local = lk.forwards[0][1].split(":", 1)[0]
        return replace(lk, forwards=[("local", f"{local}:{remote}")])

    return run


def remote_answers(cfg: WebConfig, host: str, timeout: float = 5.0) -> bool:
    """Whether HOST's front door answers through the tunnel, not just its local end.

    ssh accepts on the forwarded socket even when nothing listens at the far
    end; it then drops each connection without a byte.
    """
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(cfg.host_socket(host)))
            s.sendall(f"GET /ping HTTP/1.1\r\nHost: {host}.{cfg.domain}\r\nConnection: close\r\n\r\n".encode())
            return s.recv(5) == b"HTTP/"
    except OSError:
        return False

"""The daemon's tunnels: one :class:`~dee.tun.supervise.Supervisor` thread per link.

Which links run:

- ``keep = "always"``: from the daemon's start;
- ``keep = "session"``: while the graphical session (graphical-session.target) is up;
- ``keep = "manual"``: between ``dee start tun`` and ``dee stop tun``;
- ``web.HOST``: links to other hosts' web front doors, opened on demand by the front door.

A link stopped with ``dee stop tun`` stays stopped until ``dee start tun``
or the daemon restarts, whatever its keep.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from dee.config import ConfigError, Host, Manifest
from dee.daemon.procs import log_file
from dee.tun.config import Link, Settings
from dee.tun.supervise import Supervisor
from dee.web import instances, peers
from dee.web.config import Peer

log = logging.getLogger(__name__)
PEER_WAIT = 45.0  # seconds to wait for a peer's forwarded socket


class Tunnels:
    def __init__(self, manifest: Callable[[], Manifest], host: Callable[[], Host], *, time_scale: float = 1.0):
        self.manifest = manifest
        self.host = host
        self.scale = time_scale
        self.sups: dict[str, Supervisor] = {}
        self.held: set[str] = set()  # stopped with `dee stop tun`
        self.manual: set[str] = set()  # started with `dee start tun`: kept whatever the session
        self.session = False
        self.lock = threading.RLock()

    # ---- configured links ------------------------------------------------------

    def links(self) -> list[Link]:
        return self.manifest().tun.links(self.host())

    def _resolver(self, name: str):
        def resolve() -> tuple[Settings, Link] | None:
            m = self.manifest()
            try:
                return m.tun.settings, m.tun.link(name, self.host())
            except KeyError:
                return None

        return resolve

    def wanted(self, lk: Link) -> bool:
        return lk.keep == "always" or (lk.keep == "session" and self.session)

    def _spawn(self, name: str, resolve, prepare=None) -> Supervisor:
        sup = Supervisor(name, resolve, spec=lambda: self.manifest().tun, prepare=prepare, time_scale=self.scale,
                         log_file=log_file(f"tun/{name}"))  # fmt: skip
        self.sups[name] = sup
        sup.start()
        log.info("started link %s", name)
        return sup

    def reconcile(self, changed: bool = False) -> None:
        """Start the links that should run and stop those that shouldn't; ``changed``: the manifest changed."""
        with self.lock:
            links = {lk.name: lk for lk in self.links()}
            for name, sup in list(self.sups.items()):
                if not sup.alive:
                    if sup.stopping or sup.state.get("state") == "stopped":
                        del self.sups[name]
                    continue
                if name.startswith(f"{peers.TUNNEL}."):
                    if name.removeprefix(f"{peers.TUNNEL}.") not in self.manifest_peers():
                        self._stop(name, "no longer a [web] peer")
                    continue
                lk = links.get(name)
                if lk is None:
                    self._stop(name, "no longer configured")
                elif lk.keep == "session" and not self.session and name not in self.manual:
                    self._stop(name, "the graphical session ended")
                elif changed:
                    sup.reload()
            for name, lk in links.items():
                if name not in self.sups and name not in self.held and self.wanted(lk):
                    self._spawn(name, self._resolver(name))

    def manifest_peers(self) -> set[str]:
        m = self.manifest()
        return set(m.web.view(m, self.host()).hosts) if m.web.runs_on(self.host()) else set()

    def _stop(self, name: str, why: str) -> None:
        sup = self.sups.pop(name, None)
        if sup:
            log.info("stopping link %s: %s", name, why)
            sup.stop()

    def set_session(self, active: bool) -> None:
        if active != self.session:
            log.info("graphical session %s", "started" if active else "ended")
            self.session = active
            self.reconcile()

    # ---- commands ---------------------------------------------------------------

    def select(self, names: list[str]) -> list[str]:
        """Link names for TUNNEL, TUNNEL.HOST or web.HOST (a running peer link)."""
        m = self.manifest()
        out = []
        for n in names:
            if n.startswith(f"{peers.TUNNEL}.") and n not in {lk.name for lk in self.links()}:
                if n.removeprefix(f"{peers.TUNNEL}.") not in self.manifest_peers():
                    raise ConfigError(f"{n}: {n.removeprefix(peers.TUNNEL + '.')} is not a [web] peer of this host")
                out.append(n)
                continue
            out += [lk.name for lk in m.tun.select([n], self.host()) if lk.name not in out]
        return out

    def start(self, names: list[str]) -> list[str]:
        """Start links (or make running ones retry now).  Returns what happened, one line each."""
        out = []
        with self.lock:
            for name in self.select(names):
                self.held.discard(name)
                sup = self.sups.get(name)
                if sup and sup.alive:
                    sup.kick()
                    out.append(f"{name}: running; asked it to retry now")
                    continue
                if name.startswith(f"{peers.TUNNEL}."):
                    host = name.removeprefix(f"{peers.TUNNEL}.")
                    self._spawn_peer(self._peer(host))
                else:
                    self.manual.add(name)
                    self._spawn(name, self._resolver(name))
                out.append(f"{name}: started")
        return out

    def stop(self, names: list[str] | None) -> list[str]:
        """Stop links (all, with None); they stay stopped until started again."""
        out = []
        with self.lock:
            todo = list(self.sups) if names is None else self.select(names)
            for name in todo:
                self.held.add(name)
                self.manual.discard(name)
                if name in self.sups:
                    self._stop(name, "asked to")
                    out.append(f"{name}: stopped")
                else:
                    out.append(f"{name}: was not running")
        return out

    def stop_all(self) -> None:
        with self.lock:
            sups, self.sups = list(self.sups.values()), {}
        for s in sups:
            s.stop()
        for s in sups:
            s.stop(wait=5)

    # ---- web peers (dee.web.proxy.Tunnels) -------------------------------------

    def _peer(self, host: str) -> Peer:
        m = self.manifest()
        peer = m.web.view(m, self.host()).hosts.get(host)
        if peer is None:
            raise RuntimeError(f"{host} is not a [web] peer of {self.host().name}")
        return peer

    def _spawn_peer(self, peer: Peer) -> Supervisor:
        m = self.manifest()
        here = self.host()

        def resolve():
            mm = self.manifest()
            view = mm.web.view(mm, self.host())
            p = view.hosts.get(peer.name)
            return None if p is None else (mm.tun.settings, peers.link(view, here, p))

        view = m.web.view(m, here)
        view.hosts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self._spawn(peers.link_name(peer.name), resolve, peers.prepare(peer))

    def peer_running(self, host: str) -> bool:
        sup = self.sups.get(peers.link_name(host))
        return bool(sup and sup.alive)

    def open_peer(self, peer: Peer, restart: bool = False) -> None:
        name = peers.link_name(peer.name)
        with self.lock:
            self.held.discard(name)
            sup = self.sups.get(name)
            if sup and (restart or not sup.alive):
                self._stop(name, "restarting")
                sup.stop(wait=5)
                sup = None
            if sup is None:
                sup = self._spawn_peer(peer)
            elif sup.state.get("state") == "backoff":
                sup.kick()
        m = self.manifest()
        path = str(m.web.view(m, self.host()).host_socket(peer.name))
        deadline = time.monotonic() + PEER_WAIT * self.scale
        while time.monotonic() < deadline:
            if sup.state.get("state") == "up" and instances.probe(("unix", path)):
                return
            if not sup.alive:
                break
            time.sleep(0.2)
        raise RuntimeError(f"did not come up ({sup.describe()})")

    # ---- reporting ---------------------------------------------------------------

    def status(self) -> list[dict]:
        rows = {}
        for lk in self.links():
            rows[lk.name] = {"link": lk.name, "to": lk.dst.name, "keep": lk.keep, "forwards": lk.forward_args(),
                             "running": False, "state": "held" if lk.name in self.held else "down",
                             "configured": True}  # fmt: skip
        with self.lock:
            sups = dict(self.sups)
        for name, sup in sups.items():
            row = rows.setdefault(name, {"link": name, "to": name.split(".", 1)[1], "keep": "on demand",
                                         "forwards": [], "configured": False})  # fmt: skip
            row.update(running=sup.alive, state=sup.describe(), detail=sup.state)
            if sup.live:
                row["forwards"] = sup.live[1].forward_args()
        return list(rows.values())

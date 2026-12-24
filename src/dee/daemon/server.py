"""``dee run daemon``: the one long-running dee process of an account.

It keeps this host's tunnel links up (:mod:`dee.daemon.tunnels`), serves the
web front door (:mod:`dee.web.proxy`) and runs the web service instances
(:mod:`dee.daemon.procs`), and answers ``dee`` on its control socket
(:mod:`dee.daemon.client` describes the protocol).

It rereads the manifest when it or the hosts file changes (and on SIGHUP), applying
tunnel changes live where it can.  Under systemd it is ``dee.service``,
started by ``dee.socket`` (the control socket) or ``dee-web.socket`` (the
front door) on first use, and by dee-always.target where links are kept
always.  Elsewhere ``dee`` starts it in the background when needed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

from dee import __version__, paths
from dee import config as config_mod
from dee.config import ConfigError, Host, Manifest
from dee.daemon import activation
from dee.daemon.procs import Procs, RunnerError
from dee.daemon.tunnels import Tunnels
from dee.web import instances
from dee.web.config import WebConfig
from dee.web.names import DEFAULT_INSTANCE, NameError_, url_for
from dee.web.peercred import unix_peer_uid

log = logging.getLogger(__name__)
CONFIG_POLL = 2.0  # seconds between checks of the files' mtimes
SESSION_POLL = 10.0  # seconds between checks of graphical-session.target
SESSION_TARGET = "graphical-session.target"


def _signature(*files: Path) -> tuple | None:
    """What changes if any of the files does; None if one is missing."""
    try:
        return tuple((st.st_mtime_ns, st.st_size, st.st_ino) for st in (p.stat() for p in files))
    except OSError:
        return None


def session_active() -> bool:
    if not shutil.which("systemctl"):
        return False
    r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", SESSION_TARGET], check=False,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    return r.returncode == 0


class Daemon:
    def __init__(self, cfg_path: Path, host_name: str | None = None, *, time_scale: float = 1.0,
                 watch_session: bool = True):  # fmt: skip
        self.cfg_path = cfg_path
        self.host_name = host_name
        self.manifest: Manifest = config_mod.load(cfg_path)
        self.signature = _signature(self.manifest.path, self.manifest.hosts_path)
        self.started = time.time()
        self.procs = Procs()
        self.tunnels = Tunnels(lambda: self.manifest, lambda: self.host, time_scale=time_scale)
        self.watch_session = watch_session
        self.proxy = None
        self.web_error = ""
        self.stopping: asyncio.Event | None = None
        self.control_server: asyncio.base_events.Server | None = None
        self.own_control = False

    @property
    def host(self) -> Host:
        return self.manifest.host(self.host_name)

    def web(self) -> WebConfig:
        return self.manifest.web.view(self.manifest, self.host)

    # ---- config ------------------------------------------------------------------

    def reload(self, force: bool = False) -> bool:
        """Reread the manifest if it changed (or ``force``).  A broken manifest is logged and the old one kept."""
        sig = _signature(self.manifest.path, self.manifest.hosts_path)
        if sig == self.signature and not force:
            return False
        self.signature = sig
        if sig is None:
            log.warning("%s or %s is gone; keeping what is in use", self.manifest.path, self.manifest.hosts_path)
            return False
        try:
            new = config_mod.load(self.cfg_path)
        except ConfigError as e:
            log.error("not reloading: %s (keeping the manifest in use)", e)
            return False
        self.manifest = new
        log.info("reloaded %s", new.path)
        if self.proxy:
            try:
                self.proxy.set_config(self.web())
            except ConfigError as e:
                log.error("web: %s", e)
        self.tunnels.reconcile(changed=True)
        return True

    # ---- listening ---------------------------------------------------------------

    async def listen_control(self, sockets: list[socket.socket]) -> None:
        if sockets:
            self.control_server = await asyncio.start_unix_server(self.handle, sock=sockets[0],
                                                                  **_keep_path())  # fmt: skip
            log.info("control socket %s (from systemd)", sockets[0].getsockname())
            return
        path = paths.control_socket()
        paths.private_dir(path.parent)
        if path.exists():
            if instances.probe(("unix", str(path))):
                raise RuntimeError(f"a dee daemon is already listening on {path}")
            path.unlink()
        old = os.umask(0o177)
        try:
            self.control_server = await asyncio.start_unix_server(self.handle, path=str(path))
        finally:
            os.umask(old)
        self.own_control = True
        log.info("control socket %s", path)

    async def start_web(self, sockets: list[socket.socket]) -> None:
        from dee.web.proxy import Proxy

        try:
            cfg = self.web()
        except ConfigError as e:
            self.web_error = str(e)
            log.error("web: %s", e)
            return
        if not cfg.enabled and not sockets:
            log.info("no web front door on %s ([web] on doesn't select it)", self.host.name)
            return
        self.proxy = Proxy(cfg, self.procs, self.tunnels)
        try:
            await self.proxy.start(sockets or None)
        except (RuntimeError, OSError) as e:
            self.web_error = str(e)
            log.error("web front door: %s", e)

    # ---- running -----------------------------------------------------------------

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        self.stopping = asyncio.Event()
        fds = activation.listen_fds()
        await self.listen_control(fds.get("control", []))
        await self.start_web(fds.get("web", []))
        with contextlib.suppress(ValueError, RuntimeError):  # only in the main thread (not in tests)
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, self.stopping.set)
            loop.add_signal_handler(signal.SIGHUP, lambda: self.reload(force=True))
        if self.watch_session:
            self.tunnels.session = await asyncio.to_thread(session_active)
        self.tunnels.reconcile()
        activation.notify(f"READY=1\nSTATUS=serving {self.host.name}")
        log.info("dee %s daemon for %s (pid %d), manifest %s", __version__, self.host.name, os.getpid(),
                 self.manifest.path)  # fmt: skip
        tasks = [asyncio.create_task(self._watch_config())]
        if self.watch_session:
            tasks.append(asyncio.create_task(self._watch_session()))
        try:
            await self.stopping.wait()
        finally:
            log.info("stopping")
            activation.notify("STOPPING=1")
            for t in tasks:
                t.cancel()
            await self.shutdown()

    async def _watch_config(self) -> None:
        while True:
            await asyncio.sleep(CONFIG_POLL)
            try:
                self.reload()
                self.tunnels.reconcile()  # also notices links whose thread ended
            except Exception:
                log.exception("reloading")

    async def _watch_session(self) -> None:
        while True:
            await asyncio.sleep(SESSION_POLL)
            with contextlib.suppress(Exception):
                self.tunnels.set_session(await asyncio.to_thread(session_active))

    async def shutdown(self) -> None:
        if self.control_server:
            self.control_server.close()
        if self.proxy:
            await self.proxy.close()
        await asyncio.to_thread(self.tunnels.stop_all)
        await asyncio.to_thread(self.procs.stop_all)
        if self.own_control:
            paths.control_socket().unlink(missing_ok=True)
        log.info("stopped")

    # ---- control requests ----------------------------------------------------------

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info("socket")
            uid = unix_peer_uid(sock) if sock is not None else None
            if uid != os.getuid():
                log.warning("refusing a control connection from uid %s", uid)
                return
            line = await asyncio.wait_for(reader.readline(), 30)
            try:
                req = json.loads(line)
                op = req.pop("op")
            except (ValueError, KeyError, TypeError, AttributeError):
                resp = {"ok": False, "error": "bad request"}
            else:
                resp = await self.dispatch(op, req)
            writer.write(json.dumps(resp).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, TimeoutError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def dispatch(self, op: str, args: dict) -> dict:
        fn = OPS.get(op)
        if fn is None:
            return {"ok": False, "error": f"unknown request {op!r} (is the daemon older than this dee? "
                                          "restart it: dee restart daemon)"}  # fmt: skip
        log.debug("request %s %s", op, args)
        try:
            result = await fn(self, **args)
        except (ConfigError, NameError_, RuntimeError, RunnerError, instances.StartError, KeyError) as e:
            return {"ok": False, "error": str(e)}
        except TypeError as e:
            return {"ok": False, "error": f"bad request {op}: {e}"}
        except Exception as e:
            log.exception("request %s failed", op)
            return {"ok": False, "error": f"{op}: {e!r} (see: dee logs daemon)"}
        return {"ok": True, "result": result}


# ---- operations -------------------------------------------------------------------------


async def op_ping(d: Daemon) -> dict:
    return {"version": __version__, "pid": os.getpid(), "host": d.host.name, "config": str(d.manifest.path),
            "started": d.started}  # fmt: skip


async def op_status(d: Daemon) -> dict:
    web: dict = {"enabled": False}
    if d.proxy or d.web_error:
        web = {"enabled": True, "error": d.web_error, "front": None, "port": 0}
    if d.proxy:
        p = d.proxy
        st = await asyncio.to_thread(p.status, p.port, None, True)
        web.update(front=str(p.cfg.front_socket), port=p.port, listening=bool(p.servers), activated=p.activated,
                   instances=st["instances"], hosts=st["hosts"])  # fmt: skip
    return {**(await op_ping(d)), "session": d.tunnels.session, "tunnels": d.tunnels.status(), "web": web,
            "jobs": d.procs.status()}  # fmt: skip


async def op_reload(d: Daemon) -> bool:
    return d.reload(force=True)


async def op_shutdown(d: Daemon) -> bool:
    asyncio.get_running_loop().call_later(0.1, d.stopping.set)
    return True


async def op_tun_start(d: Daemon, names: list[str] | None = None) -> list[str]:
    if not names:
        names = [lk.name for lk in d.tunnels.links() if d.tunnels.wanted(lk)]
        if not names:
            raise RuntimeError("nothing to start: name a tunnel or link (see: dee list tun)")
    return await asyncio.to_thread(d.tunnels.start, names)


async def op_tun_stop(d: Daemon, names: list[str] | None = None) -> list[str]:
    return await asyncio.to_thread(d.tunnels.stop, names or None)


async def op_tun_restart(d: Daemon, names: list[str]) -> list[str]:
    await asyncio.to_thread(d.tunnels.stop, names)
    return await asyncio.to_thread(d.tunnels.start, names)


def _need_web(d: Daemon):
    if d.proxy is None:
        why = d.web_error or f"[web] on doesn't select {d.host.name}"
        raise RuntimeError(f"no web front door here: {why}")
    return d.proxy


async def op_web_ensure(d: Daemon) -> dict:
    p = _need_web(d)
    if not p.servers:
        raise RuntimeError(f"the web front door is not listening: {d.web_error}")
    return {"front": str(p.cfg.front_socket), "port": p.port}


async def op_web_start(d: Daemon, service: str, name: str, dir: str | None = None, start: bool = True) -> dict:
    p = _need_web(d)
    cfg = p.cfg
    svc = cfg.service(service)
    inst = instances.get(cfg, service, name)
    if svc.managed:
        if inst and dir and inst.dir != dir:
            raise RuntimeError(f"instance {name!r} of {service} already serves {inst.dir}; choose another --name")
        if inst is None:
            inst = instances.Instance(service, name, dir, time.time())
            instances.save(cfg, inst)
            log.info("registered %s %s for %s", service, name, dir)
        if start:
            await asyncio.to_thread(instances.start, cfg, inst, d.procs)
    up = await asyncio.to_thread(instances.is_up, cfg, service, name)
    return {"url": url_for(cfg.hostname, service, name, cfg.domain, p.port or cfg.port), "up": up,
            "managed": svc.managed, "connect": svc.connect}  # fmt: skip


async def op_web_stop(d: Daemon, service: str, name: str = DEFAULT_INSTANCE, forget: bool = False) -> dict:
    p = _need_web(d)
    cfg = p.cfg
    svc = cfg.services.get(service)
    if svc and not svc.managed:
        raise RuntimeError(f"{service} is started outside dee (connect = {svc.connect!r}); stop it there")
    known = instances.get(cfg, service, name) is not None
    stopped = await asyncio.to_thread(instances.stop, cfg, service, name, d.procs)
    if not known and not stopped:
        raise RuntimeError(f"no instance {name!r} of {service}")
    forgot = forget and instances.forget(cfg, service, name)
    return {"stopped": stopped, "forgot": forgot, "declared": instances.is_declared(cfg, service, name)}


OPS = {
    "ping": op_ping,
    "status": op_status,
    "reload": op_reload,
    "shutdown": op_shutdown,
    "tun.start": op_tun_start,
    "tun.stop": op_tun_stop,
    "tun.restart": op_tun_restart,
    "web.ensure": op_web_ensure,
    "web.start": op_web_start,
    "web.stop": op_web_stop,
}


def _keep_path() -> dict:
    """asyncio unlinks a Unix server's path on close since Python 3.13; systemd's must stay."""
    import sys

    return {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}


def run(cfg_path: Path, host_name: str | None = None) -> None:
    asyncio.run(Daemon(cfg_path, host_name).run())

"""Keep one ssh tunnel (a link) up, retrying slowly.

After a failure the wait starts at ``backoff_min`` and doubles up to
``backoff_max``; a connection that stayed up ``stable_after`` seconds resets
it.  Besides that, every connection attempt on this host (all links, and
the reclaim connections) passes one gate that spaces them at least
``attempt_gap`` seconds apart.  Neither can go below 5 seconds.

The daemon runs each :class:`Supervisor` in a thread and drives it with
:meth:`~Supervisor.stop`, :meth:`~Supervisor.kick` (retry now, still through
the gate) and :meth:`~Supervisor.reload` (the manifest changed).
``dee run tun LINK`` runs one in the foreground, driven by signals.

The ssh runs as the master of a private control socket, so a reload that
only adds or removes forwards applies them to the live connection (``ssh -O
forward`` / ``-O cancel``) and the link's other connections carry on.  Any
other change, or a forward the master refuses, reconnects at once (through
the gate, without backoff).
"""

from __future__ import annotations

import fcntl
import logging
import os
import random
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dee import paths
from dee.config import ConfigError
from dee.tun import ssh
from dee.tun.config import FLOOR, Link, Settings, TunSpec

log = logging.getLogger(__name__)

_REMOTE_FAIL = re.compile(r"remote port forwarding failed for listen port (\d+)")
_LOCAL_FAIL = re.compile(r"(?:bind \[?[^\]]*\]?:(\d+): Address already in use|cannot listen to port: (\d+))")
_LOCAL_DENIED = re.compile(r"bind \[?[^\]]*\]?:(\d+): Permission denied")

# What a supervisor runs: the settings and link to use now, or None when the
# link is no longer configured (the supervisor then stops).  May raise ConfigError.
Resolve = Callable[[], "tuple[Settings, Link] | None"]


def tun_dir() -> Path:
    return paths.private_dir(paths.runtime_dir() / "tun")


def control_path(link_name: str) -> Path:
    """The link's own ssh control socket (never shared with your sessions)."""
    return tun_dir() / f"{link_name}.ctl"


def gate(gap: float, path: Path | None = None, stop: threading.Event | None = None) -> None:
    """Wait until ``gap`` seconds have passed since the last attempt by any link on this host."""
    # callers apply the FLOOR (tests scale it down)
    path = path or tun_dir() / "gate"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            last = float(os.pread(fd, 64, 0) or 0)
        except ValueError:
            last = 0.0
        wait = last + gap - time.time()
        if wait > 0:
            log.debug("gate: waiting %.1fs", min(wait, gap))
            if stop:
                stop.wait(min(wait, gap))
            else:
                time.sleep(min(wait, gap))
        data = f"{time.time():.3f}".encode()
        os.ftruncate(fd, 0)
        os.pwrite(fd, data, 0)
    finally:
        os.close(fd)


@dataclass
class Attempt:
    rc: int | None = None
    uptime: float = 0.0
    connected: bool = False
    stale_remote: set[int] = field(default_factory=set)
    busy_local: set[int] = field(default_factory=set)
    denied_local: set[int] = field(default_factory=set)
    last_line: str = ""


class Supervisor:
    """Keeps the link ``link_name`` up until :meth:`stop`.

    ``prepare`` (optional) runs before each attempt and may return a changed
    link: the web front door uses it to ask the far host where its socket is.
    """

    def __init__(self, link_name: str, resolve: Resolve, *, spec: Callable[[], TunSpec | None] = lambda: None,
                 prepare: Callable[[Settings, Link], Link] | None = None, time_scale: float = 1.0,
                 gate_path: Path | None = None, log_file: Path | None = None):  # fmt: skip
        self.link_name = link_name
        self.resolve = resolve
        self.spec = spec  # for explaining clashes
        self.prepare = prepare
        self.scale = time_scale  # tests shrink every wait; nothing else does
        self.gate_path = gate_path
        self.log = logging.getLogger(f"dee.tun.{link_name}")
        if log_file and not any(getattr(h, "dee_link", False) for h in self.log.handlers):
            log_file.parent.mkdir(parents=True, exist_ok=True)
            h = logging.FileHandler(log_file)
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            h.dee_link = True
            self.log.addHandler(h)
            self.log.setLevel(logging.DEBUG if logging.getLogger("dee").level <= logging.DEBUG else logging.INFO)
        self._stop = threading.Event()
        self.wake = threading.Event()
        self._reload = threading.Event()
        self.kicked = False
        self.proc: subprocess.Popen | None = None
        self.state: dict = {"state": "starting", "detail": "", "at": time.time()}
        self.control = control_path(link_name)
        self.reconnect = False  # the next end of ssh is ours: no backoff
        self.live: tuple[Settings, Link] | None = None  # what the connected ssh runs with
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    # -- control (from any thread) --------------------------------------------

    def start(self) -> threading.Thread:
        self.thread = threading.Thread(target=self.run, name=f"tun:{self.link_name}", daemon=True)
        self.thread.start()
        return self.thread

    def stop(self, wait: float | None = None) -> None:
        self._stop.set()
        self.wake.set()
        with self.lock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        if wait is not None and self.thread:
            self.thread.join(wait)

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    @property
    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def kick(self) -> None:
        """Retry now if waiting (still through the gate)."""
        self.log.info("asked to retry now")
        self.kicked = True
        self.wake.set()

    def reload(self) -> None:
        self._reload.set()

    # -- state ----------------------------------------------------------------

    def _set(self, **kw) -> None:
        self.state = {**self.state, **kw, "at": time.time()}

    def describe(self) -> str:
        """The state in a few words: up 3h, connecting, retry in 2m: why."""
        s, now = self.state, time.time()
        match s.get("state"):
            case "up":
                return f"up {dur(now - s.get('since', now))}"
            case "backoff":
                return f"retry in {dur(max(0, s.get('retry_at', now) - now))}: {s.get('detail', '')}"
            case "waiting":
                return "waiting to connect"
            case "stopped":
                return "stopped" + (f": {s['detail']}" if s.get("detail") else "")
        return s.get("state", "?")

    # -- live config changes ----------------------------------------------------

    def _reloader(self) -> None:
        while not self._stop.is_set():
            self._reload.wait(1.0)
            if self._reload.is_set() and not self._stop.is_set():
                self._reload.clear()
                self.apply_reload()

    def _restart_ssh(self, why: str) -> None:
        self.log.info("%s; reconnecting", why)
        self.reconnect = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def _resolve(self, last: tuple[Settings, Link] | None) -> tuple[Settings, Link] | None:
        try:
            return self.resolve()
        except ConfigError as e:
            if last:
                self.log.error("%s; keeping the previous settings", e)
                return last
            raise

    def apply_reload(self) -> None:
        """Bring the running connection in line with the config, live where only forwards changed."""
        with self.lock:
            try:
                new = self._resolve(self.live)
            except ConfigError as e:
                self.log.error("reload: %s", e)
                return
            if new is None:
                self.log.warning("%s is no longer configured for this host; stopping", self.link_name)
                self._stop.set()
                self.wake.set()
                if self.proc and self.proc.poll() is None:
                    self.proc.terminate()
                return
            if self.live is None:
                self.log.debug("config reread; the next connection uses it")
                return
            if self.prepare:
                return  # its forwards come from the far host (see prepare), not the manifest
            (oset, old), (nset, link) = self.live, new
            if ssh.tunnel_argv(old, oset, self.control, False) != ssh.tunnel_argv(link, nset, self.control, False):
                self._restart_ssh("ssh options changed")
                return
            gone = [f for f in old.forwards if f not in link.forwards]
            added = [f for f in link.forwards if f not in old.forwards]
            for op, fwds in (("cancel", gone), ("forward", added)):
                for kind, spec in fwds:
                    if err := ssh.forward_op(nset, self.control, link.dst, op, kind, spec):
                        self._restart_ssh(f"{op} {kind} {spec} failed ({err})")
                        return
                    self.log.info("%s %s %s", "added" if op == "forward" else "cancelled", kind, spec)
            if gone or added:
                self.live = (nset, link)

    # -- main loop ------------------------------------------------------------

    def run(self) -> int:
        threading.Thread(target=self._reloader, name=f"reload:{self.link_name}", daemon=True).start()
        failures = 0
        current: tuple[Settings, Link] | None = None
        warned = False
        try:
            while not self._stop.is_set():
                try:
                    current = self._resolve(current)
                except ConfigError as e:
                    self.log.critical("%s", e)
                    self._set(state="stopped", detail=str(e))
                    return 2
                if current is None:
                    self.log.warning("%s is no longer configured for this host; stopping", self.link_name)
                    self._set(state="stopped", detail="no longer configured")
                    return 0
                s, link = current
                if not warned:
                    warned = True
                    if extra := ssh.config_forwards(s, link.dst, ssh.tag(link)):
                        self.log.warning("your ssh config adds forwards to every connection to %s, this tunnel's "
                                         "too, and they will make it fail if another session holds them: %s",
                                         link.dst.destination, "; ".join(extra))  # fmt: skip
                    if (low := ssh.low_local_ports(link)) and not ssh.can_bind_low(s.ssh)[0]:
                        self.log.warning("local port(s) %s: %s", ", ".join(map(str, low)),
                                         ssh.low_port_hint(low, s.ssh))  # fmt: skip
                self._set(state="waiting", detail="for the attempt gate")
                gate(max(s.attempt_gap, FLOOR) * self.scale, self.gate_path, self._stop)
                if self._stop.is_set():
                    break
                if self.prepare:
                    try:
                        link = self.prepare(s, link)
                        current = (s, link)
                    except Exception as e:  # noqa: BLE001 - any failure is a failed attempt
                        self.log.warning("before connecting: %s", e)
                att = self._attempt(current)
                if self._stop.is_set():
                    break
                if self.reconnect:  # we ended it, to apply a config change: no backoff
                    self.reconnect = False
                    failures = 0
                    continue
                failures = 0 if att.uptime >= s.stable_after * self.scale else failures
                failures += 1
                delay = min(s.backoff_min * s.backoff_factor ** (failures - 1), s.backoff_max)
                why = self._explain(att, s, link)
                if att.stale_remote and link.tunnel.reclaim:
                    ports = sorted(p for p in att.stale_remote if p in link.remote_ports())
                    if ports:
                        gate(max(s.attempt_gap, FLOOR) * self.scale, self.gate_path, self._stop)
                        if self._stop.is_set():
                            break
                        self.log.warning("reclaiming port(s) %s on %s: %s", ports, link.dst.name,
                                         ssh.reclaim(link, s, ports))  # fmt: skip
                wait = max(FLOOR, delay * random.uniform(0.9, 1.1)) * self.scale
                self.log.warning("ssh to %s %s; retry %d in %.0fs", link.dst.destination, why, failures, wait)
                self._set(state="backoff", detail=why, retry_at=time.time() + wait, failures=failures)
                self.wake.clear()
                self.wake.wait(wait)
                if self.kicked:
                    self.kicked = False
                    failures = 0
        finally:
            self.control.unlink(missing_ok=True)
        self._set(state="stopped", detail="")
        self.log.info("stopped")
        return 0

    def _attempt(self, current: tuple[Settings, Link]) -> Attempt:
        s, link = current
        self.control.unlink(missing_ok=True)  # a stale one (ssh was killed) would disable the master
        argv = ssh.tunnel_argv(link, s, self.control)
        self.log.debug("running %s", argv)
        att = Attempt()
        t0 = time.monotonic()
        self._set(state="connecting", detail="", since=time.time())
        with self.lock:
            if self._stop.is_set():
                return att
            try:
                self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=ssh.env(),
                                             stderr=subprocess.PIPE, text=True, errors="replace",
                                             start_new_session=True)  # fmt: skip
            except OSError as e:
                att.last_line = f"can't run {argv[0]}: {e}"
                return att
            proc = self.proc
        assert proc.stderr is not None
        for line in proc.stderr:
            line = line.rstrip()
            if not line:
                continue
            if line.startswith("Authenticated to"):
                att.connected = True
                with self.lock:
                    self.live = current
                self.log.info("connected: %s", line)
                self._set(state="up", detail="", since=time.time())
                continue
            if m := _REMOTE_FAIL.search(line):
                att.stale_remote.add(int(m.group(1)))
            if m := _LOCAL_DENIED.search(line):
                att.denied_local.add(int(m.group(1)))
            elif m := _LOCAL_FAIL.search(line):
                att.busy_local.add(int(m.group(1) or m.group(2)))
            if line.startswith("debug"):
                self.log.debug("ssh: %s", line)
            else:
                self.log.info("ssh: %s", line)
                att.last_line = line
        att.rc = proc.wait()
        att.uptime = time.monotonic() - t0
        with self.lock:
            self.proc = None
            self.live = None
        return att

    def _explain(self, att: Attempt, s: Settings, link: Link) -> str:
        if att.stale_remote:
            return f"couldn't listen on its remote port(s) {sorted(att.stale_remote)} (in use there)"
        why = []
        if denied := sorted(att.denied_local):
            why.append(f"{', '.join(map(str, denied))} (permission denied: {ssh.low_port_hint(denied, s.ssh)})")
        if busy := att.busy_local - att.denied_local:
            why += busy_local(busy, self.spec(), link)
        if why:
            return f"couldn't listen on local port(s) {'; '.join(why)}"
        up = f" after {dur(att.uptime)} up" if att.connected else ""
        last = f": {att.last_line}" if att.last_line else ""
        return f"exited ({att.rc}){up}{last}"


def busy_local(ports, spec: TunSpec | None, link: Link) -> list[str]:
    """Why each local port couldn't be bound, as best we can tell."""
    mine = set(link.listeners())
    held = ssh.local_listeners()
    out = []
    for p in sorted(ports):
        key = (link.src.name, f"tcp:{p}")
        holder = ssh.describe(held.get(p, []), os.getuid())
        if key not in mine:
            out.append(f"{p} (not this tunnel's: your ssh config adds it; {holder})")
            continue
        rivals = [lk.name for lk in (spec.links(link.src) if spec else []) if lk.name != link.name
                  and key in lk.listeners()]  # fmt: skip
        if rivals:
            out.append(f"{p} (also forwarded by {', '.join(rivals)}: a config clash, see `dee check`)")
        else:
            out.append(f"{p} ({holder})")
    return out


def dur(sec: float) -> str:
    sec = int(sec)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if sec >= n:
            return f"{sec // n}{unit}"
    return f"{sec}s"

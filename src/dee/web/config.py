"""The web domain of the manifest: ``[web]``, its services and declared instances.

    [web]
    on = "haiku, wcgpu0"        # hosts that run a front door (default: every host)
    peers = "haiku, wcgpu0"     # hosts this one may reach through ssh (default: same as on)
    port = 8484                 # loopback TCP port for browsers; 0 for none
    bin_dirs = ["~/.local/bin"] # put before PATH for the services' commands

    [services.maggie]
    command = ["maggie"]
    marker = ".beads"
    env = { MAGGIE_ADDR = "unix:{socket}", MAGGIE_BEADS_DIR = "{dir}" }

    [instances.xero]                # one for each of these hosts and services,
    on = "wcgpu0"                   # started on the first visit
    service = "maggie, wckb"
    dir = "~/dune/xero"

A service instance is one running copy of a service for one directory.  The
dee daemon runs the front door, a small HTTP router reached at
``http://[INSTANCE.]SERVICE.HOST.localhost:PORT/``, and starts instances
when first visited.  See :mod:`dee.web.proxy`.

:class:`WebSpec` is the host-neutral part of the manifest; :meth:`WebSpec.view`
gives the :class:`WebConfig` of one host, which the proxy and instances use.
"""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from teli import Field, Kind, Model, Role

from dee import paths
from dee.config import ConfigError, Host, per_host, str_list
from dee.web.names import NameError_, check_label

SETTINGS = ("web",)
SETTING_KEYS = {"on", "peers", "port", "domain", "check_uid", "strict_origin", "bin_dirs", "autotunnel", "dee"}
FILES = "files"
KINDS = (
    # `files`, which dee provides itself, serves a directory tree: ``dee start web files [DIR]``.
    # An [[override]] with services = ["files"] can change it, e.g. its command.
    Kind("services", roles={"on": Role("hosts", default="*")}, fields={
        "command": object,  # a list, or a string to split as a shell would; none: started outside dee
        "connect": str,
        "listen": Field(default="unix", choices=("unix", "tcp")),
        "marker": str,
        "singleton": bool,
        "rewrite_host": Field(bool, False),
        "env": Field(dict, {}),
        "start_timeout": Field(float, 20.0),
        "autostart": Field(bool, True),
    }, builtin={FILES: {"command": [sys.executable, "-m", "dee", "run", "files", "--socket", "{socket}", "{dir}"]}}),
    Kind("instances", roles={"on": "hosts", "service": "services"}, fields={"dir": str}),
)  # fmt: skip


def parse_connect(addr: str) -> tuple[str, object]:
    """``unix:PATH`` (or ``unix://PATH``), ``tcp:HOST:PORT`` or ``HOST:PORT``.

    PATH may start with ``~`` and use ``$VARS``, expanded on the host that
    reads the config.  Returns ('unix', path) or ('tcp', (host, port)), like
    an instance endpoint.
    """
    if addr.startswith("unix:"):
        path = addr.removeprefix("unix:").removeprefix("//")
        path = os.path.expanduser(os.path.expandvars(path))
        if not path.startswith("/"):
            raise ValueError(f"{addr!r}: the socket path must be absolute")
        return ("unix", path)
    hostport = addr.removeprefix("tcp:")
    host, sep, port = hostport.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise ValueError(f"{addr!r} is not unix:PATH or HOST:PORT")
    return ("tcp", (host.strip("[]"), int(port)))


@dataclass
class Service:
    name: str
    command: list[str] = field(default_factory=list)  # empty: started outside dee (needs connect)
    # A fixed address the service listens on instead of dee's {socket} or {port},
    # e.g. "unix:~/.config/syncthing/gui.sock" or "127.0.0.1:8384".  Makes it a singleton.
    connect: str | None = None
    listen: str = "unix"  # "unix": service listens on {socket}; "tcp": on 127.0.0.1:{port}
    marker: str | None = None  # e.g. ".beads": instance dir is found by searching upward
    singleton: bool = False  # one instance ("default"), no directory
    rewrite_host: bool = False  # send Host: 127.0.0.1:<port> (or localhost) to the backend
    env: dict[str, str] = field(default_factory=dict)
    start_timeout: float = 20.0
    autostart: bool = True

    @classmethod
    def of(cls, name: str, v: Mapping) -> Service:
        """A service with the values ``v``: as declared, or as one host has it."""
        where = f"[services.{name}]"
        _label(name, where)
        cmd, connect = v["command"], v["connect"]
        if cmd is None and connect is None:
            raise ConfigError(f"{where}: needs a 'command', or a 'connect' address if started elsewhere")
        if isinstance(cmd, str):
            cmd = shlex.split(cmd)
        if cmd is not None and (not isinstance(cmd, list) or not all(isinstance(a, str) for a in cmd)):
            raise ConfigError(f"{where}: command must be a string or a list of strings")
        listen, singleton = v["listen"], bool(v["singleton"])
        if connect is not None:
            if v["marker"] or v["singleton"] is False:
                raise ConfigError(f"{where}: with 'connect' there is one instance, so no marker or singleton")
            try:
                listen = parse_connect(connect)[0]
            except ValueError as e:
                raise ConfigError(f"{where}: connect {e}") from None
            singleton = True
        return cls(name, list(cmd or []), connect, listen, v["marker"], singleton, v["rewrite_host"],
                   {str(k): str(x) for k, x in v["env"].items()}, v["start_timeout"], v["autostart"])  # fmt: skip

    @property
    def managed(self) -> bool:
        """Whether dee starts (and stops) it."""
        return bool(self.command)


@dataclass
class Peer:
    """Another host's front door, reached through an ssh tunnel to its front socket."""

    name: str  # the label used in URLs
    ssh: str  # ssh destination
    autotunnel: bool = True
    dee: str = "~/.local/bin/dee"  # how to run dee there
    ssh_options: list[str] = field(default_factory=list)


@dataclass
class WebSpec:
    on: set[str] = field(default_factory=set)  # hosts
    peers: set[str] = field(default_factory=set)
    port: int = 8484
    domain: str = "localhost"
    check_uid: bool = True
    strict_origin: bool = True
    bin_dirs: list[str] = field(default_factory=list)
    autotunnel: bool = True
    dee: str = "~/.local/bin/dee"
    services: dict[str, Service] = field(default_factory=dict)  # every service, as declared
    services_on: dict[str, dict[str, Service]] = field(default_factory=dict)  # host -> those offered there
    instances_on: dict[str, dict[tuple[str, str], str]] = field(default_factory=dict)  # host -> WebConfig.declared

    def runs_on(self, host: Host) -> bool:
        return host.name in self.on

    def view(self, manifest, host: Host) -> WebConfig:
        """What the front door on ``host`` serves and reaches."""
        services = self.services_on.get(host.name, {})
        elsewhere = {name: [h for h, offered in self.services_on.items() if name in offered]
                     for name in self.services if name not in services}  # fmt: skip
        peers = {h.name: Peer(h.name, h.destination, self.autotunnel, self.dee)
                 for h in manifest.hosts.values() if h.name != host.name and h.name in self.peers}  # fmt: skip
        return WebConfig(hostname=host.name.lower(), aliases=[a.lower() for a in host.aliases], domain=self.domain,
                         port=self.port, check_uid=self.check_uid, strict_origin=self.strict_origin,
                         bin_dirs=list(self.bin_dirs), services=dict(services), hosts=peers,
                         declared=dict(self.instances_on.get(host.name, {})),
                         elsewhere=elsewhere, path=manifest.path, enabled=self.runs_on(host))  # fmt: skip


@dataclass
class WebConfig:
    """One host's view of the web domain (what web-ui's config was)."""

    hostname: str = "localhost"
    aliases: list[str] = field(default_factory=list)
    domain: str = "localhost"
    port: int = 8484  # seat-side TCP listener on loopback; 0 disables it
    check_uid: bool = True  # only serve connections from our own uid
    strict_origin: bool = True  # reject cross-origin unsafe requests and websockets
    bin_dirs: list[str] = field(default_factory=list)  # prepended to PATH for launched services
    services: dict[str, Service] = field(default_factory=dict)  # those offered on this host
    hosts: dict[str, Peer] = field(default_factory=dict)  # peers
    # Instances the manifest declares for this host: (service, name) -> directory.
    declared: dict[tuple[str, str], str] = field(default_factory=dict)
    # Services configured only for other hosts: name -> those hosts.
    elsewhere: dict[str, list[str]] = field(default_factory=dict)
    path: Path | None = None
    enabled: bool = True  # whether this host runs a front door ([web] on)

    # ---- paths -------------------------------------------------------------

    @property
    def runtime_dir(self) -> Path:
        return paths.runtime_dir() / "web"

    @property
    def front_socket(self) -> Path:
        return self.runtime_dir / "front.sock"

    @property
    def hosts_dir(self) -> Path:
        return self.runtime_dir / "hosts"

    def host_socket(self, host: str) -> Path:
        return self.hosts_dir / f"{host}.sock"

    def service_dir(self, service: str) -> Path:
        return self.runtime_dir / service

    def instance_socket(self, service: str, instance: str) -> Path:
        return self.service_dir(service) / f"{instance}.sock"

    def instance_portfile(self, service: str, instance: str) -> Path:
        return self.service_dir(service) / f"{instance}.port"

    @property
    def instances_dir(self) -> Path:
        return paths.state_dir() / "web" / "instances"

    # ---- names -------------------------------------------------------------

    def is_self(self, label: str) -> bool:
        return label == self.hostname or label in self.aliases

    def service(self, name: str) -> Service:
        try:
            return self.services[name]
        except KeyError:
            if name in self.elsewhere:
                raise ConfigError(f"service {name!r} is only offered on {', '.join(self.elsewhere[name])}") from None
            known = ", ".join(sorted(self.services)) or "none configured"
            raise ConfigError(f"unknown service {name!r} (known: {known}); add [services.{name}] to "
                              f"{self.path}") from None  # fmt: skip

    def host(self, name: str) -> Peer:
        """A peer; hosts not configured as peers get defaults and no autotunnel."""
        return self.hosts.get(name) or Peer(name=name, ssh=name, autotunnel=False)


def _bool(d: dict, key: str, default: bool, where: str) -> bool:
    v = d.get(key, default)
    if not isinstance(v, bool):
        raise ConfigError(f"{where}: {key} must be true or false")
    return v


def _label(name: str, where: str) -> None:
    try:
        check_label(name)
    except NameError_ as e:
        raise ConfigError(f"{where}: {e}") from None


def _services_and_instances(model: Model, spec: WebSpec) -> None:
    spec.services = {e.name: Service.of(e.name, e.values) for e in model.entities("services")}
    offered = per_host(model, "services", lambda p: Service.of(p.name, p.values))
    spec.services_on = {host: {s.name: s for s in services} for host, services in offered.items()}
    for p in model.items("instances"):
        where, host, sname = f"[instances.{p.name}]", str(p.at["on"]), str(p.at["service"])
        _label(p.name, where)
        svc = spec.services_on[host].get(sname)
        if svc is None:
            raise ConfigError(f"{where}: {sname} is not offered on {host}")
        if svc.singleton:
            raise ConfigError(f"{where}: {sname} has one instance, which needs no declaring")
        if not p["dir"]:
            raise ConfigError(f"{where}: needs dir")
        d = Path(p["dir"]).expanduser()
        if svc.marker and d.name == svc.marker:
            d = d.parent
        spec.instances_on.setdefault(host, {})[(sname, p.name)] = str(d)


def build(model: Model, hosts: dict[str, Host]) -> WebSpec:
    """The web part of a loaded manifest."""
    raw = model.settings.get("web", {})
    if not isinstance(raw, dict):
        raise ConfigError("[web] must be a table")
    if unknown := set(raw) - SETTING_KEYS:
        raise ConfigError(f"[web]: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(SETTING_KEYS))})")

    def selected(key: str, value) -> set[str]:
        return {h.name for h in model.select("hosts", model.selector("hosts", value, f"[web] {key}"))}

    # Without a [web] table no host runs a front door; with one, every host by default.
    on = selected("on", raw.get("on", "*")) if "web" in model.settings else set()
    peers = selected("peers", raw["peers"]) if "peers" in raw else on
    port = raw.get("port", 8484)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port < 65536:
        raise ConfigError("[web] port must be a port number, or 0 for none")
    domain = raw.get("domain", "localhost")
    if not isinstance(domain, str) or not domain:
        raise ConfigError("[web] domain must be a name")
    dee = raw.get("dee", "~/.local/bin/dee")
    if not isinstance(dee, str) or not dee:
        raise ConfigError("[web] dee must be a command")
    for h in (h for h in hosts.values() if h.name in on | peers):
        for label in (h.name, *h.aliases):
            _label(label.lower(), f"[hosts.{h.name}]: as a web host label")
    spec = WebSpec(on, peers, port, domain, _bool(raw, "check_uid", True, "[web]"),
                   _bool(raw, "strict_origin", True, "[web]"), str_list(raw, "bin_dirs", "[web]"),
                   _bool(raw, "autotunnel", True, "[web]"), dee)  # fmt: skip
    _services_and_instances(model, spec)
    return spec


def ensure_private_dir(path: Path) -> Path:
    return paths.private_dir(path)

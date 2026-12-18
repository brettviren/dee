"""The web domain of the manifest: ``[web]``, its services and declared instances.

    [web]
    on = "haiku, wcgpu0"        # hosts that run a front door (default: every host)
    peers = "haiku, wcgpu0"     # hosts this one may reach through ssh (default: same as on)
    port = 8484                 # loopback TCP port for browsers; 0 for none
    bin_dirs = ["~/.local/bin"] # put before PATH for the services' commands

    [web.services.maggie]
    command = ["maggie"]
    marker = ".beads"
    env = { MAGGIE_ADDR = "unix:{socket}", MAGGIE_BEADS_DIR = "{dir}" }

    [web.instances.wcgpu0.maggie]   # started on the first visit, on that host
    xero = "~/dune/xero"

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
from dataclasses import dataclass, field
from pathlib import Path

from dee import paths
from dee.config import ConfigError, Host, selector, str_list
from dee.select import Selector
from dee.web.names import NameError_, check_label

SECTIONS = ("web",)
SETTING_KEYS = {"on", "peers", "port", "domain", "check_uid", "strict_origin", "bin_dirs", "autotunnel", "dee",
                "services", "instances"}  # fmt: skip
FILES = "files"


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
    on: Selector | None = None  # only offered on these hosts (default: all)

    @classmethod
    def from_dict(cls, name: str, d: dict, hosts: dict[str, Host] | None = None) -> Service:
        where = f"[web.services.{name}]"
        if not isinstance(d, dict):
            raise ConfigError(f"{where}: expected a table")
        known = {f for f in cls.__dataclass_fields__} - {"name"}
        if unknown := set(d) - known:
            hint = " (dee runs instances itself, without systemd properties)" if "properties" in unknown else ""
            raise ConfigError(f"{where}: unknown keys {sorted(unknown)}{hint}")
        kw = {k: v for k, v in d.items() if k in known}
        cmd = d.get("command")
        connect = d.get("connect")
        if cmd is None and connect is None:
            raise ConfigError(f"{where}: needs a 'command', or a 'connect' address if started elsewhere")
        if isinstance(cmd, str):
            cmd = shlex.split(cmd)
        if cmd is not None and (not isinstance(cmd, list) or not all(isinstance(a, str) for a in cmd)):
            raise ConfigError(f"{where}: command must be a string or a list of strings")
        kw["command"] = list(cmd or [])
        listen = d.get("listen", "unix")
        if listen not in ("unix", "tcp"):
            raise ConfigError(f"{where}: listen must be 'unix' or 'tcp', not {listen!r}")
        if not isinstance(kw.get("env", {}), dict):
            raise ConfigError(f"{where}: env must be a table")
        kw["env"] = {str(k): str(v) for k, v in kw.get("env", {}).items()}
        if connect is not None:
            if d.get("marker") or d.get("singleton") is False:
                raise ConfigError(f"{where}: with 'connect' there is one instance, so no marker or singleton")
            try:
                kw["listen"] = parse_connect(str(connect))[0]
            except ValueError as e:
                raise ConfigError(f"{where}: connect {e}") from None
            kw["singleton"] = True
        if "on" in d:
            kw["on"] = selector(d["on"], f"{where} on", hosts)
        try:
            check_label(name)
        except NameError_ as e:
            raise ConfigError(f"{where}: {e}") from None
        return cls(name=name, **kw)

    @property
    def managed(self) -> bool:
        """Whether dee starts (and stops) it."""
        return bool(self.command)

    def offered_on(self, host: Host) -> bool:
        return self.on is None or host.matches(self.on)


def builtin_services() -> dict[str, Service]:
    """Services dee provides itself.  A ``[web.services.<name>]`` table replaces one.

    ``files`` serves a directory tree: ``dee start web files [DIR]``.
    """
    return {
        FILES: Service(name=FILES, command=[sys.executable, "-m", "dee", "run", "files", "--socket", "{socket}",
                                            "{dir}"]),  # fmt: skip
    }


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
    on: Selector
    peers: Selector
    port: int = 8484
    domain: str = "localhost"
    check_uid: bool = True
    strict_origin: bool = True
    bin_dirs: list[str] = field(default_factory=list)
    autotunnel: bool = True
    dee: str = "~/.local/bin/dee"
    services: dict[str, Service] = field(default_factory=dict)  # every configured service, any host
    # [web.instances.HOST.SERVICE] NAME = DIR
    instances: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)

    def runs_on(self, host: Host) -> bool:
        return host.matches(self.on)

    def view(self, manifest, host: Host) -> WebConfig:
        """What the front door on ``host`` serves and reaches."""
        services, elsewhere = {}, {}
        for name, svc in self.services.items():
            if svc.offered_on(host):
                services[name] = svc
            else:
                elsewhere[name] = [h.name for h in manifest.hosts.values() if svc.offered_on(h)]
        names = {host.name, *host.aliases}
        declared = {}
        for hname, by_service in self.instances.items():
            if hname not in names:
                continue
            for sname, table in by_service.items():
                if sname not in services:
                    raise ConfigError(f"[web.instances.{hname}.{sname}]: {sname} is not offered on {hname}")
                for iname, directory in table.items():
                    d = Path(directory).expanduser()
                    marker = services[sname].marker
                    if marker and d.name == marker:
                        d = d.parent
                    declared[(sname, iname)] = str(d)
        peers = {h.name: Peer(h.name, h.destination, self.autotunnel, self.dee)
                 for h in manifest.hosts.values() if h.name != host.name and h.matches(self.peers)}  # fmt: skip
        return WebConfig(hostname=host.name.lower(), aliases=[a.lower() for a in host.aliases], domain=self.domain,
                         port=self.port, check_uid=self.check_uid, strict_origin=self.strict_origin,
                         bin_dirs=list(self.bin_dirs), services=services, hosts=peers, declared=declared,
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
            raise ConfigError(f"unknown service {name!r} (known: {known}); add [web.services.{name}] to "
                              f"{self.path}") from None  # fmt: skip

    def host(self, name: str) -> Peer:
        """A peer; hosts not configured as peers get defaults and no autotunnel."""
        return self.hosts.get(name) or Peer(name=name, ssh=name, autotunnel=False)


def _bool(d: dict, key: str, default: bool, where: str) -> bool:
    v = d.get(key, default)
    if not isinstance(v, bool):
        raise ConfigError(f"{where}: {key} must be true or false")
    return v


def parse(data: dict, hosts: dict[str, Host]) -> WebSpec:
    """The web section of a parsed manifest, checked against its hosts."""
    raw = data.get("web", {})
    if not isinstance(raw, dict):
        raise ConfigError("[web] must be a table")
    if unknown := set(raw) - SETTING_KEYS:
        raise ConfigError(f"[web]: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(SETTING_KEYS))})")
    # Without a [web] table no host runs a front door; with one, every host by default.
    on = selector(raw.get("on", "*"), "[web] on", hosts) if "web" in data else Selector("(none)", ())
    peers = selector(raw["peers"], "[web] peers", hosts) if "peers" in raw else on
    port = raw.get("port", 8484)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port < 65536:
        raise ConfigError("[web] port must be a port number, or 0 for none")
    domain = raw.get("domain", "localhost")
    if not isinstance(domain, str) or not domain:
        raise ConfigError("[web] domain must be a name")
    dee = raw.get("dee", "~/.local/bin/dee")
    if not isinstance(dee, str) or not dee:
        raise ConfigError("[web] dee must be a command")
    services = builtin_services()
    raw_services = raw.get("services", {})
    if not isinstance(raw_services, dict):
        raise ConfigError("[web.services] must be a table of tables")
    services.update({n: Service.from_dict(n, d, hosts) for n, d in raw_services.items()})
    instances: dict[str, dict[str, dict[str, str]]] = {}
    raw_inst = raw.get("instances", {})
    if not isinstance(raw_inst, dict):
        raise ConfigError("[web.instances] must be tables [web.instances.HOST.SERVICE]")
    for host, by_service in raw_inst.items():
        where = f"[web.instances.{host}]"
        if host not in hosts and not any(host in h.aliases for h in hosts.values()):
            raise ConfigError(f"{where}: {host} is not a declared host")
        if not isinstance(by_service, dict):
            raise ConfigError(f"{where} must be a table of services")
        for sname, names in by_service.items():
            where = f"[web.instances.{host}.{sname}]"
            if sname not in services:
                raise ConfigError(f"{where}: no service {sname!r}")
            if not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values()):
                raise ConfigError(f"{where} must map instance names to directories")
            if services[sname].singleton:
                raise ConfigError(f"{where}: {sname} has one instance, which needs no declaring")
            for iname in names:
                try:
                    check_label(iname)
                except NameError_ as e:
                    raise ConfigError(f"{where}: {e}") from None
            instances.setdefault(host, {})[sname] = dict(names)
    for h in hosts.values():
        for label in (h.name, *h.aliases):
            if h.matches(on) or h.matches(peers):
                try:
                    check_label(label.lower())
                except NameError_ as e:
                    raise ConfigError(f"[hosts.{h.name}]: as a web host label: {e}") from None
    return WebSpec(on, peers, port, domain, _bool(raw, "check_uid", True, "[web]"),
                   _bool(raw, "strict_origin", True, "[web]"), str_list(raw, "bin_dirs", "[web]"),
                   _bool(raw, "autotunnel", True, "[web]"), dee, services, instances)  # fmt: skip


def ensure_private_dir(path: Path) -> Path:
    return paths.private_dir(path)

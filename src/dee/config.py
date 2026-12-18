"""The manifest: one TOML file, shared verbatim by every account (vcsh).

The core part is the host list.  Each host has tags, and optionally the
account and ssh destination used to reach it:

    [hosts.hokum]
    tags = ["home", "seat", "x11"]

    [hosts.wcgpu0]
    tags = ["work", "gpu"]
    account = "bviren"          # ssh destination becomes bviren@wcgpu0
    ssh = "wcgpu0.example.org"  # or give the destination outright

    id = 5                      # a number for port arithmetic in [tunnels]
    aliases = ["wcgpu0-alt"]    # other names this host goes by

Every other top-level table belongs to a domain module that says what to do
on the hosts a selector picks out:

- systemd user units (``dee.units``: ``[units]``, ``[overrides]``, ``[foreign]``, ``[notify]``)
- ssh tunnels (``dee.tun.config``: ``[tun]``, ``[tunnels]``)
- web front doors and their services (``dee.web.config``: ``[web]``)
"""

from __future__ import annotations

import os
import socket
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from dee.select import NAME_RE, WILD, Selector, SelectorError

if TYPE_CHECKING:
    from dee.tun.config import TunSpec
    from dee.units import UnitsSpec
    from dee.web.config import WebSpec

ENV_CONFIG = "DEE_CONFIG"
ENV_HOST = "DEE_HOST"
HOST_KEYS = {"tags", "account", "ssh", "id", "aliases"}


class ConfigError(Exception):
    pass


def config_path() -> Path:
    """$DEE_CONFIG, else $XDG_CONFIG_HOME/dee/config.toml (~/.config/dee/config.toml)."""
    if p := os.environ.get(ENV_CONFIG):
        return Path(p).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "dee" / "config.toml"


def local_hostname() -> str:
    """$DEE_HOST, else the short hostname."""
    return os.environ.get(ENV_HOST) or socket.gethostname().split(".")[0]


def selector(value, where: str, hosts: dict[str, Host] | None = None) -> Selector:
    """Parse a selector; with ``hosts``, every term must name one of them or one of their tags."""
    try:
        sel = Selector.parse(value)
    except SelectorError as e:
        raise ConfigError(f"{where}: {e}") from None
    if hosts is not None:
        tags = {t for h in hosts.values() for t in h.tags}
        if unknown := sorted(sel.terms() - set(hosts) - tags):
            raise ConfigError(f"{where}: {', '.join(unknown)}: not a declared host or tag")
    return sel


def check_name(name: str, where: str) -> None:
    if not NAME_RE.match(name):
        raise ConfigError(f"{where}: names may only use letters, digits, - and _")


def str_list(d: dict, key: str, where: str) -> list[str]:
    v = d.get(key, [])
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{where}: {key} must be a list of strings")
    return list(v)


def opt_str(d: dict, key: str, where: str) -> str | None:
    v = d.get(key)
    if v is not None and (not isinstance(v, str) or not v):
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return v


@dataclass
class Host:
    name: str
    tags: list[str] = field(default_factory=list)
    account: str | None = None  # remote user; None means "whatever ssh picks"
    ssh: str | None = None  # explicit ssh destination
    declared: bool = True
    id: int | None = None  # for port arithmetic (from_id, to_id in [tunnels])
    aliases: list[str] = field(default_factory=list)  # other names for this host

    @property
    def destination(self) -> str:
        """What to pass to ``ssh`` to reach this account."""
        if self.ssh:
            return self.ssh
        return f"{self.account}@{self.name}" if self.account else self.name

    def matches(self, sel: Selector) -> bool:
        return sel.matches(self.name, self.tags)


def parse_host(name: str, d, where: str) -> Host:
    check_name(name, where)
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a table, got {d!r}")
    if unknown := set(d) - HOST_KEYS:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(HOST_KEYS))})")
    tags = str_list(d, "tags", where)
    if bad := [t for t in tags if not NAME_RE.match(t) or t in WILD]:
        raise ConfigError(f"{where}: bad tags {bad}")
    hid = d.get("id")
    if hid is not None and (not isinstance(hid, int) or isinstance(hid, bool)):
        raise ConfigError(f"{where}: id must be an integer")
    aliases = str_list(d, "aliases", where)
    return Host(name, tags, opt_str(d, "account", where), opt_str(d, "ssh", where), id=hid, aliases=aliases)


@dataclass
class Manifest:
    path: Path
    hosts: dict[str, Host]
    units: UnitsSpec
    tun: TunSpec
    web: WebSpec

    def host(self, name: str | None = None) -> Host:
        """A host by name or alias, by default this one.  An undeclared host has no tags."""
        name = name or local_hostname()
        if name in self.hosts:
            return self.hosts[name]
        for h in self.hosts.values():
            if name in h.aliases:
                return h
        return Host(name, declared=False)

    def selected(self, sel: Selector) -> list[Host]:
        """The declared hosts ``sel`` picks out, in manifest order."""
        return [h for h in self.hosts.values() if h.matches(sel)]


def parse(text: str, path: Path) -> Manifest:
    # domain sections; imported here as they build on this module
    from dee import units
    from dee.tun import config as tun
    from dee.web import config as web

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    known = {"hosts", *units.SECTIONS, *tun.SECTIONS, *web.SECTIONS}
    if unknown := set(data) - known:
        raise ConfigError(f"{path}: unknown top-level keys {sorted(unknown)} (allowed: {', '.join(sorted(known))})")
    try:
        raw_hosts = data.get("hosts", {})
        if not isinstance(raw_hosts, dict):
            raise ConfigError("[hosts] must be a table of tables")
        hosts = {name: parse_host(name, d, f"[hosts.{name}]") for name, d in raw_hosts.items()}
        spec = units.parse(data, hosts)
        tspec = tun.parse(data, hosts)
        wspec = web.parse(data, hosts)
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from None
    return Manifest(path, hosts, spec, tspec, wspec)


def load(path: Path | None = None) -> Manifest:
    path = (path or config_path()).expanduser().absolute()  # generated units name it from anywhere
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"{path}: no such file (see examples/config.toml; set --config or ${ENV_CONFIG})") from None
    except OSError as e:
        raise ConfigError(f"{path}: {e}") from None
    return parse(text, path)

"""The manifest: one TOML file, shared verbatim by every account (vcsh).

It is read by teli together with the hosts file, ``~/.config/hosts.toml``
(:mod:`teli.hosts`), which declares every account and its tags for several
tools.  teli gives the general language: selectors, tags, defaults,
``[[override]]`` and ``[[exclude]]``.  What the tables are, and what their
values mean, belongs to a domain module, each with its ``KINDS`` and the
``SETTINGS`` that it reads by itself:

- systemd user units (``dee.units``: ``[units]``, ``[unit_tags]``, ``[tools]``, ``[foreign]``, ``[notify]``)
- ssh tunnels (``dee.tun.config``: ``[tun]``, ``[tunnels]``)
- web front doors and their services (``dee.web.config``: ``[web]``, ``[services]``, ``[instances]``)
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from teli import Entity, Model, Placement, Schema, TeliError
from teli import hosts as teli_hosts

if TYPE_CHECKING:
    from dee.tun.config import TunSpec
    from dee.units import UnitsSpec
    from dee.web.config import WebSpec

log = logging.getLogger(__name__)
ENV_CONFIG = "DEE_CONFIG"
ENV_HOST = "DEE_HOST"  # over teli's own $TELI_HOST
ENV_HOSTS = teli_hosts.ENV_FILE
NAMES = r"[A-Za-z0-9_-]+"  # what dee's own things may be called


class ConfigError(Exception):
    pass


def config_path() -> Path:
    """$DEE_CONFIG, else $XDG_CONFIG_HOME/dee/config.toml (~/.config/dee/config.toml)."""
    if p := os.environ.get(ENV_CONFIG):
        return Path(p).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "dee" / "config.toml"


def opt_str(d: dict, key: str, where: str) -> str | None:
    v = d.get(key)
    if v is not None and (not isinstance(v, str) or not v):
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return v


def str_list(d: dict, key: str, where: str) -> list[str]:
    v = d.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{where}: {key} must be a list of strings")
    return list(v)


def text(selector: str | list[str]) -> str:
    """A selector as one string."""
    return selector if isinstance(selector, str) else ", ".join(selector)


@dataclass
class Host:
    name: str
    tags: list[str] = field(default_factory=list)
    account: str | None = None  # remote user; None means "whatever ssh picks"
    ssh: str | None = None  # the ssh destination, if not ACCOUNT@NAME
    declared: bool = True
    id: int | None = None  # for port arithmetic (from_id, to_id in [tunnels])
    aliases: list[str] = field(default_factory=list)  # other names for this host

    @property
    def destination(self) -> str:
        """What to pass to ``ssh`` to reach this account."""
        return self.ssh or (f"{self.account}@{self.name}" if self.account else self.name)

    @classmethod
    def of(cls, e: Entity) -> Host:
        return cls(e.name, list(e.tags), e["account"], e["destination"], id=e["id"], aliases=list(e["aliases"]))


def per_host[T](model: Model, kind: str, make: Callable[[Placement], T]) -> dict[str, list[T]]:
    """What each host gets of a kind with the role ``on``, in manifest order."""
    out: dict[str, list[T]] = {h.name: [] for h in model.entities("hosts")}
    for p in model.items(kind):
        out[str(p.at["on"])].append(make(p))
    return out


@dataclass
class Manifest:
    path: Path
    hosts_path: Path
    model: Model
    hosts: dict[str, Host]
    units: UnitsSpec
    tun: TunSpec
    web: WebSpec

    def host(self, name: str | None = None) -> Host:
        """A host by name or alias, by default this account's.

        That is $DEE_HOST or $TELI_HOST, else the one with this hostname and login.

        An undeclared one has no tags, and nothing is selected for it.
        """
        name = name or os.environ.get(ENV_HOST) or os.environ.get(teli_hosts.ENV_HOST)
        try:
            return self.hosts[teli_hosts.find(self.model, name).name]
        except TeliError:
            return Host(name or socket.gethostname().split(".")[0], declared=False)


def parse(text: str, path: Path, hosts_text: str | None = None) -> Manifest:
    """The manifest in ``text``, to be at ``path``; ``hosts_text`` stands in for what the hosts file has."""
    # domain sections; imported here as they build on this module
    from dee import units
    from dee.tun import config as tun
    from dee.web import config as web

    domains = (units, tun, web)
    hosts_path = teli_hosts.default_path().absolute()
    texts = {path: text} | ({} if hosts_text is None else {hosts_path: hosts_text})
    schema = Schema(teli_hosts.HOSTS, *(k for d in domains for k in d.KINDS),
                    settings=[s for d in domains for s in d.SETTINGS])  # fmt: skip
    try:
        model = schema.load(path, shared=[hosts_path], texts=texts)
    except TeliError as e:
        raise ConfigError(str(e)) from None
    for w in model.warnings:
        log.warning("%s", w)
    hosts = {e.name: Host.of(e) for e in model.entities("hosts")}
    try:
        specs = [d.build(model, hosts) for d in domains]
    except (ConfigError, TeliError) as e:
        raise ConfigError(f"{path}: {e}") from None
    return Manifest(path, hosts_path, model, hosts, *specs)


def load(path: Path | None = None) -> Manifest:
    path = (path or config_path()).expanduser().absolute()  # generated units name it from anywhere
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"{path}: no such file (see examples/config.toml; set --config or ${ENV_CONFIG})") from None
    except OSError as e:
        raise ConfigError(f"{path}: {e}") from None
    return parse(text, path)

"""What the shell can complete from the manifest, the hosts file and dee's state.

Each completer is the ``shell_complete`` of a parameter in dee.cli.  They run
while a command line is being typed, so whatever goes wrong they say nothing.
They only read files, and never ask the daemon: a connection to its socket can
make systemd start it.
"""

from __future__ import annotations

import logging
import re
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property, wraps

import click
from click.shell_completion import CompletionItem

from dee import config
from dee.config import Host, Manifest

MAX_FILES = 200  # unit files offered
Found = Iterable[tuple[str, str | None]]  # values, each with a help text


@dataclass
class View:
    """What to complete from."""

    ctx: click.Context

    @cached_property
    def given(self) -> dict:
        return self.ctx.find_root().params  # click does not run the group itself to complete

    @cached_property
    def cfg(self) -> Manifest:
        return config.load(self.given.get("cfg_path"))

    @cached_property
    def host(self) -> Host:
        return self.cfg.host(self.given.get("host"))

    @cached_property
    def web(self):
        return self.cfg.web.view(self.cfg, self.host)

    def first(self, name: str) -> str | None:
        """The command's first argument, called ``name``."""
        # click leaves the arguments unparsed when an option still lacks its value
        return self.ctx.params.get(name) or next(iter(self.ctx.args), None)


def completer(find: Callable[[View, str], Found]):
    """Make a ``shell_complete`` of a function that finds values, each with a help text."""

    @wraps(find)
    def shell_complete(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[CompletionItem]:
        disabled = logging.root.manager.disable
        logging.disable()  # loading the manifest may warn
        try:
            found = dict(find(View(ctx), incomplete))
        except Exception:  # a traceback would garble the command line being typed
            return []
        finally:
            logging.disable(disabled)
        many = param.nargs == -1 or getattr(param, "multiple", False)
        given = ctx.params.get(param.name) or () if many and find is not _log else ()
        return [CompletionItem(v, help=" ".join(h.split()) if h else None) for v, h in sorted(found.items())
                if v.startswith(incomplete) and v not in given]  # fmt: skip

    return shell_complete


# ---- hosts and tags ------------------------------------------------------------


def _tags(v: View) -> dict[str, str]:
    """Every tag of hosts, with those that have it."""
    return {t.name: f"tag of {' '.join(h.name for h in v.cfg.hosts.values() if t.name in h.tags) or 'no host'}"
            for t in v.cfg.model.tags("hosts")}  # fmt: skip


def _listed_tags(v: View) -> list[str]:
    """The tags that the host named by `add host` lists itself, without those they imply."""
    hosts = tomllib.loads(v.cfg.hosts_path.read_text()).get("hosts", {})
    return hosts.get(v.first("name"), {}).get("tags", [])


def _last_of_list(incomplete: str, found: dict[str, str]) -> Found:
    """The last term of a comma separated list, without those before it."""
    before, comma, _ = incomplete.rpartition(",")
    given = [t.strip() for t in before.split(",")]
    return [(before + comma + t, text) for t, text in found.items() if t not in given]


@completer
def complete_host(v: View, incomplete):
    """Hosts by name."""
    return [(h.name, h.destination) for h in v.cfg.hosts.values()]


@completer
def complete_this_host(v: View, incomplete):
    """Hosts, and their aliases."""
    return [(name, h.destination) for h in v.cfg.hosts.values() for name in (h.name, *h.aliases)]


@completer
def complete_web_host(v: View, incomplete):
    """Hosts with a front door that this one reaches, and itself."""
    return [(v.web.hostname, "this host"), *((p.name, p.ssh) for p in v.web.hosts.values())]


@completer
def complete_selector(v: View, incomplete):
    """The last term of a selector: a host or a tag."""
    before = re.match(r"(?:.*[\s,+!])?", incomplete, re.DOTALL)[0]
    terms = _tags(v) | {h.name: h.destination for h in v.cfg.hosts.values()}
    return [(before + t, text) for t, text in terms.items()]


@completer
def complete_tags(v: View, incomplete):
    """Tags, comma separated."""
    return _last_of_list(incomplete, _tags(v))


@completer
def complete_new_tag(v: View, incomplete):
    """Tags that the host does not list."""
    listed = _listed_tags(v)
    return [(t, text) for t, text in _tags(v).items() if t not in listed]


@completer
def complete_listed_tag(v: View, incomplete):
    """Tags that the host lists."""
    return [(t, None) for t in _listed_tags(v)]


# ---- units ---------------------------------------------------------------------


def _unit_files(incomplete: str) -> Found:
    """Units with a file in systemd's directories."""
    from dee.systemd import search_path
    from dee.units import UNIT_RE

    names = {p.name for d in search_path() if d.is_dir() for p in d.iterdir()
             if p.name.startswith(incomplete) and UNIT_RE.match(p.name) and "@." not in p.name}  # fmt: skip
    return [(n, None) for n in sorted(names)[:MAX_FILES]]


def _units(v: View, host: Host, incomplete: str, files: bool = True) -> Found:
    """What ``host`` runs, by manifest name; if none fits, by unit name."""
    spec = v.cfg.units
    found = [(u.name, f"{u.unit}, {u.keep}") for u in spec.for_host(host)]
    found += [(u, f"of {t.name}") for t in spec.tools_for_host(host) for u in t.units]
    if incomplete and not any(n.startswith(incomplete) for n, _ in found):
        found = [(u.unit, u.keep) for u in spec.for_host(host)]
        found += _unit_files(incomplete) if files else []
    return found


@completer
def complete_unit(v: View, incomplete):
    """Units of this host."""
    return _units(v, v.host, incomplete)


@completer
def complete_known_unit(v: View, incomplete):
    """Any unit in the manifest."""
    units = v.cfg.units.units.values()
    found = [(u.name, f"{u.unit}, {u.keep}") for u in units]
    if any(n.startswith(incomplete) for n, _ in found):
        return found
    return [(u.unit, u.keep) for u in units]


@completer
def complete_restart_unit(v: View, incomplete):
    """Units of this host; with --pending, those with a deferred change."""
    if not v.ctx.params.get("pending"):
        return _units(v, v.host, incomplete)
    from dee.sync import State

    return [(r.name, unit) for unit, r in State.load().units.items() if r.pending]


# ---- tunnels -------------------------------------------------------------------


def _links(v: View) -> Found:
    """This host's links."""
    return [(lk.name, f"{lk.keep}: {' '.join(lk.forward_args())}") for lk in v.cfg.tun.links(v.host)]


def _peer_links(v: View) -> Found:
    """The links to peers' front doors."""
    from dee.web.peers import link_name

    return [(link_name(p), "web front door") for p in v.web.hosts] if v.web.enabled else []


def _tunnels_and_links(v: View) -> Found:
    return [*((lk.tunnel.name, lk.tunnel.description) for lk in v.cfg.tun.links(v.host)), *_links(v)]


@completer
def complete_link(v: View, incomplete):
    return _links(v)


@completer
def complete_tun(v: View, incomplete):
    """Tunnels with a link from this host, and the links."""
    return _tunnels_and_links(v)


@completer
def complete_daemon_tun(v: View, incomplete):
    """The same, and links to web peers, which only the daemon knows."""
    return [*_peer_links(v), *_tunnels_and_links(v)]


@completer
def complete_tunnel(v: View, incomplete):
    """Tunnels of any host."""
    return [(t.name, t.description or f"{t.src} -> {t.dst}") for t in v.cfg.tun.tunnels.values()]


@completer
def complete_replaced_tunnel(v: View, incomplete):
    """A tunnel to --replace; else the name is new."""
    if not v.ctx.params.get("replace"):
        return []
    return [(t.name, t.description or f"{t.src} -> {t.dst}") for t in v.cfg.tun.tunnels.values()]


# ---- web -----------------------------------------------------------------------


def _services(v: View, managed: bool = False) -> Found:
    """The services offered here; ``managed``: only those that dee starts."""
    return [(s.name, f"started outside dee, at {s.connect}" if s.connect else "one instance" if s.singleton
             else f"for a directory with {s.marker}" if s.marker else "for a directory")
            for s in v.web.services.values() if s.managed or not managed]  # fmt: skip


def _instances(v: View, service: str | None) -> Found:
    from dee.web import instances

    return [(i.name, i.dir) for i in instances.registered(v.web) if service in (None, i.service)]


@completer
def complete_service(v: View, incomplete):
    return _services(v)


@completer
def complete_managed_service(v: View, incomplete):
    return _services(v, managed=True)


@completer
def complete_instance(v: View, incomplete):
    """Instances of the service given, registered or declared."""
    return _instances(v, v.first("service"))


def complete_directory(ctx: click.Context, param: click.Parameter, incomplete: str) -> list[CompletionItem]:
    """Left to the shell."""
    return [CompletionItem(incomplete, type="dir")]


# ---- logs ----------------------------------------------------------------------

LOG_KINDS = {"unit": "a unit's journal", "daemon": "the daemon", "tun": "a tunnel link", "web": "a web instance"}


def _log(v: View, incomplete: str) -> Found:
    """[KIND] and then its names, as `dee logs` takes them."""
    from dee.cli import KIND_ALIASES

    on, words = v.ctx.params.get("on"), v.ctx.params.get("names") or ()
    kind = KIND_ALIASES.get(words[0], words[0]) if words else None
    if kind in ("tun", "web", "daemon"):
        words = words[1:]
        if kind == "tun" and not words:
            return [*_peer_links(v), *_tunnels_and_links(v)]
        if kind == "web" and len(words) < 2:
            return _instances(v, words[0]) if words else _services(v, managed=True)
        return []
    host = v.cfg.hosts[on] if on else v.cfg.host()  # as logs does, whatever --host says
    kinds = {} if words else {k: h for k, h in LOG_KINDS.items() if k.startswith(incomplete)}
    units = [(n, h) for n, h in _units(v, host, incomplete, files=not on and not kinds) if n not in words]
    return [*units, *kinds.items()]


complete_log = completer(_log)

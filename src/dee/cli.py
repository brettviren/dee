"""The ``dee`` command line: ``dee VERB [KIND] [ARGS]``, thin wrappers over the library and the daemon.

Verbs: list, show, status, check, start, stop, restart, run, sync, install,
logs, add, remove, edit, draw, survey, completions.  Kinds: host, unit, tun, web, daemon.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import click

from dee import __version__, fleet, paths
from dee import config as config_mod
from dee import notify as notify_mod
from dee import status as status_mod
from dee import survey as survey_mod
from dee import sync as sync_mod
from dee.completers import (
    complete_daemon_tun,
    complete_directory,
    complete_host,
    complete_instance,
    complete_known_unit,
    complete_link,
    complete_listed_tag,
    complete_log,
    complete_managed_service,
    complete_new_tag,
    complete_replaced_tunnel,
    complete_restart_unit,
    complete_selector,
    complete_service,
    complete_tags,
    complete_this_host,
    complete_tun,
    complete_tunnel,
    complete_unit,
    complete_web_host,
)
from dee.completions import add_completions
from dee.config import ENV_CONFIG, ENV_HOST, ConfigError, Host, Manifest
from dee.daemon import client
from dee.systemd import Systemctl, conditions

log = logging.getLogger(__name__)
LEVELS = ("debug", "info", "warning", "error", "critical")
KIND_ALIASES = {"tunnel": "tun", "tunnels": "tun", "units": "unit", "hosts": "host", "services": "web",
                "instance": "web", "instances": "web"}  # fmt: skip


class Ctx:
    def __init__(self, cfg_path: Path | None, host: str | None):
        self.cfg_path = cfg_path
        self.host_name = host
        self._cfg: Manifest | None = None

    @property
    def path(self) -> Path:
        return self.cfg_path or config_mod.config_path()

    @property
    def cfg(self) -> Manifest:
        if self._cfg is None:
            try:
                self._cfg = config_mod.load(self.path)
            except ConfigError as e:
                raise click.ClickException(str(e)) from None
        return self._cfg

    @property
    def host(self) -> Host:
        return self.cfg.host(self.host_name)

    def systemctl(self) -> Systemctl:
        return Systemctl()

    def systemctl_for(self, host: Host) -> Systemctl:
        """systemctl --user on ``host``: directly if it is this host, else over ssh."""
        here = self.cfg.host().name
        if host.name == here:
            return self.systemctl()
        return Systemctl(runner=fleet.runner(host, local=here, timeout=60))

    def declared_host(self) -> Host:
        """This host, which must be in the manifest (acting on an unknown host would stop everything)."""
        h = self.host
        if not h.declared:
            raise click.ClickException(f"this host, {h.name}, is not in {self.cfg.hosts_path} (or use --host)")
        return h

    def web(self):
        try:
            return self.cfg.web.view(self.cfg, self.host)
        except ConfigError as e:
            raise click.ClickException(str(e)) from None

    def call(self, op: str, autostart: bool = True, **args):
        """Ask the daemon; start it if need be (with this manifest and host)."""
        try:
            return client.call(op, autostart=autostart, config=self.path, host=self.host_name, **args)
        except client.DaemonError as e:
            raise click.ClickException(str(e)) from None


pass_ctx = click.make_pass_decorator(Ctx)


class Group(click.Group):
    """A command group that accepts the kinds' plural and long names (tunnels, units, ...)."""

    def get_command(self, ctx: click.Context, name: str):
        return super().get_command(ctx, KIND_ALIASES.get(name, name))

    def resolve_command(self, ctx: click.Context, args: list[str]):
        if args:
            args = [KIND_ALIASES.get(args[0], args[0]), *args[1:]]
        return super().resolve_command(ctx, args)


def _setup_logging(level: str) -> None:
    fmt = "%(levelname)s %(name)s: %(message)s" if os.environ.get("JOURNAL_STREAM") else \
        "%(asctime)s dee[%(process)d] %(levelname)s %(name)s: %(message)s"  # fmt: skip
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(fmt))
    root = logging.getLogger("dee")
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    root.propagate = False


@click.group(cls=Group, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__)
@click.option("-c", "--config", "cfg_path", type=click.Path(path_type=Path), envvar=ENV_CONFIG,
              help="Manifest file [default: ~/.config/dee/config.toml].")  # fmt: skip
@click.option("--host", envvar=ENV_HOST, shell_complete=complete_this_host,
              help="Act as this host [default: found by hostname and login].")  # fmt: skip
@click.option("-l", "--log-level", type=click.Choice(LEVELS, case_sensitive=False), default="warning",
              envvar="DEE_LOG_LEVEL", show_default=True, help="Logging to stderr (the journal, under systemd).")
@click.pass_context
def cli(ctx: click.Context, cfg_path: Path | None, host: str | None, log_level: str) -> None:
    """What runs on each of your accounts, from one shared manifest.

    \b
    The manifest (~/.config/dee/config.toml, shared by vcsh) says what each
    host runs, chosen by selectors over the hosts and tags of
    ~/.config/hosts.toml:
      unit    systemd user units        [units], [tools], [foreign]
      tun     persistent ssh tunnels    [tun], [tunnels]
      web     a web front door to local web UIs, and their instances
              [web], [services], [instances]
    Selectors: NAME or TAG, a+b (and), !a (not), a,b (or), * (every host).

    \b
    One dee daemon per account keeps the tunnels up and runs the web front
    door and instances; `dee` starts it when needed (under systemd once
    `dee install` has run here).

    \b
    Commands are VERB [KIND] ...:
      dee list tun                 dee status
      dee start web maggie .       dee stop tun bnl
      dee show unit syncthing      dee logs daemon -f
    """
    _setup_logging(log_level)
    ctx.obj = Ctx(cfg_path, host)


def _table(rows: list[list[str]]) -> None:
    if not rows:
        return
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
    for r in rows:
        click.echo("  ".join([c.ljust(w) for c, w in zip(r, widths, strict=False)] + [r[-1]]).rstrip())


def _hosts(c: Ctx, names: tuple[str, ...], all_hosts: bool) -> list[Host]:
    """Hosts named on the command line (or all, or this one), each declared in the manifest."""
    if all_hosts:
        return list(c.cfg.hosts.values())
    if not names:
        return [c.declared_host()]
    if unknown := [n for n in names if n not in c.cfg.hosts]:
        raise click.ClickException(f"unknown host {', '.join(unknown)}; see `dee list hosts`")
    return [c.cfg.hosts[n] for n in names]


def _unit_name(c: Ctx, name: str) -> str:
    """A manifest name ([units.NAME]) as its unit; anything else as given."""
    u = c.cfg.units.find(name, c.host)
    return u.unit if u else name


def _exec(argv: list[str]) -> None:
    os.execvp(argv[0], argv)


def _web_resolve(c: Ctx, service: str, directory: str | None, name: str | None):
    """Service, project dir and instance name for SERVICE [DIR] [--name]."""
    from dee.web import instances
    from dee.web.names import DEFAULT_INSTANCE, NameError_

    cfg = c.web()
    try:
        svc = cfg.service(service)
        if svc.singleton and name and name != DEFAULT_INSTANCE:
            raise ConfigError(f"{service} has one instance; give no --name")
        if name and not directory:
            existing = instances.get(cfg, service, name)
            if existing:
                return cfg, svc, existing.dir, existing.name
        d = instances.resolve_dir(svc, directory)
        return cfg, svc, (str(d) if d else None), instances.choose_name(cfg, svc, d, name)
    except (ConfigError, NameError_) as e:
        raise click.ClickException(str(e)) from None


def _select_links(c: Ctx, names: tuple[str, ...]):
    try:
        return c.cfg.tun.select(list(names), c.host)
    except ConfigError as e:
        raise click.ClickException(str(e)) from None


# =========================================================================================
# list
# =========================================================================================


@cli.group("list", cls=Group, invoke_without_command=True)
@click.pass_context
def list_grp(ctx: click.Context) -> None:
    """List what the manifest configures: hosts, units, tunnels, web services.

    With no KIND, lists this host's units, tunnels and web services.
    `dee status` says what is running.
    """
    if ctx.invoked_subcommand is None:
        for name in ("unit", "tun", "web"):
            click.echo(f"---- {name}")
            ctx.invoke(list_grp.commands[name])


@list_grp.command("host")
@pass_ctx
def list_host(c: Ctx) -> None:
    """The hosts, their tags and ids; * marks this host."""
    cfg, here = c.cfg, c.host
    rows = [["", "HOST", "SSH", "ID", "TAGS"]]
    rows += [["*" if h.name == here.name else "", h.name, h.destination, "" if h.id is None else str(h.id),
              ",".join(h.tags)] for h in cfg.hosts.values()]  # fmt: skip
    _table(rows)
    if not here.declared:
        click.echo(f"(this host, {here.name}, is not in {cfg.hosts_path})", err=True)


@list_grp.command("unit")
@click.argument("host", required=False, shell_complete=complete_host)
@pass_ctx
def list_unit(c: Ctx, host: str | None) -> None:
    """The units selected for HOST [default: this host].

    A + after the unit name means it has a drop-in for this host (host_dropin).
    """
    cfg = c.cfg
    if host is not None and host not in cfg.hosts:
        raise click.ClickException(f"unknown host {host!r}; see `dee list hosts`")
    h = cfg.host(host or c.host_name)
    if not h.declared:
        click.echo(f"{h.name} is not in {cfg.hosts_path}: no units", err=True)
        return
    spec = cfg.units
    rows = [["NAME", "UNIT", "KEEP", "ON_CHANGE", "ON"]]
    for u in spec.for_host(h):
        mark = "+" if u.host_dropin else ""
        rows.append([u.name, u.unit + mark, u.keep, u.on_change, str(u.on)])
    click.echo(f"{h.name} ({','.join(h.tags) or 'no tags'}):")
    _table(rows)
    if spec.foreign:
        click.echo(f"foreign (not managed): {', '.join(spec.foreign)}")
    for t in spec.tools_for_host(h):
        click.echo(f"foreign {t.name} (dee runs its commands): {', '.join(t.units)}")


@list_grp.command("tun")
@click.option("-a", "--all", "every", is_flag=True, help="Links of every host, not just this one.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable.")
@pass_ctx
def list_tun(c: Ctx, every: bool, as_json: bool) -> None:
    """Tunnel links: TUNNEL.HOST, one ssh each, run on the `from` host."""
    spec, here = c.cfg.tun, c.host
    links = spec.all_links() if every else spec.links(here)
    rows = [{"link": lk.name, "from": lk.src.name, "to": lk.dst.name, "keep": lk.keep,
             "forwards": " ".join(lk.forward_args())} for lk in links]  # fmt: skip
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        what = "any host" if every else here.name + ("" if here.declared else " (not a declared host)")
        click.echo(f"no tunnels from {what}; see `dee add tun -h`")
        return
    cols = (["from"] if every else []) + ["link", "keep", "forwards"]
    _table([[k.upper() for k in cols]] + [[r[k] for k in cols] for r in rows])
    _warn_clashes(c)


def _warn_clashes(c: Ctx) -> None:
    for msg in c.cfg.tun.collisions():
        click.echo(f"warning: {msg}", err=True)


@list_grp.command("web")
@pass_ctx
def list_web(c: Ctx) -> None:
    """Web services offered here, and their declared and registered instances, with URLs."""
    from dee.web import instances
    from dee.web.names import DEFAULT_INSTANCE, url_for

    cfg = c.web()
    if not cfg.enabled:
        click.echo(f"no web front door on {cfg.hostname} ([web] on doesn't select it)")
        return
    rows = [["SERVICE", "INSTANCE", "URL", "DIR"]]
    seen: set[tuple[str, str]] = set()
    for inst in instances.registered(cfg):
        seen.add((inst.service, inst.name))
        rows.append([inst.service, inst.name, url_for(cfg.hostname, inst.service, inst.name, cfg.domain, cfg.port),
                     inst.dir or ""])  # fmt: skip
    for svc in sorted(cfg.services.values(), key=lambda s: s.name):
        if svc.singleton and (svc.name, DEFAULT_INSTANCE) in seen:
            continue
        if svc.singleton:
            rows.append([svc.name, DEFAULT_INSTANCE, url_for(cfg.hostname, svc.name, DEFAULT_INSTANCE, cfg.domain,
                                                             cfg.port), svc.connect or ""])  # fmt: skip
        elif not any(s == svc.name for s, _ in seen):
            rows.append([svc.name, "-", "(dee start web " + svc.name + " DIR)", ""])
    _table(rows)
    if cfg.hosts:
        click.echo("peers: " + ", ".join(sorted(cfg.hosts)))


# =========================================================================================
# show
# =========================================================================================


@cli.group("show", cls=Group)
def show_grp() -> None:
    """Show one thing in detail: a host, unit, tunnel, web service, or the config."""


@show_grp.command("host")
@click.argument("name", required=False, shell_complete=complete_host)
@pass_ctx
def show_host(c: Ctx, name: str | None) -> None:
    """A host: its tags, and what the manifest has it run [default: this host]."""
    cfg = c.cfg
    if name is not None and name not in cfg.hosts:
        raise click.ClickException(f"unknown host {name!r}; see `dee list hosts`")
    h = cfg.host(name or c.host_name)
    click.echo(f"{h.name}" + ("" if h.declared else f" (not in {cfg.hosts_path})"))
    click.echo(f"  ssh:     {h.destination}")
    click.echo(f"  tags:    {', '.join(h.tags) or '-'}")
    if h.id is not None:
        click.echo(f"  id:      {h.id}")
    if h.aliases:
        click.echo(f"  aliases: {', '.join(h.aliases)}")
    click.echo(f"  units:   {', '.join(u.name for u in cfg.units.for_host(h)) or '-'}")
    click.echo(f"  tunnels: {', '.join(lk.name for lk in cfg.tun.links(h)) or '-'}")
    if cfg.web.runs_on(h):
        v = cfg.web.view(cfg, h)
        click.echo(f"  web:     front door{f' on localhost:{v.port}' if v.port else ''}; services "
                   f"{', '.join(sorted(v.services))}; peers {', '.join(sorted(v.hosts)) or '-'}")  # fmt: skip
    else:
        click.echo("  web:     -")


@show_grp.command("unit")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_known_unit)
@pass_ctx
def show_unit(c: Ctx, names: tuple[str, ...]) -> None:
    """Units (manifest names or unit names): their entry and systemd's files for them."""
    for n in names:
        u = c.cfg.units.find(n, c.host) or next((x for x in c.cfg.units.units.values() if x.unit == n), None)
        if u is None:
            raise click.ClickException(f"no [units] entry {n!r}; see `dee list units`")
        click.echo(f"{u.name}: {u.unit}\n  on:        {u.on}\n  keep:      {u.keep}\n  on_change: {u.on_change}")
        if u.watch:
            click.echo(f"  watch:     {', '.join(u.watch)}")
        text = c.systemctl().cat(u.unit)
        click.echo("  " + "\n  ".join(text.rstrip().splitlines()) if text else "  (systemd has no such unit here)")


@show_grp.command("tun")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_tun)
@pass_ctx
def show_tun(c: Ctx, names: tuple[str, ...]) -> None:
    """Tunnels or links in detail: forwards, the ssh command, and the ssh alias."""
    from dee.tun import ssh

    for lk in _select_links(c, names):
        t = lk.tunnel
        click.echo(f"{lk.name}: {lk.src.name} -> {lk.dst.name} ({lk.dst.destination})")
        if t.description:
            click.echo(f"  {t.description}")
        click.echo(f"  keep:   {lk.keep}")
        for kind, spec in lk.forwards:
            click.echo(f"  {kind + ':':8}{spec}")
        click.echo(f"  ssh:    {shlex.join(ssh.tunnel_argv(lk, c.cfg.tun.settings))}")
        if blk := lk.alias_block():
            click.echo(f"  alias on {blk[0]}:\n" + "\n".join("    " + ln for ln in blk[1].splitlines()))


@show_grp.command("web")
@click.argument("service", shell_complete=complete_service)
@click.argument("directory", required=False, shell_complete=complete_directory)
@click.option("-n", "--name", shell_complete=complete_instance, help="Instance name.")
@click.option("--host", "on_host", shell_complete=complete_web_host,
              help="Host label for the URL (default: this host).")
@click.option("--url", "url_only", is_flag=True, help="Print only the URL.")
@pass_ctx
def show_web(c: Ctx, service: str, directory: str | None, name: str | None, on_host: str | None,
             url_only: bool) -> None:  # fmt: skip
    """A web service instance: its URL, directory and command (without starting it)."""
    from dee.web import instances
    from dee.web.names import DEFAULT_INSTANCE, url_for

    cfg = c.web()
    if on_host and not cfg.is_self(on_host):
        click.echo(url_for(on_host, service, name or DEFAULT_INSTANCE, cfg.domain, cfg.port))
        return
    cfg, svc, d, inst_name = _web_resolve(c, service, directory, name)
    url = url_for(cfg.hostname, service, inst_name, cfg.domain, cfg.port)
    if url_only:
        click.echo(url)
        return
    click.echo(f"{service} {inst_name}: {url}")
    click.echo(f"  dir:      {d or '-'}")
    if svc.connect:
        click.echo(f"  connect:  {svc.connect} (started outside dee)")
    else:
        inst = instances.get(cfg, service, inst_name) or instances.Instance(service, inst_name, d)
        click.echo(f"  command:  {shlex.join(instances.prepare_launch(cfg, inst, dry_run=True).argv)}")
        click.echo(f"  endpoint: {instances.endpoint(cfg, service, inst_name)}")
        state = "registered" if instances.get(cfg, service, inst_name) else "not registered"
        if instances.is_declared(cfg, service, inst_name):
            state = f"declared in {cfg.path}"
        click.echo(f"  record:   {state}")


@show_grp.command("config")
@pass_ctx
def show_config(c: Ctx) -> None:
    """The manifest in use, this host, and where dee keeps things."""
    cfg, h = c.cfg, c.host
    from dee.systemd import unit_dir

    click.echo(f"manifest:   {cfg.path}")
    click.echo(f"hosts file: {cfg.hosts_path}")
    click.echo(f"this host:  {h.name}" + ("" if h.declared else " (not declared)"))
    click.echo(f"units dir:  {unit_dir()}")
    click.echo(f"state:      {paths.state_dir()}")
    click.echo(f"control:    {paths.control_socket()} ({'live' if client.running() else 'no daemon'})")
    if cfg.web.runs_on(h):
        v = cfg.web.view(cfg, h)
        click.echo(f"front door: {v.front_socket}" + (f", http://localhost:{v.port}/" if v.port else ""))
    if cfg.tun.settings.ssh_include:
        click.echo(f"ssh alias:  {cfg.tun.settings.ssh_include} (Include it from ~/.ssh/config)")


# =========================================================================================
# status
# =========================================================================================


@cli.group("status", cls=Group, invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="The daemon's report, as JSON.")
@click.pass_context
def status_grp(ctx: click.Context, as_json: bool) -> None:
    """What is running: units (here or on other hosts), the daemon, tunnels and web instances.

    With no KIND, everything on this host.  Exits 1 if something has failed.
    """
    if ctx.invoked_subcommand is not None:
        return
    c: Ctx = ctx.obj
    if as_json:
        click.echo(json.dumps(_daemon_status(c), indent=2))
        return
    bad = _print_units(c, (), False, False)
    click.echo()
    st = _daemon_status(c)
    bad |= _print_daemon(st)
    if st:
        click.echo()
        _print_tun(st)
        click.echo()
        _print_web(st)
    if bad:
        sys.exit(1)


def _daemon_status(c: Ctx) -> dict | None:
    try:
        return client.call("status", autostart=False)
    except client.NotRunning:
        return None
    except client.DaemonError as e:
        raise click.ClickException(str(e)) from None


@status_grp.command("unit")
@click.argument("hosts", nargs=-1, shell_complete=complete_host)
@click.option("-a", "--all", "all_hosts", is_flag=True, help="Every host in the manifest.")
@click.option("--no-foreign", is_flag=True, help="Don't list the [foreign] units.")
@pass_ctx
def status_unit(c: Ctx, hosts: tuple[str, ...], all_hosts: bool, no_foreign: bool) -> None:
    """Per unit on HOSTS [default: this host]: keep mode, systemd state, pending changes.

    STATE is systemd's ActiveState/SubState; NOTE flags a deferred change
    (`dee restart unit --pending`), a program replaced since the unit started
    (only checked here; restart it to run the new one), a unit systemd can't
    find, or one never synced.  Other hosts are asked over ssh and need no
    dee; unreachable ones are reported as offline.  Exits 1 if a host is
    offline or a unit has failed.
    """
    if _print_units(c, hosts, all_hosts, no_foreign):
        sys.exit(1)


def _print_units(c: Ctx, hosts: tuple[str, ...], all_hosts: bool, no_foreign: bool) -> bool:
    targets = _hosts(c, hosts, all_hosts)
    results = fleet.each(targets, lambda h: status_mod.collect(c.cfg, h, c.systemctl_for(h), not no_foreign))
    bad = False
    for n, st in enumerate(results):
        if n:
            click.echo()
        bad |= _print_host_units(st, many=len(results) > 1)
    return bad


def _print_host_units(st: status_mod.HostStatus, many: bool) -> bool:
    """Print one host's units; True if it is offline or has failed units."""
    h = st.host
    title = f"{h.name} ({h.destination})" if many else h.name
    if not st.online:
        click.echo(f"{title}: offline ({st.why})")
        return True
    synced = "" if st.synced else ", never synced by dee"
    click.echo(f"{title}: graphical session {'active' if st.session else 'inactive'}{synced}")
    _table([["NAME", "UNIT", "KEEP", "STATE", "NOTE"]] + [[r.name, r.unit, r.keep, r.state, r.note] for r in st.rows])
    if st.stale:
        click.echo(f"managed but no longer selected (dee sync stops them): {', '.join(st.stale)}")
    if st.foreign:
        click.echo("foreign:")
        _table([[n, f"{i.active}/{i.sub}"] for n, i in st.foreign.items()])
    return bool(st.failed)


def _print_daemon(st: dict | None) -> bool:
    if st is None:
        click.echo(f"daemon: not running (no {paths.control_socket()}); `dee start daemon` starts it")
        return False
    up = time.time() - st["started"]
    from dee.tun.supervise import dur

    click.echo(f"daemon: pid {st['pid']}, up {dur(up)}, dee {st['version']}, host {st['host']}, manifest "
               f"{st['config']}")  # fmt: skip
    return False


def _print_tun(st: dict) -> None:
    rows = [["LINK", "KEEP", "STATE", "FORWARDS"]]
    notes: list[str] = []  # a state with a reason ("retry in 2m: why") is too long for the table
    for t in st["tunnels"]:
        state = t["state"]
        if ": " in state:
            notes.append(f"[{len(notes)}] {state}")
            state = f"[{len(notes) - 1}]"
        rows.append([t["link"], t["keep"], state, " ".join(t["forwards"])])
    if len(rows) == 1:
        click.echo("tunnels: none")
    else:
        click.echo(f"tunnels (graphical session {'active' if st['session'] else 'inactive'}):")
        _table(rows)
        for n in notes:
            click.echo(n)


def _print_web(st: dict) -> None:
    w = st["web"]
    if not w.get("enabled"):
        click.echo("web: no front door on this host")
        return
    if w.get("error"):
        click.echo(f"web: ERROR {w['error']}")
    if w.get("front") is None:
        return
    how = " (sockets from systemd)" if w.get("activated") else ""
    click.echo(f"web: front door {w['front']}" + (f", http://localhost:{w['port']}/" if w["port"] else "") + how)
    rows = [["SERVICE", "INSTANCE", "STATE", "URL", "DIR"]]
    for i in w.get("instances", []):
        rows.append([i["service"], i["instance"], "up" if i["up"] else "-", i["url"], i["dir"] or ""])
    if len(rows) > 1:
        _table(rows)
    hosts = w.get("hosts", [])
    if hosts:
        click.echo("peers: " + ", ".join(f"{h['host']} ({'up' if h['answers'] else 'tunnel, not answering' if h['tunnel'] else 'no tunnel'})" for h in hosts))  # noqa: E501


@status_grp.command("tun")
@click.option("--json", "as_json", is_flag=True)
@pass_ctx
def status_tun(c: Ctx, as_json: bool) -> None:
    """The daemon's tunnel links and their state."""
    st = _need_status(c)
    click.echo(json.dumps(st["tunnels"], indent=2)) if as_json else _print_tun(st)


@status_grp.command("web")
@click.option("--json", "as_json", is_flag=True)
@pass_ctx
def status_web(c: Ctx, as_json: bool) -> None:
    """The web front door, its instances (up or idle) and peers."""
    st = _need_status(c)
    click.echo(json.dumps(st["web"], indent=2)) if as_json else _print_web(st)


@status_grp.command("daemon")
@pass_ctx
def status_daemon(c: Ctx) -> None:
    """Whether the daemon runs, and its jobs."""
    st = _daemon_status(c)
    _print_daemon(st)
    if st and st["jobs"]:
        _table([["JOB", "PID", "STATE"]] + [[n, str(j["pid"]), "running" if j["running"] else f"exited {j['exit']}"]
                                           for n, j in st["jobs"].items()])  # fmt: skip


def _need_status(c: Ctx) -> dict:
    st = _daemon_status(c)
    if st is None:
        raise click.ClickException("the dee daemon is not running; `dee start daemon` starts it")
    return st


# =========================================================================================
# check
# =========================================================================================


@cli.command("check")
@pass_ctx
def check_cmd(c: Ctx) -> None:
    """Check the manifest and this host's setup: units, daemon, tunnels, ssh aliases."""
    from dee.tun import ssh

    cfg, here = c.cfg, c.host
    bad = 0

    def say(ok: bool | None, msg: str) -> None:
        nonlocal bad
        bad += ok is False
        click.echo(f"{'ok  ' if ok else 'warn' if ok is None else 'FAIL'}  {msg}")

    say(True, f"manifest {cfg.path}: {len(cfg.hosts)} hosts, {len(cfg.units.units)} units, "
              f"{len(cfg.tun.tunnels)} tunnels, {len(cfg.web.services)} web services")  # fmt: skip
    say(here.declared or None, f"this host is {here.name}" + ("" if here.declared else f", not in {cfg.hosts_path}"))
    clashes = cfg.tun.collisions()
    say(not clashes, "no two links listen on the same port of a host" if not clashes else "; ".join(clashes))
    try:
        cfg.web.view(cfg, here)
        say(True, "web config is good for this host")
    except ConfigError as e:
        say(False, f"web: {e}")
    if here.declared:
        p = sync_mod.plan(cfg, here, c.systemctl(), sync_mod.State.load())
        say(p.empty or None, "units match the manifest" if p.empty else
            "units differ from the manifest: see `dee sync -n`, then run `dee sync`")  # fmt: skip
        if p.deferred:
            say(None, f"deferred changes wait for a restart of {', '.join(p.deferred)}: "
                      "`dee restart unit --pending` (or restart them yourself, or log in again)")  # fmt: skip
        watching = c.systemctl().show([sync_mod.SYNC_PATH])[sync_mod.SYNC_PATH].running
        say(watching or None, "manifest changes are synced automatically" if watching else
            "manifest changes aren't synced automatically: run `dee install`")  # fmt: skip
    needs_daemon = bool(cfg.tun.links(here)) or cfg.web.runs_on(here)
    live = client.running()
    say(live or (None if needs_daemon else True), "the daemon is running" if live else
        "the daemon is not running" + (": `dee start daemon`" if needs_daemon else " (nothing here needs it)"))
    v = ssh.version(cfg.tun.settings.ssh)
    if cfg.tun.links(here):
        say(v >= (9, 4) or None, f"OpenSSH {v[0]}.{v[1]}" + ("" if v >= (9, 4) else
            " (before 9.4: no -P tag, so `Match tagged dee-tun*` won't apply)"))  # fmt: skip
    for lk in cfg.tun.links(here):
        if low := ssh.low_local_ports(lk):
            ok, _ = ssh.can_bind_low(cfg.tun.settings.ssh)
            ports = ", ".join(map(str, low))
            say(ok or False, f"{lk.name}: ssh can listen on local port(s) {ports}" if ok else
                f"{lk.name}: local port(s) {ports}: {ssh.low_port_hint(low, cfg.tun.settings.ssh)}")  # fmt: skip
        extra = ssh.config_forwards(cfg.tun.settings, lk.dst, ssh.tag(lk))
        say(not extra, f"{lk.name}: " + ("ssh config adds no forwards of its own" if not extra else
            "your ssh config adds forwards to it, which can make it fail: " + "; ".join(extra)))  # fmt: skip
    for block in cfg.tun.aliases_on(here):
        alias = block.splitlines()[1].split()[1]
        try:
            out = subprocess.run([cfg.tun.settings.ssh, "-G", alias], capture_output=True, text=True,
                                 timeout=20).stdout  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        ok = "hostname localhost" in out.splitlines()
        say(ok or None, f"ssh {alias} uses the tunnel" if ok else
            f"ssh {alias} doesn't use the tunnel: add `Include {cfg.tun.settings.ssh_include}` to ~/.ssh/config")
    old = [u for u in c.systemctl().list_units(["ssh-tun-*", "web-ui-*"])]
    say(not old or None, "no ssh-tun or web-ui units left" if not old else
        f"old ssh-tun/web-ui units are still here: {', '.join(old)} (see dee's README, 'Moving from ssh-tun and "
        "web-ui')")  # fmt: skip
    if bad:
        sys.exit(1)


# =========================================================================================
# start, stop, restart
# =========================================================================================


@cli.group("start", cls=Group)
def start_grp() -> None:
    """Start tunnels, web instances, units or the daemon."""


@cli.group("stop", cls=Group)
def stop_grp() -> None:
    """Stop tunnels, web instances, units or the daemon."""


@cli.group("restart", cls=Group)
def restart_grp() -> None:
    """Restart tunnels, web instances, units (or their deferred changes) or the daemon."""


def _echo_lines(lines: list[str]) -> None:
    for ln in lines:
        click.echo(ln)


@start_grp.command("tun")
@click.argument("names", nargs=-1, shell_complete=complete_daemon_tun)
@pass_ctx
def start_tun(c: Ctx, names: tuple[str, ...]) -> None:
    """Start links, or make running ones retry now.  No NAMES: every link that should be up.

    NAME is a tunnel (all its links from here), a link TUNNEL.HOST, or
    web.HOST (the link to a peer's web front door).  A link started by hand
    stays up whatever its keep, until `dee stop tun`.
    """
    _echo_lines(c.call("tun.start", names=list(names)))


@stop_grp.command("tun")
@click.argument("names", nargs=-1, shell_complete=complete_daemon_tun)
@click.option("-a", "--all", "every", is_flag=True, help="Every running link.")
@pass_ctx
def stop_tun(c: Ctx, names: tuple[str, ...], every: bool) -> None:
    """Stop links.  They stay stopped until `dee start tun` (or the daemon restarts)."""
    if not names and not every:
        raise click.UsageError("name tunnels or links, or give --all")
    try:
        _echo_lines(client.call("tun.stop", autostart=False, names=list(names) or None))
    except client.NotRunning:
        click.echo("the daemon is not running: no links are up")
    except client.DaemonError as e:
        raise click.ClickException(str(e)) from None


@restart_grp.command("tun")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_daemon_tun)
@pass_ctx
def restart_tun(c: Ctx, names: tuple[str, ...]) -> None:
    """Stop links and start them again (a new ssh connection)."""
    _echo_lines(c.call("tun.restart", names=list(names)))


@start_grp.command("web")
@click.argument("service", required=False, shell_complete=complete_service)
@click.argument("directory", required=False, shell_complete=complete_directory)
@click.option("-n", "--name", shell_complete=complete_instance,
              help="Instance name (default: derived from the directory).")
@click.option("--no-start", is_flag=True, help="Only register; the front door starts it on first visit.")
@click.option("--open", "open_", is_flag=True, help="Open the URL in a browser.")
@click.option("--print-socket", is_flag=True, help="Without SERVICE: print the front door's socket (for peers).")
@pass_ctx
def start_web(c: Ctx, service: str | None, directory: str | None, name: str | None, no_start: bool, open_: bool,
              print_socket: bool) -> None:  # fmt: skip
    """Start an instance of SERVICE for DIRECTORY, and print its URL.  No SERVICE: the front door.

    DIRECTORY defaults to the current one.  For a service with a marker (say
    .beads) the nearest directory at or above it holding the marker is used.
    Running it again for the same directory reuses the instance.  The
    instance is registered, so the front door starts it again on a visit.
    """
    if service is None:
        r = c.call("web.ensure")
        if print_socket:
            click.echo(r["front"])
        else:
            click.echo(f"front door: {r['front']}" + (f", http://localhost:{r['port']}/" if r["port"] else ""))
        return
    _, svc, d, inst_name = _web_resolve(c, service, directory, name)
    r = c.call("web.start", service=service, name=inst_name, dir=d, start=not no_start)
    click.echo(r["url"])
    if not r["managed"] and not r["up"]:
        click.echo(f"note: {service} is not running at {r['connect']}; dee does not start it", err=True)
    if open_:
        import webbrowser

        webbrowser.open(r["url"])


@stop_grp.command("web")
@click.argument("service", shell_complete=complete_service)
@click.argument("directory", required=False, shell_complete=complete_directory)
@click.option("-n", "--name", shell_complete=complete_instance, help="Instance name.")
@click.option("--forget", is_flag=True, help="Also remove its registration.")
@pass_ctx
def stop_web(c: Ctx, service: str, directory: str | None, name: str | None, forget: bool) -> None:
    """Stop an instance (given like for start: by DIRECTORY or --name)."""
    _, _, _, inst_name = _web_resolve(c, service, directory, name)
    try:
        r = client.call("web.stop", autostart=False, service=service, name=inst_name, forget=forget)
    except client.NotRunning:
        r = {"stopped": False, "forgot": False, "declared": False}
        if forget:
            from dee.web import instances

            r["forgot"] = instances.forget(c.web(), service, inst_name)
    except client.DaemonError as e:
        raise click.ClickException(str(e)) from None
    msg = "stopped" if r["stopped"] else "was not running"
    if r["forgot"]:
        msg += ", forgotten"
    if forget and r["declared"]:
        msg += f" (still declared in {c.cfg.path})"
    click.echo(f"{service} {inst_name}: {msg}")


@restart_grp.command("web")
@click.argument("service", shell_complete=complete_service)
@click.argument("directory", required=False, shell_complete=complete_directory)
@click.option("-n", "--name", shell_complete=complete_instance, help="Instance name.")
@pass_ctx
def restart_web(c: Ctx, service: str, directory: str | None, name: str | None) -> None:
    """Stop an instance and start it again."""
    _, _, d, inst_name = _web_resolve(c, service, directory, name)
    try:
        c.call("web.stop", service=service, name=inst_name)
    except click.ClickException as e:
        if "no instance" not in str(e):
            raise
    click.echo(c.call("web.start", service=service, name=inst_name, dir=d)["url"])


def _systemctl_units(c: Ctx, verb: str, names: tuple[str, ...]) -> None:
    sysctl = c.systemctl()
    bad = False
    for n in names:
        unit = _unit_name(c, n)
        r = sysctl.run(verb, "--", unit, check=False)
        if r.returncode:
            bad = True
            click.echo(f"error: {verb} {unit}: {(r.stderr or r.stdout).strip()}", err=True)
        elif verb != "stop" and (info := sysctl.show([unit])[unit]).condition_unmet and not info.running:
            # systemctl exits 0 when a condition skips the start
            bad = True
            unmet = "; ".join(conditions(sysctl.cat(unit))) or "see `systemctl --user status`"
            click.echo(f"error: {verb} {unit}: not started, a condition is not met: {unmet}", err=True)
        else:
            click.echo(f"{verb} {unit}")
    if bad:
        sys.exit(1)


@start_grp.command("unit")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_unit)
@pass_ctx
def start_unit(c: Ctx, names: tuple[str, ...]) -> None:
    """Start units (manifest names or unit names) with systemctl --user."""
    _systemctl_units(c, "start", names)


@stop_grp.command("unit")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_unit)
@pass_ctx
def stop_unit(c: Ctx, names: tuple[str, ...]) -> None:
    """Stop units.  `keep = "always"` ones start again with the next `dee sync` or login."""
    _systemctl_units(c, "stop", names)


def _report(out: sync_mod.Outcome) -> None:
    for line in out.done:
        click.echo(line)
    for line in out.errors:
        click.echo(f"error: {line}", err=True)
    if out.errors:
        sys.exit(1)


@restart_grp.command("unit")
@click.argument("names", nargs=-1, shell_complete=complete_restart_unit)
@click.option("--pending", is_flag=True, help="Restart units with a deferred change (all, or NAMES).")
@pass_ctx
def restart_unit(c: Ctx, names: tuple[str, ...], pending: bool) -> None:
    """Restart units; with --pending, apply deferred changes now (on_change = "defer")."""
    if pending:
        out = sync_mod.apply_pending(c.systemctl(), sync_mod.State.load(), list(names))
        if not out.done and not out.errors:
            click.echo("nothing pending")
        _report(out)
        return
    if not names:
        raise click.UsageError("name units, or give --pending")
    _systemctl_units(c, "restart", names)


@start_grp.command("daemon")
@pass_ctx
def start_daemon(c: Ctx) -> None:
    """Start the daemon (under systemd if `dee install` set it up here), unless it runs."""
    if client.running():
        click.echo("the daemon is running")
        return
    try:
        how = client.start_daemon(c.path, c.host_name)
    except client.DaemonError as e:
        raise click.ClickException(str(e)) from None
    click.echo("started the daemon" + (" (dee.service)" if how == "systemd" else
                                       f"; its log is {paths.log_dir() / 'daemon.log'}"))  # fmt: skip


@stop_grp.command("daemon")
def stop_daemon() -> None:
    """Stop the daemon, and with it every tunnel and web instance.

    Under systemd, the next `dee` command, browser visit or peer starts it again.
    """
    click.echo("stopped the daemon" if client.stop_daemon() else "the daemon was not running")


@restart_grp.command("daemon")
@pass_ctx
def restart_daemon(c: Ctx) -> None:
    """Restart the daemon (to run a new dee): tunnels reconnect, instances start on their next visit."""
    client.stop_daemon()
    try:
        client.start_daemon(c.path, c.host_name)
    except client.DaemonError as e:
        raise click.ClickException(str(e)) from None
    click.echo("restarted the daemon")


# =========================================================================================
# run (in the foreground)
# =========================================================================================


@cli.group("run", cls=Group)
def run_grp() -> None:
    """Run something in the foreground: the daemon, one link, an instance, a file server."""


@run_grp.command("daemon")
@pass_ctx
def run_daemon(c: Ctx) -> None:
    """The dee daemon (dee.service runs this).  SIGHUP rereads the manifest."""
    from dee.daemon import server

    c.cfg  # noqa: B018 - fail now on a bad manifest
    try:
        server.run(c.path, c.host_name)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from None


@run_grp.command("tun")
@click.argument("link", shell_complete=complete_link)
@pass_ctx
def run_tun(c: Ctx, link: str) -> None:
    """Keep LINK up in the foreground (to debug it; stop the daemon's copy first).

    \b
    After a failure it waits backoff_min (10s), doubling each time up to
    backoff_max (15m); a connection that lasted stable_after (60s) resets
    that.  All attempts on this host, by every link, are also spaced at
    least attempt_gap (5s) apart.  Nothing can make it retry faster than
    every 5s.  SIGUSR1 retries now; SIGHUP rereads the manifest.
    """
    import signal

    from dee.tun.supervise import Supervisor

    try:
        c.cfg.tun.link(link, c.host)
    except KeyError:
        raise click.ClickException(f"no link {link!r} from {c.host.name}; see `dee list tun`") from None
    state = {"cfg": c.cfg}

    def resolve():
        try:
            state["cfg"] = config_mod.load(c.path)
        except ConfigError:
            if state.get("ran"):
                raise
        state["ran"] = True
        m = state["cfg"]
        try:
            return m.tun.settings, m.tun.link(link, m.host(c.host_name))
        except KeyError:
            return None

    sup = Supervisor(link, resolve, spec=lambda: state["cfg"].tun)
    signal.signal(signal.SIGTERM, lambda *_: sup.stop())
    signal.signal(signal.SIGINT, lambda *_: sup.stop())
    signal.signal(signal.SIGUSR1, lambda *_: sup.kick())
    signal.signal(signal.SIGHUP, lambda *_: sup.reload())
    sys.exit(sup.run())


@run_grp.command("web")
@click.argument("service", shell_complete=complete_managed_service)
@click.argument("directory", required=False, shell_complete=complete_directory)
@click.option("-n", "--name", shell_complete=complete_instance, help="Instance name.")
@pass_ctx
def run_web(c: Ctx, service: str, directory: str | None, name: str | None) -> None:
    """Run an instance in the foreground (for debugging its command)."""
    from dee.web import instances

    cfg, svc, d, inst_name = _web_resolve(c, service, directory, name)
    if not svc.managed:
        raise click.ClickException(f"{service} is started outside dee (connect = {svc.connect!r}); run it there")
    if instances.is_up(cfg, service, inst_name):
        raise click.ClickException(f"{service} {inst_name} is already running")
    inst = instances.get(cfg, service, inst_name) or instances.Instance(service, inst_name, d, time.time())
    launch = instances.prepare_launch(cfg, inst)
    click.echo(f"$ {shlex.join(launch.argv)}", err=True)
    from dee.web.names import url_for

    click.echo(f"  {url_for(cfg.hostname, service, inst_name, cfg.domain, cfg.port)}", err=True)
    if launch.cwd:
        os.chdir(launch.cwd)
    try:
        os.execvpe(launch.argv[0], launch.argv, {**os.environ, **launch.env})
    except OSError as e:
        raise click.ClickException(f"{launch.argv[0]}: {e.strerror}") from None


@run_grp.command("files")
@click.argument("directory", default=".", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("-s", "--socket", "socket_path", type=click.Path(dir_okay=False, path_type=Path),
              help="Listen on this Unix socket.")  # fmt: skip
@click.option("-p", "--port", type=int, help="Listen on 127.0.0.1:PORT instead (0: any free port).")
def run_files(directory: Path, socket_path: Path | None, port: int | None) -> None:
    """Serve DIRECTORY's files (the built-in web service 'files' runs this).

    Usually you want `dee start web files [DIR]`, which runs this on the
    instance's socket and gives the tree a URL.  A directory shows its
    index.html, else a listing.
    """
    from dee.web import fileserver as fs

    if (socket_path is None) == (port is None):
        raise click.UsageError("give one of --socket or --port")
    try:
        fs.serve(directory, socket_path, port)
    except OSError as e:
        raise click.ClickException(str(e)) from None


# =========================================================================================
# sync, install
# =========================================================================================


@cli.command("sync")
@click.option("-n", "--dry-run", is_flag=True, help="Only show what would be done; exit 1 if anything would be.")
@pass_ctx
def sync_cmd(c: Ctx, dry_run: bool) -> None:
    """Make this host's systemd user units (and ssh aliases) match the manifest.

    Writes dee-always.target, dee-session.target, the daemon's units and
    drop-ins under ~/.local/share/systemd/user, runs daemon-reload when
    needed, stops units no longer selected, starts selected ones that are
    inactive, and applies each changed unit's on_change policy.  Running it
    again changes nothing.  The daemon picks up tunnel and web changes itself.
    """
    h, sysctl = c.declared_host(), c.systemctl()
    if dry_run:
        p = sync_mod.plan(c.cfg, h, sysctl, sync_mod.State.load())
        _print_plan(p)
        if not p.empty:
            sys.exit(1)
        return
    with sync_mod.locked():
        state = sync_mod.State.load()
        p = sync_mod.plan(c.cfg, h, sysctl, state)
        for line in (ln for ln in p.lines() if ln.startswith(("warning:", "note:"))):
            click.echo(line, err=True)
        if not p.empty:
            out = sync_mod.execute(c.cfg, p, sysctl, state)
            notify_mod.emit(notify_mod.SYNC_EVENT, h.name, notify_mod.sync_data(h.name, c.cfg.path, out))
            _report(out)


def _print_plan(p: sync_mod.Plan) -> None:
    lines = p.lines()
    if p.empty:
        click.echo(f"{p.host.name}: up to date")
    for line in lines:
        click.echo(line, err=line.startswith(("warning:", "note:")))


@cli.command("install")
@click.option("--no-sync", is_flag=True, help="Only add the vcsh hooks; don't run `dee sync`.")
@click.pass_context
def install_cmd(ctx: click.Context, no_sync: bool) -> None:
    """Set this account up: git hooks in each vcsh repo, then `dee sync`.

    The sync writes dee-sync.path, which runs `dee sync` again whenever the
    manifest, a file in ~/.config/systemd/user or a unit's `watch` file
    changes, and the daemon's units (dee.service, dee.socket, dee-web.socket)
    where it has work.  The hooks (post-merge, post-checkout, post-rewrite)
    cover what the path unit can't see, such as drop-in directories changed
    by a pull.  Safe to repeat.
    """
    c: Ctx = ctx.obj
    c.declared_host()
    repos = sync_mod.vcsh_repos()
    if not repos:
        click.echo("warning: no vcsh repos found ($VCSH_REPO_D or ~/.config/vcsh/repo.d); no hooks added", err=True)
    out = sync_mod.install_hooks(repos)
    for line in out.done:
        click.echo(line)
    for line in out.errors:
        click.echo(f"warning: {line}", err=True)
    if not no_sync:
        ctx.invoke(sync_cmd, dry_run=False)


@cli.command("notify-failed", hidden=True)
@click.argument("unit")
@pass_ctx
def notify_failed_cmd(c: Ctx, unit: str) -> None:
    """Report that UNIT failed (run by dee-notify@UNIT.service, the OnFailure= of managed units)."""
    h = c.host
    data = {"host": h.name, **notify_mod.failure(c.systemctl(), unit)}
    log.warning("%s failed on %s: result=%s status=%s", unit, h.name, data["result"], data["status"])
    notify_mod.emit(notify_mod.FAILED_EVENT, unit, data)
    if c.cfg.units.notify.email:
        notify_mod.mail(c.cfg.units.notify.email, unit)


# =========================================================================================
# logs
# =========================================================================================


@cli.command("logs")
@click.argument("names", nargs=-1, shell_complete=complete_log)
@click.option("--on", "on", metavar="HOST", shell_complete=complete_host,
              help="Units only: read the journal on HOST, over ssh.")
@click.option("-f", "--follow", is_flag=True, help="Keep printing new entries.")
@click.option("-n", "--lines", default="50", show_default=True, help="How many recent entries.")
@click.option("-S", "--since", help="Units and daemon: entries since this time (journalctl syntax: today, -1h).")
@pass_ctx
def logs_cmd(c: Ctx, names: tuple[str, ...], on: str | None, follow: bool, lines: str,
             since: str | None) -> None:  # fmt: skip
    """Show logs: of units (the journal), the daemon, a tunnel link, or a web instance.

    \b
    dee logs                       dee's own units (dee-sync, dee-pending)
    dee logs unit syncthing        a unit's journal (manifest or unit name)
    dee logs daemon                the daemon (its journal, or its log file)
    dee logs tun bnl.hierocles     a link (TUNNEL.HOST; web.HOST for a peer)
    dee logs web maggie xero       a web instance's output (SERVICE [INSTANCE])
    """
    from dee.daemon.procs import log_file

    kind = "unit"
    if names and KIND_ALIASES.get(names[0], names[0]) in ("unit", "daemon", "tun", "web"):
        kind, names = KIND_ALIASES.get(names[0], names[0]), names[1:]
    tail = ["tail", "-n", lines, *(["-F"] if follow else [])]
    if kind == "tun":
        if len(names) != 1:
            raise click.UsageError("name one link, TUNNEL.HOST (see `dee status tun`)")
        name = names[0]
        if "." not in name:
            links = [lk.name for lk in _select_links(c, (name,))]
            if len(links) != 1:
                raise click.UsageError(f"{name} has links {', '.join(links)}: name one")
            name = links[0]
        return _exec([*tail, str(log_file(f"tun/{name}"))])
    if kind == "web":
        if not names or len(names) > 2:
            raise click.UsageError("give SERVICE [INSTANCE]")
        from dee.web.names import DEFAULT_INSTANCE

        return _exec([*tail, str(log_file(f"web/{names[0]}/{names[1] if len(names) > 1 else DEFAULT_INSTANCE}"))])
    journal = ["journalctl", "--user", "-n", lines, *(["-f"] if follow else []),
               *(["--since", since] if since else [])]  # fmt: skip
    if kind == "daemon":
        if client.systemd_units_installed():
            return _exec([*journal, "-u", sync_mod.DAEMON_SERVICE])
        return _exec([*tail, str(paths.log_dir() / "daemon.log")])
    units = [_unit_name(c, u) for u in names] or [sync_mod.SYNC_SERVICE, sync_mod.PENDING_SERVICE]
    for n in units:
        journal += ["-u", n]
    host = c.cfg.hosts.get(on) if on else c.cfg.host()
    if on and host is None:
        raise click.ClickException(f"unknown host {on!r}; see `dee list hosts`")
    if host.name != c.cfg.host().name:
        journal = fleet.argv(host, [*journal, "--no-pager"])
    _exec(journal)


# =========================================================================================
# add, remove, edit (the manifest)
# =========================================================================================


def _edited(c: Ctx, doc, hosts: bool = False) -> None:
    from dee import edit

    try:
        c._cfg = (edit.save_hosts if hosts else edit.save)(c.path, doc)
    except ConfigError as e:
        raise click.ClickException(f"not saved: {e}") from None
    click.echo(f"saved {c._cfg.hosts_path if hosts else c.path}")
    _warn_clashes(c)


def _vars(values: tuple[str, ...]) -> dict:
    out = {}
    for v in values:
        k, sep, expr = v.partition("=")
        if not sep:
            raise click.BadParameter(f"{v!r}: want NAME=EXPR", param_hint="--var")
        out[k.strip()] = expr.strip()
    return out


@cli.group("add", cls=Group)
def add_grp() -> None:
    """Add a tunnel to the manifest, or a host to the hosts file (keeping comments and layout)."""


@cli.group("remove", cls=Group)
def remove_grp() -> None:
    """Remove tunnels from the manifest, or a host from the hosts file."""


@add_grp.command("tun")
@click.argument("name", shell_complete=complete_replaced_tunnel)
@click.option("-f", "--from", "src", required=True, shell_complete=complete_selector,
              help='Hosts that run it: names and tags, e.g. "home+seat".')
@click.option("-t", "--to", "dst", required=True, shell_complete=complete_selector,
              help="Hosts it connects to, same syntax.")
@click.option("-L", "--local", multiple=True, help="Forward as for ssh -L (repeatable); {placeholders} allowed.")
@click.option("-R", "--remote", multiple=True, help="Forward as for ssh -R (repeatable).")
@click.option("-D", "--dynamic", multiple=True, help="SOCKS forward as for ssh -D (repeatable).")
@click.option("-k", "--keep", type=click.Choice(["always", "session", "manual"]), default="manual",
              show_default=True, help="always: from the daemon's start; session: with your graphical session; "
              "manual: `dee start tun`.")  # fmt: skip
@click.option("--var", "vars_", multiple=True, metavar="NAME=EXPR", help='e.g. "port=22000 + 10*to_id + from_id".')
@click.option("-d", "--description", default="")
@click.option("--replace", is_flag=True, help="Replace an existing tunnel of this name.")
@pass_ctx
def add_tun(c: Ctx, name, src, dst, local, remote, dynamic, keep, vars_, description, replace) -> None:
    """Add a tunnel rule.  The daemon applies it within seconds.

    \b
    dee add tun gitea-home -f haiku -t work+desktop -R 2222:localhost:22 -k always
    dee add tun mail -f seat -t hierocles -L 1993:localhost:993 -L 1143:localhost:143
    """
    from dee import edit

    doc = edit.load_doc(c.path)
    try:
        edit.set_tunnel(doc, name, {"description": description, "from": src, "to": dst, "keep": keep,
                                    "vars": _vars(vars_), "local": list(local), "remote": list(remote),
                                    "dynamic": list(dynamic)}, replace)  # fmt: skip
    except ConfigError as e:
        raise click.ClickException(str(e)) from None
    _edited(c, doc)


@remove_grp.command("tun")
@click.argument("names", nargs=-1, required=True, shell_complete=complete_tunnel)
@pass_ctx
def remove_tun(c: Ctx, names: tuple[str, ...]) -> None:
    """Remove tunnel rules (the daemon stops their links)."""
    from dee import edit

    doc = edit.load_doc(c.path)
    try:
        for n in names:
            edit.remove_tunnel(doc, n)
    except ConfigError as e:
        raise click.ClickException(str(e)) from None
    _edited(c, doc)


@add_grp.command("host")
@click.argument("name", shell_complete=complete_host)
@click.option("-t", "--tag", "add_tags", multiple=True, shell_complete=complete_new_tag,
              help="Add a tag (repeatable).")
@click.option("-u", "--untag", multiple=True, shell_complete=complete_listed_tag,
              help="Remove a tag (repeatable).")
@click.option("--tags", shell_complete=complete_tags, help="Set all tags, comma separated.")
@click.option("--id", "id_", type=int, help="Number for port arithmetic (from_id, to_id).")
@click.option("--no-id", is_flag=True, help="Remove the id.")
@click.option("--ssh", "dest", help="ssh destination [default: NAME, or ACCOUNT@NAME].")
@pass_ctx
def add_host(c: Ctx, name, add_tags, untag, tags, id_, no_id, dest) -> None:
    """Add a host, or change its tags, id or ssh destination, in the hosts file.

    Other tools use that file too.  Only the tags the host itself lists change,
    not those that they imply.

    \b
    dee add host haiku --tags home,desktop,seat --id 1
    dee add host wcgpu0 -t gpu
    """
    from dee import edit

    doc = edit.load_doc(edit.hosts_path())
    try:
        edit.set_host(doc, name, tags=[t.strip() for t in tags.split(",") if t.strip()] if tags is not None
                      else None, add=add_tags, remove=untag, id=id_, clear_id=no_id, ssh=dest)  # fmt: skip
    except ConfigError as e:
        raise click.ClickException(str(e)) from None
    _edited(c, doc, hosts=True)


@remove_grp.command("host")
@click.argument("name", shell_complete=complete_host)
@pass_ctx
def remove_host(c: Ctx, name: str) -> None:
    """Remove a host from the hosts file.  Other tools use that too; only dee's manifest is checked."""
    from dee import edit

    doc = edit.load_doc(edit.hosts_path())
    try:
        edit.remove_host(doc, name)
    except ConfigError as e:
        raise click.ClickException(str(e)) from None
    _edited(c, doc, hosts=True)


@cli.command("edit")
@pass_ctx
def edit_cmd(c: Ctx) -> None:
    """Edit the manifest in $EDITOR, then check it."""
    click.edit(filename=str(c.path))
    try:
        c._cfg = config_mod.load(c.path)
    except ConfigError as e:
        raise click.ClickException(f"{e}\n(the file is saved; fix it with `dee edit`)") from None
    _warn_clashes(c)
    click.echo("ok; the daemon and dee-sync.path pick up the change")


# =========================================================================================
# draw, survey
# =========================================================================================


@cli.command("draw")
@click.argument("tunnels", nargs=-1, shell_complete=complete_tunnel)
@click.option("-o", "--output", type=click.Path(path_type=Path),
              help="Write a .png, .pdf, .svg or .dot file [default: DOT on stdout].")  # fmt: skip
@click.option("-T", "--format", "fmt", type=click.Choice(["png", "pdf", "svg", "dot"]),
              help="Format, if not the file's suffix.")  # fmt: skip
@click.option("-g", "--group", "groups", multiple=True, metavar="TAG[,TAG]", shell_complete=complete_tags,
              help="Box hosts with these tags together, e.g. -g home,work.")  # fmt: skip
@click.option("--all-hosts", is_flag=True, help="Also show hosts no tunnel touches.")
@click.option("--labels", is_flag=True, help="Label each arrow with its tunnel and -L/-R.")
@pass_ctx
def draw_cmd(c: Ctx, tunnels: tuple[str, ...], output: Path | None, fmt: str | None, groups, all_hosts: bool,
             labels: bool) -> None:  # fmt: skip
    """Draw the tunnels of every host (needs GraphViz's `dot`).

    Hosts are boxes listing their ports; arrows go from where a forward
    listens to the service it leads to, one color per tunnel.  Name
    TUNNELS to draw only those.

    \b
    dee draw -o tunnels.pdf -g home,work
    """
    from dee.tun import viz

    for t in tunnels:
        if t not in c.cfg.tun.tunnels:
            raise click.ClickException(f"no tunnel {t!r}")
    tags = [t.strip() for g in groups for t in g.split(",") if t.strip()]
    dot = viz.to_dot(c.cfg.tun, list(tunnels), tags, all_hosts, labels)
    if output is None and fmt in (None, "dot"):
        click.echo(dot, nl=False)
        return
    if output is None:
        raise click.UsageError("-T png/pdf/svg needs -o FILE")
    try:
        viz.render(dot, output, fmt)
    except (ValueError, RuntimeError) as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"wrote {output}")


@cli.command("survey")
@click.argument("hosts", nargs=-1, shell_complete=complete_host)
@click.option("-a", "--all", "all_hosts", is_flag=True, help="Every host in the manifest.")
@click.option("--long", "long_", is_flag=True, help="Every fact, one host at a time.")
@pass_ctx
def survey_cmd(c: Ctx, hosts: tuple[str, ...], all_hosts: bool, long_: bool) -> None:
    """Preflight HOSTS [default: this host]: what each account has for user services.

    Reports the user manager's state, linger, journal persistence, running
    supervisord, active crontab lines, dee and dee-sync.path, the graphical
    session, failed user units, the manager's DISPLAY and SSH_AUTH_SOCK, and
    which of vcsh uv dee messnet syncthing are missing.  Read only; the host
    needs nothing of dee.
    """
    here = c.cfg.host().name
    results = fleet.each(_hosts(c, hosts, all_hosts), lambda h: survey_mod.survey(h, here))
    if long_:
        for n, sv in enumerate(results):
            click.echo(("\n" if n else "") + f"{sv.host.name} ({sv.host.destination}):")
            if not sv.online:
                click.echo(f"  offline: {sv.why}")
            for k, v in sv.facts.items():
                click.echo(f"  {k}: {v}")
        return
    rows = [["HOST", *(t for t, _ in survey_mod.COLUMNS)]]
    for sv in results:
        if not sv.online:
            rows.append([sv.host.name, "offline", *[""] * (len(survey_mod.COLUMNS) - 2), sv.why])
        else:
            rows.append([sv.host.name, *(sv.get(k) for _, k in survey_mod.COLUMNS)])
    _table(rows)


add_completions(cli, "dee")


def main() -> None:
    cli(prog_name="dee")

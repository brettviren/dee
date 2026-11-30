"""The ``dee`` command line: thin wrappers over dee.config, dee.units and dee.fleet."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import click

from dee import __version__, fleet
from dee import config as config_mod
from dee import notify as notify_mod
from dee import status as status_mod
from dee import survey as survey_mod
from dee import sync as sync_mod
from dee.config import ENV_CONFIG, ENV_HOST, ConfigError, Host, Manifest
from dee.systemd import Systemctl

log = logging.getLogger(__name__)
LEVELS = ("debug", "info", "warning", "error", "critical")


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
        here = config_mod.local_hostname()
        if host.name == here:
            return self.systemctl()
        return Systemctl(runner=fleet.runner(host, local=here, timeout=60))

    def declared_host(self) -> Host:
        """This host, which must be in the manifest (acting on an unknown host would stop everything)."""
        h = self.host
        if not h.declared:
            raise click.ClickException(f"this host, {h.name}, is not in {self.cfg.path} (or use --host)")
        return h


pass_ctx = click.make_pass_decorator(Ctx)


def _setup_logging(level: str) -> None:
    fmt = "%(levelname)s %(name)s: %(message)s" if os.environ.get("JOURNAL_STREAM") else \
        "%(asctime)s dee[%(process)d] %(levelname)s %(name)s: %(message)s"  # fmt: skip
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(fmt))
    root = logging.getLogger("dee")
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    root.propagate = False


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__)
@click.option(
    "-c",
    "--config",
    "cfg_path",
    type=click.Path(path_type=Path),
    envvar=ENV_CONFIG,
    help="Manifest file [default: ~/.config/dee/config.toml].",
)
@click.option("--host", envvar=ENV_HOST, help="Act as this host [default: short hostname].")
@click.option(
    "-l",
    "--log-level",
    type=click.Choice(LEVELS, case_sensitive=False),
    default="warning",
    envvar="DEE_LOG_LEVEL",
    show_default=True,
    help="Logging to stderr (the journal, under systemd).",
)
@click.pass_context
def cli(ctx: click.Context, cfg_path: Path | None, host: str | None, log_level: str) -> None:
    """Manage what runs on each of your accounts from one shared manifest.

    The manifest (~/.config/dee/config.toml, shared by vcsh) lists hosts with
    tags, and systemd user units with a host selector saying where each runs.
    Selectors: NAME or TAG, a+b (and), !a (not), a,b (or), * (every host).
    """
    _setup_logging(log_level)
    ctx.obj = Ctx(cfg_path, host)


# ---- looking ----------------------------------------------------------------------


def _table(rows: list[list[str]]) -> None:
    if not rows:
        return
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
    for r in rows:
        click.echo("  ".join([c.ljust(w) for c, w in zip(r, widths, strict=False)] + [r[-1]]).rstrip())


@cli.command("hosts")
@pass_ctx
def hosts_cmd(c: Ctx) -> None:
    """List the manifest's hosts and their tags; * marks this host."""
    cfg, here = c.cfg, c.host
    rows = [["", "HOST", "SSH", "TAGS"]]
    rows += [["*" if h.name == here.name else "", h.name, h.destination, ",".join(h.tags)] for h in cfg.hosts.values()]
    _table(rows)
    if not here.declared:
        click.echo(f"(this host, {here.name}, is not in {cfg.path})", err=True)


@cli.command("show")
@click.argument("host", required=False)
@pass_ctx
def show_cmd(c: Ctx, host: str | None) -> None:
    """Show the units selected for HOST [default: this host].

    A + after the unit name means the manifest has a per-host override for it.
    """
    cfg = c.cfg
    if host is not None and host not in cfg.hosts:
        raise click.ClickException(f"unknown host {host!r}; see `dee hosts`")
    h = cfg.host(host or c.host_name)
    if not h.declared:
        click.echo(f"{h.name} is not in {cfg.path}: no units", err=True)
        return
    spec = cfg.units
    rows = [["NAME", "UNIT", "KEEP", "ON_CHANGE", "ON"]]
    for u in spec.for_host(h):
        mark = "+" if spec.override(h.name, u.name) else ""
        rows.append([u.name, u.unit + mark, u.keep, u.on_change, str(u.on)])
    click.echo(f"{h.name} ({','.join(h.tags) or 'no tags'}):")
    _table(rows)
    if spec.foreign:
        click.echo(f"foreign (not managed): {', '.join(spec.foreign)}")
    for t in spec.tools_for_host(h):
        click.echo(f"foreign {t.name} (dee runs its commands): {', '.join(t.units)}")


# ---- systemd -------------------------------------------------------------------------


def _report(out: sync_mod.Outcome) -> None:
    for line in out.done:
        click.echo(line)
    for line in out.errors:
        click.echo(f"error: {line}", err=True)
    if out.errors:
        sys.exit(1)


@cli.command("sync")
@click.option("-n", "--dry-run", is_flag=True, help="Only show what would be done (as `dee diff`).")
@pass_ctx
def sync_cmd(c: Ctx, dry_run: bool) -> None:
    """Make this host's systemd user units match the manifest.

    Writes dee-always.target, dee-session.target and drop-ins under
    ~/.local/share/systemd/user, runs daemon-reload when needed, stops units no
    longer selected, starts selected ones that are inactive, and applies each
    changed unit's on_change policy.  Running it again changes nothing.
    """
    h, sysctl = c.declared_host(), c.systemctl()
    if dry_run:
        _print_plan(sync_mod.plan(c.cfg, h, sysctl, sync_mod.State.load()))
        return
    with sync_mod.locked():
        state = sync_mod.State.load()
        p = sync_mod.plan(c.cfg, h, sysctl, state)
        for line in (ln for ln in p.lines() if ln.startswith("warning:")):
            click.echo(line, err=True)
        if not p.empty:
            out = sync_mod.execute(c.cfg, p, sysctl, state)
            notify_mod.emit(notify_mod.SYNC_EVENT, h.name, notify_mod.sync_data(h.name, c.cfg.path, out))
            _report(out)


def _print_plan(p: sync_mod.Plan) -> None:
    lines = p.lines()
    if not lines:
        click.echo(f"{p.host.name}: up to date")
    for line in lines:
        click.echo(line, err=line.startswith("warning:"))


@cli.command("diff")
@pass_ctx
def diff_cmd(c: Ctx) -> None:
    """Show what `dee sync` would do, without doing it.  Exits 1 if it would do something."""
    p = sync_mod.plan(c.cfg, c.declared_host(), c.systemctl(), sync_mod.State.load())
    _print_plan(p)
    if not p.empty:
        sys.exit(1)


@cli.command("status")
@click.argument("hosts", nargs=-1)
@click.option("-a", "--all", "all_hosts", is_flag=True, help="Every host in the manifest.")
@click.option("--no-foreign", is_flag=True, help="Don't list the [foreign] units.")
@pass_ctx
def status_cmd(c: Ctx, hosts: tuple[str, ...], all_hosts: bool, no_foreign: bool) -> None:
    """Per unit on HOSTS [default: this host]: keep mode, systemd state, pending changes.

    STATE is systemd's ActiveState/SubState; NOTE flags a deferred change
    (`dee apply --pending`), a program replaced since the unit started (only
    checked here; restart it to run the new one), a unit systemd can't find,
    or one never synced.  Other hosts are asked over ssh and need no dee;
    unreachable ones are reported as offline.  Exits 1 if a host is offline or
    a unit has failed.
    """
    targets = _hosts(c, hosts, all_hosts)
    results = fleet.each(targets, lambda h: status_mod.collect(c.cfg, h, c.systemctl_for(h), not no_foreign))
    bad = False
    for n, st in enumerate(results):
        if n:
            click.echo()
        bad |= _print_status(st, many=len(results) > 1)
    if bad:
        sys.exit(1)


def _hosts(c: Ctx, names: tuple[str, ...], all_hosts: bool) -> list[Host]:
    """Hosts named on the command line (or all, or this one), each declared in the manifest."""
    if all_hosts:
        return list(c.cfg.hosts.values())
    if not names:
        return [c.declared_host()]
    if unknown := [n for n in names if n not in c.cfg.hosts]:
        raise click.ClickException(f"unknown host {', '.join(unknown)}; see `dee hosts`")
    return [c.cfg.hosts[n] for n in names]


def _print_status(st: status_mod.HostStatus, many: bool) -> bool:
    """Print one host's status; True if it is offline or has failed units."""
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


@cli.command("install")
@click.option("--no-sync", is_flag=True, help="Only add the vcsh hooks; don't run `dee sync`.")
@click.pass_context
def install_cmd(ctx: click.Context, no_sync: bool) -> None:
    """Set this account up: git hooks in each vcsh repo, then `dee sync`.

    The sync writes dee-sync.path, which runs `dee sync` again whenever the
    manifest, a file in ~/.config/systemd/user or a unit's `watch` file
    changes.  The hooks (post-merge, post-checkout, post-rewrite) cover what
    the path unit can't see, such as drop-in directories changed by a pull.
    Safe to repeat.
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


@cli.command("apply")
@click.option("--pending", is_flag=True, required=True, help="Restart units with a deferred change.")
@click.argument("units", nargs=-1)
@pass_ctx
def apply_cmd(c: Ctx, pending: bool, units: tuple[str, ...]) -> None:
    """Run deferred restarts now, for UNITS (manifest names or unit names) or all."""
    out = sync_mod.apply_pending(c.systemctl(), sync_mod.State.load(), list(units))
    if not out.done and not out.errors:
        click.echo("nothing pending")
    _report(out)


# ---- fleet -------------------------------------------------------------------------


@cli.command("survey")
@click.argument("hosts", nargs=-1)
@click.option("-a", "--all", "all_hosts", is_flag=True, help="Every host in the manifest.")
@click.option("--long", "long_", is_flag=True, help="Every fact, one host at a time.")
@pass_ctx
def survey_cmd(c: Ctx, hosts: tuple[str, ...], all_hosts: bool, long_: bool) -> None:
    """Preflight HOSTS [default: this host]: what each account has for user services.

    Reports the user manager's state, linger, journal persistence, running
    supervisord, active crontab lines, dee and dee-sync.path, the graphical
    session, failed user units, the manager's DISPLAY and SSH_AUTH_SOCK, and
    which of vcsh uv dee ssh-tun web-ui messnet syncthing are missing.  Read
    only; the host needs nothing of dee.
    """
    here = config_mod.local_hostname()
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


@cli.command("logs")
@click.option("--on", "on", metavar="HOST", help="Read the journal on HOST, over ssh [default: this host].")
@click.option("-f", "--follow", is_flag=True, help="Keep printing new entries.")
@click.option("-n", "--lines", default="50", show_default=True, help="How many recent entries.")
@click.option("-S", "--since", help="Entries since this time (journalctl syntax: today, -1h, 2026-11-26 08:00).")
@click.argument("units", nargs=-1)
@pass_ctx
def logs_cmd(c: Ctx, on: str | None, follow: bool, lines: str, since: str | None, units: tuple[str, ...]) -> None:
    """Show the user journal of UNITS (manifest names or unit names) [default: dee's own units].

    Runs journalctl --user here, or over ssh with --on HOST.
    """
    names = [_unit_name(c, u) for u in units] or [sync_mod.SYNC_SERVICE, sync_mod.PENDING_SERVICE]
    cmd = ["journalctl", "--user", "-n", lines, *(["-f"] if follow else []), *(["--since", since] if since else [])]
    for n in names:
        cmd += ["-u", n]
    here = config_mod.local_hostname()
    host = c.cfg.hosts.get(on) if on else c.cfg.host(here)
    if on and host is None:
        raise click.ClickException(f"unknown host {on!r}; see `dee hosts`")
    if host.name != here:
        cmd = fleet.argv(host, [*cmd, "--no-pager"], here)
    _exec(cmd)


def _exec(argv: list[str]) -> None:
    os.execvp(argv[0], argv)


def _unit_name(c: Ctx, name: str) -> str:
    """A manifest name ([units.NAME]) as its unit; anything else as given."""
    u = c.cfg.units.units.get(name)
    return u.unit if u else name


def main() -> None:
    cli(prog_name="dee")

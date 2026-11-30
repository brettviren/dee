"""The systemd domain of the manifest: which user units run where, and how.

[units.syncthing]
unit = "syncthing.service"      # default: <name>.service
on = "*"                        # host selector (dee.select)
keep = "always"                 # always | session | manual | masked
on_change = "restart"           # none | reload | restart | defer
dropin = '''...'''              # host-neutral drop-in dee writes for it
watch = ["%h/.config/foo.toml"] # files whose change triggers on_change

[overrides.haiku.backup]        # per host, per [units.*] entry
dropin = '''...'''

[foreign]                       # written by other tools; reported, never touched
units = ["ssh-tun-*", "web-ui-*", "messnet.service"]

[foreign.myweb]                 # a tool that installs its own units: dee runs its commands
on = "home"                     # host selector
units = ["myweb-sync.timer"]    # the units it leaves active; start runs while any is not
start = "myweb setup systemd --sync && systemctl --user daemon-reload && systemctl --user start myweb-sync.timer"
stop = "systemctl --user stop myweb-sync.timer"   # when the host stops being selected (optional)

[notify]                        # what happens when a managed unit fails (dee-notify@.service)
on_failure = true               # add OnFailure=dee-notify@%n.service to managed units
email = "bv"                    # also mail with systemd_email (default: no mail)
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

from dee.config import ConfigError, Host, check_name, opt_str, selector, str_list
from dee.select import Selector

SECTIONS = ("units", "overrides", "foreign", "notify")
NOTIFY_KEYS = {"on_failure", "email"}
KEEPS = ("always", "session", "manual", "masked")
ON_CHANGE = ("none", "reload", "restart", "defer")
UNIT_KEYS = {"unit", "on", "keep", "on_change", "dropin", "watch"}
TOOL_KEYS = {"on", "units", "start", "stop"}
UNIT_TYPES = ("service", "timer", "path", "socket", "target", "mount", "automount", "slice", "scope")
UNIT_RE = re.compile(r"^[A-Za-z0-9:_.\\@-]+\.(" + "|".join(UNIT_TYPES) + r")$")


@dataclass
class Unit:
    name: str  # the manifest key
    unit: str  # the systemd unit name
    on: Selector
    keep: str = "always"
    on_change: str = "none"
    dropin: str | None = None
    watch: list[str] = field(default_factory=list)


@dataclass
class Override:
    host: str
    unit: str  # a [units.*] key
    dropin: str


@dataclass
class Tool:
    """A foreign tool that sets up its own units: dee runs ``start`` where it is selected, ``stop`` where not."""

    name: str
    on: Selector
    units: list[str]  # unit names; the tool is up when all of them are active
    start: str  # sh -c; must be safe to repeat
    stop: str | None = None


@dataclass
class Notify:
    on_failure: bool = True
    email: str | None = None


@dataclass
class UnitsSpec:
    units: dict[str, Unit] = field(default_factory=dict)
    overrides: dict[tuple[str, str], Override] = field(default_factory=dict)  # (host, unit name)
    foreign: list[str] = field(default_factory=list)  # globs of unit names
    tools: dict[str, Tool] = field(default_factory=dict)  # [foreign.NAME]
    notify: Notify = field(default_factory=Notify)

    def for_host(self, host: Host) -> list[Unit]:
        """The units ``host`` runs, in manifest order."""
        return [u for u in self.units.values() if host.matches(u.on)]

    def override(self, host: str, unit: str) -> Override | None:
        return self.overrides.get((host, unit))

    def tools_for_host(self, host: Host) -> list[Tool]:
        return [t for t in self.tools.values() if host.matches(t.on)]

    @property
    def foreign_globs(self) -> list[str]:
        """Every foreign unit name or glob: the plain [foreign] ones and those of the [foreign.NAME] tools."""
        return list(dict.fromkeys([*self.foreign, *(u for t in self.tools.values() for u in t.units)]))

    def is_foreign(self, unit: str) -> bool:
        return any(fnmatch.fnmatchcase(unit, g) for g in self.foreign_globs)


def choice(d: dict, key: str, choices: tuple[str, ...], default: str, where: str) -> str:
    v = d.get(key, default)
    if v not in choices:
        raise ConfigError(f"{where}: {key} must be one of {', '.join(choices)}, got {v!r}")
    return v


def parse_unit(name: str, d, where: str, hosts: dict[str, Host]) -> Unit:
    check_name(name, where)
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a table, got {d!r}")
    if unknown := set(d) - UNIT_KEYS:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(UNIT_KEYS))})")
    if "on" not in d:
        raise ConfigError(f'{where}: needs `on`, a host selector (use "*" for every host)')
    unit = opt_str(d, "unit", where) or f"{name}.service"
    if not UNIT_RE.match(unit):
        raise ConfigError(f"{where}: unit {unit!r} is not a unit name like NAME.{{{','.join(UNIT_TYPES[:4])},...}}")
    return Unit(name, unit, selector(d["on"], f"{where} on", hosts), choice(d, "keep", KEEPS, "always", where),
                choice(d, "on_change", ON_CHANGE, "none", where), opt_str(d, "dropin", where),
                str_list(d, "watch", where))  # fmt: skip


def parse_tool(name: str, d, where: str, hosts: dict[str, Host]) -> Tool:
    check_name(name, where)
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a table, got {d!r} (the only plain key of [foreign] is units)")
    if unknown := set(d) - TOOL_KEYS:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(TOOL_KEYS))})")
    if "on" not in d:
        raise ConfigError(f'{where}: needs `on`, a host selector (use "*" for every host)')
    names = str_list(d, "units", where)
    if not names:
        raise ConfigError(f"{where}: needs `units`, the units the tool leaves active")
    start = opt_str(d, "start", where)
    if start is None:
        raise ConfigError(f"{where}: needs `start`, a shell command that sets the tool up and starts its units")
    return Tool(name, selector(d["on"], f"{where} on", hosts), names, start, opt_str(d, "stop", where))


def parse(data: dict, hosts: dict[str, Host]) -> UnitsSpec:
    """The systemd sections of a parsed manifest, checked against its hosts."""
    raw = data.get("units", {})
    if not isinstance(raw, dict):
        raise ConfigError("[units] must be a table of tables")
    units = {name: parse_unit(name, d, f"[units.{name}]", hosts) for name, d in raw.items()}

    overrides = {}
    raw = data.get("overrides", {})
    if not isinstance(raw, dict):
        raise ConfigError("[overrides] must be a table: [overrides.HOST.UNIT]")
    for host, per in raw.items():
        if host not in hosts:
            raise ConfigError(f"[overrides.{host}]: {host} is not a declared host")
        if not isinstance(per, dict):
            raise ConfigError(f"[overrides.{host}]: expected tables [overrides.{host}.UNIT]")
        for name, d in per.items():
            where = f"[overrides.{host}.{name}]"
            if name not in units:
                raise ConfigError(f"{where}: {name} is not a [units.*] entry")
            if not isinstance(d, dict) or set(d) != {"dropin"} or not isinstance(d["dropin"], str):
                raise ConfigError(f"{where}: needs exactly one key, dropin, a string")
            if not hosts[host].matches(units[name].on):
                raise ConfigError(f"{where}: {name} is not selected on {host} (on = {units[name].on})")
            overrides[(host, name)] = Override(host, name, d["dropin"])

    raw = data.get("foreign", {})
    if not isinstance(raw, dict):
        raise ConfigError("[foreign]: expected a table")
    foreign = str_list(raw, "units", "[foreign]")
    tools = {name: parse_tool(name, d, f"[foreign.{name}]", hosts) for name, d in raw.items() if name != "units"}
    spec = UnitsSpec(units, overrides, foreign, tools)
    for u in units.values():
        if spec.is_foreign(u.unit):
            raise ConfigError(f"[units.{u.name}]: {u.unit} matches a [foreign] glob; dee can't also manage it")
    raw = data.get("notify", {})
    if not isinstance(raw, dict) or set(raw) - NOTIFY_KEYS:
        raise ConfigError(f"[notify]: allowed keys are {', '.join(sorted(NOTIFY_KEYS))}")
    if not isinstance(raw.get("on_failure", True), bool):
        raise ConfigError("[notify]: on_failure must be true or false")
    spec.notify = Notify(raw.get("on_failure", True), opt_str(raw, "email", "[notify]"))
    return spec

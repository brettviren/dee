"""The systemd domain of the manifest: which user units run where, and how.

[units.syncthing]
unit = "syncthing.service"      # default: <name>.service
on = "*"                        # host selector
keep = "always"                 # always | session | manual | masked
on_change = "restart"           # none | reload | restart | defer
dropin = '''...'''              # host-neutral drop-in dee writes for it
watch = ["%h/.config/foo.toml"] # files whose change triggers on_change
tags = ["emacs"]                # it takes what it does not say itself from these

[unit_tags.emacs]
on_change = "defer"

[[override]]                    # any of these keys, on some hosts
on = "haiku"
units = ["backup"]
host_dropin = '''...'''         # a second drop-in, beside `dropin`

[foreign]                       # written by other tools; reported, never touched
units = ["ssh-tun-*", "web-ui-*", "messnet.service"]

[tools.myweb]                   # a tool that installs its own units: dee runs its commands
on = "home"                     # host selector
active = ["myweb-sync.timer"]   # the units it leaves active; start runs while any is not
start = "myweb setup systemd --sync && systemctl --user daemon-reload && systemctl --user start myweb-sync.timer"
stop = "systemctl --user stop myweb-sync.timer"   # when the host stops being selected (optional)

[notify]                        # what happens when a managed unit fails (dee-notify@.service)
on_failure = true               # add OnFailure=dee-notify@%n.service to managed units
email = "bv"                    # also mail with systemd_email (default: no mail)
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from teli import Field, Kind, Model

from dee.config import NAMES, ConfigError, Host, opt_str, per_host, str_list, text

NOTIFY_KEYS = {"on_failure", "email"}
UNIT_TYPES = ("service", "timer", "path", "socket", "target", "mount", "automount", "slice", "scope")
UNIT_RE = re.compile(r"^[A-Za-z0-9:_.\\@-]+\.(" + "|".join(UNIT_TYPES) + r")$")
KINDS = (
    Kind("units", tags="unit_tags", roles={"on": "hosts"}, names=NAMES, fields={
        "unit": str,
        "keep": Field(default="always", choices=("always", "session", "manual", "masked")),
        "on_change": Field(default="none", choices=("none", "reload", "restart", "defer")),
        "dropin": str,
        "host_dropin": str,
        "watch": Field(list, []),
    }),
    Kind("tools", roles={"on": "hosts"}, names=NAMES, fields={"active": Field(list, []), "start": str, "stop": str}),
)  # fmt: skip
SETTINGS = ("foreign", "notify")


@dataclass
class Unit:
    name: str  # the manifest key
    unit: str  # the systemd unit name
    on: str
    keep: str = "always"
    on_change: str = "none"
    dropin: str | None = None
    host_dropin: str | None = None
    watch: list[str] = field(default_factory=list)


@dataclass
class Tool:
    """A foreign tool that sets up its own units: dee runs ``start`` where it is selected, ``stop`` where not."""

    name: str
    on: str
    units: list[str]  # unit names; the tool is up when all of them are active
    start: str  # sh -c; must be safe to repeat
    stop: str | None = None


@dataclass
class Notify:
    on_failure: bool = True
    email: str | None = None


@dataclass
class UnitsSpec:
    units: dict[str, Unit]  # as declared, before any [[override]]
    tools: dict[str, Tool]
    units_on: dict[str, list[Unit]]  # by host, with its final values
    tools_on: dict[str, list[Tool]]
    foreign: list[str] = field(default_factory=list)  # globs of unit names
    notify: Notify = field(default_factory=Notify)

    def for_host(self, host: Host) -> list[Unit]:
        """The units ``host`` runs, in manifest order."""
        return self.units_on.get(host.name, [])

    def find(self, name: str, host: Host) -> Unit | None:
        """A unit by its manifest key: as ``host`` has it, else as declared."""
        return next((u for u in self.for_host(host) if u.name == name), self.units.get(name))

    def tools_for_host(self, host: Host) -> list[Tool]:
        return self.tools_on.get(host.name, [])

    @property
    def foreign_globs(self) -> list[str]:
        """Every foreign unit name or glob: the plain [foreign] ones and those of the [tools]."""
        tools = [*self.tools.values(), *(t for ts in self.tools_on.values() for t in ts)]
        return list(dict.fromkeys([*self.foreign, *(u for t in tools for u in t.units)]))

    def is_foreign(self, unit: str) -> bool:
        return any(fnmatch.fnmatchcase(unit, g) for g in self.foreign_globs)


def _unit(name: str, on, v: Mapping) -> Unit:
    unit = v["unit"] or f"{name}.service"
    if not UNIT_RE.match(unit):
        raise ConfigError(f"[units.{name}]: unit {unit!r} is not a unit name like "
                          f"NAME.{{{','.join(UNIT_TYPES[:4])},...}}")  # fmt: skip
    return Unit(name, unit, text(on), v["keep"], v["on_change"], v["dropin"], v["host_dropin"], v["watch"])


def _tool(name: str, on, v: Mapping) -> Tool:
    if not v["active"]:
        raise ConfigError(f"[tools.{name}]: needs `active`, the units the tool leaves active")
    if not v["start"]:
        raise ConfigError(f"[tools.{name}]: needs `start`, a shell command that sets the tool up and starts its units")
    return Tool(name, text(on), v["active"], v["start"], v["stop"])


def build(model: Model, hosts: dict[str, Host]) -> UnitsSpec:
    """The systemd part of a loaded manifest."""
    made = {kind: ({e.name: make(e.name, e["on"], e.values) for e in model.entities(kind)},
                   per_host(model, kind, lambda p, make=make: make(p.name, p.entity["on"], p.values)))
            for kind, make in (("units", _unit), ("tools", _tool))}  # fmt: skip
    raw = model.settings.get("foreign", {})
    if not isinstance(raw, dict) or set(raw) - {"units"}:
        raise ConfigError("[foreign]: the only key is units; a tool with commands is a [tools.NAME]")
    foreign = str_list(raw, "units", "[foreign]")
    raw = model.settings.get("notify", {})
    if not isinstance(raw, dict) or set(raw) - NOTIFY_KEYS:
        raise ConfigError(f"[notify]: allowed keys are {', '.join(sorted(NOTIFY_KEYS))}")
    if not isinstance(raw.get("on_failure", True), bool):
        raise ConfigError("[notify]: on_failure must be true or false")
    notify = Notify(raw.get("on_failure", True), opt_str(raw, "email", "[notify]"))
    (units, units_on), (tools, tools_on) = made["units"], made["tools"]
    spec = UnitsSpec(units, tools, units_on, tools_on, foreign, notify)
    for u in (*units.values(), *(u for us in units_on.values() for u in us)):
        if spec.is_foreign(u.unit):
            raise ConfigError(f"[units.{u.name}]: {u.unit} is a [foreign] unit or a tool's; dee can't also manage it")
    return spec

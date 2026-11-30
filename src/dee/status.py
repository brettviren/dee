"""What the selected units are doing on a host, here or over ssh.

Remote hosts need nothing of dee installed: everything comes from
``systemctl --user show`` and dee's state file, read through
:class:`dee.systemd.Systemctl` with a :func:`dee.fleet.runner`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from dee.config import Host, Manifest
from dee.sync import State
from dee.systemd import SESSION_TARGET, Systemctl, UnitInfo

READ_STATE = 'cat "${DEE_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/dee}/units.json" 2>/dev/null || true'


@dataclass
class Row:
    name: str
    unit: str
    keep: str
    state: str
    note: str


@dataclass
class HostStatus:
    host: Host
    online: bool = True
    why: str = ""  # why it is offline
    session: bool = False
    synced: bool = False  # dee has a state file there
    rows: list[Row] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)  # managed, no longer selected
    foreign: dict[str, UnitInfo] = field(default_factory=dict)

    @property
    def failed(self) -> list[Row]:
        return [r for r in self.rows if r.state.startswith("failed")]


def note(i: UnitInfo, rec, check_binary: bool) -> str:
    if i.load == "masked":
        return "masked"
    if rec and rec.keep == "masked":
        return "not masked yet"
    if i.load == "not-found":
        return "missing"
    if rec and rec.pending:
        return "pending"
    if check_binary and i.binary_newer:
        return "binary newer"
    return "not synced" if rec is None else ""


def read_state(sysctl: Systemctl) -> tuple[State, object | None]:
    """dee's state on the host sysctl talks to, and the raw result (None when local)."""
    if sysctl.local:
        return State.load(), None
    r = sysctl.runner(["sh", "-c", READ_STATE])
    return State.parse(r.stdout if r.returncode == 0 else ""), r


def collect(cfg: Manifest, host: Host, sysctl: Systemctl, foreign: bool = True) -> HostStatus:
    st = HostStatus(host)
    state, raw = read_state(sysctl)
    if raw is not None and getattr(raw, "offline", False):
        st.online, st.why = False, raw.why
        return st
    st.synced = bool(state.units)
    units = cfg.units.for_host(host)
    info = sysctl.show([u.unit for u in units] + [SESSION_TARGET])
    st.session = info[SESSION_TARGET].running
    for u in units:
        i = info[u.unit]
        why = note(i, state.units.get(u.unit), sysctl.local)
        st.rows.append(Row(u.name, u.unit, u.keep, f"{i.active}/{i.sub}", why))
    selected = {u.unit for u in units}
    st.stale = [n for n in state.units if n not in selected]
    if foreign and cfg.units.foreign_globs:
        st.foreign = sysctl.list_units(cfg.units.foreign_globs)
    return st

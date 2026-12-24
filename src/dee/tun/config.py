"""The tunnel domain of the manifest: ``[tun]`` settings and ``[tunnels.NAME]`` rules.

Each host starts the tunnels whose ``from`` selector matches it.  A rule
and one destination host make a *link*, ``TUNNEL.HOST``: one ssh process,
kept up by the dee daemon.  ``[[override]]`` and ``[[exclude]]`` can single out
links by ``from`` and ``to``.

    [hosts.haiku]                   # in hosts.toml
    tags = ["home", "desktop", "seat"]
    id = 1                          # for port arithmetic, see vars

    [tunnels.syncthing]
    from = "home+seat"              # every host tagged both home and seat
    to = "work+desktop"
    keep = "always"                 # always | session | manual
    vars = { port = "22000 + 10*to_id + from_id" }
    local = ["{port}:localhost:22000"]
    remote = ["{port}:localhost:22000"]

    [tun]                           # settings for every link (all optional)
    backoff_min = 10.0
"""

from __future__ import annotations

import ast
import hashlib
import operator
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from teli import Entity, Field, Kind, Model

from dee.config import NAMES, ConfigError, Host, text

FORWARDS = (("local", "-L"), ("remote", "-R"), ("dynamic", "-D"))
KINDS = (
    Kind("tunnels", roles={"from": "hosts", "to": "hosts"}, names=NAMES, fields={
        "keep": Field(default="manual", choices=("always", "session", "manual")),
        "description": Field(object, ""),
        **{kind: Field(list, []) for kind, _ in FORWARDS},
        "vars": Field(dict, {}),
        "reclaim": bool,  # default: as [tun] says
        "ssh_options": Field(list, []),
        "alias": dict,
    }),
)  # fmt: skip
SETTINGS = ("tun",)
# No setting can make dee try to connect more often than this, on any
# link or across all of them: bursts of failed ssh logins get the client's
# whole network blocked by some sites' intrusion detection.
FLOOR = 5.0


# ---- settings -----------------------------------------------------------------


@dataclass
class Settings:
    backoff_min: float = 10.0  # first wait after a failure
    backoff_max: float = 900.0  # waits double up to this
    backoff_factor: float = 2.0
    stable_after: float = 60.0  # a connection up this long resets the backoff
    attempt_gap: float = FLOOR  # between any two connection attempts on this host
    connect_timeout: int = 30
    alive_interval: int = 30  # ServerAliveInterval
    alive_count: int = 3  # ServerAliveCountMax
    ssh: str = "ssh"
    ssh_options: list[str] = field(default_factory=list)
    ssh_include: str = "~/.ssh/config.dee"  # generated Host aliases; "" for none
    reclaim: bool = True

    @classmethod
    def from_dict(cls, d: dict) -> Settings:
        s = cls()
        known = set(cls.__dataclass_fields__)
        for k, v in d.items():
            if k not in known:
                raise ConfigError(f"[tun]: unknown key {k!r}")
            want = type(getattr(s, k))
            if want is float and isinstance(v, int) and not isinstance(v, bool):
                v = float(v)
            if not isinstance(v, want) or (want is int and isinstance(v, bool)):
                raise ConfigError(f"[tun] {k}: expected {want.__name__}, got {v!r}")
            setattr(s, k, v)
        for k in ("backoff_min", "backoff_max", "attempt_gap"):
            if getattr(s, k) < FLOOR:
                raise ConfigError(f"[tun] {k} must be at least {FLOOR:g} seconds")
        if s.backoff_factor < 1:
            raise ConfigError("[tun] backoff_factor must be at least 1")
        if s.backoff_max < s.backoff_min:
            raise ConfigError("[tun] backoff_max is less than backoff_min")
        return s


# ---- expressions ---------------------------------------------------------------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}  # fmt: skip


def check_expr(expr: str, where: str) -> ast.expr:
    try:
        tree = ast.parse(expr.strip(), mode="eval").body
    except SyntaxError:
        raise ConfigError(f"{where}: can't parse {expr!r}") from None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.USub, ast.UAdd,
                                 ast.Load, *_OPS)):  # fmt: skip
            raise ConfigError(f"{where}: only integers, names and + - * // % are allowed in {expr!r}")
        if isinstance(node, ast.Constant) and not (isinstance(node.value, int) and not isinstance(node.value, bool)):
            raise ConfigError(f"{where}: only integers are allowed in {expr!r}")
    return tree


def evaluate(expr: str, names: dict, where: str):
    """Evaluate integer arithmetic over ``names``; a bare name may also be a string."""
    if (bare := expr.strip()) in names:  # also `from`, a Python keyword
        if names[bare] is None:
            raise ConfigError(f"{where}: {bare} is not set: give the host an `id`")
        return names[bare]

    def ev(n: ast.expr):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in names:
                raise ConfigError(f"{where}: unknown name {n.id!r} in {expr!r} (have {', '.join(sorted(names))})")
            v = names[n.id]
            if v is None:
                raise ConfigError(f"{where}: {n.id} is not set: give the host an `id`")
            return v
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        a, b = ev(n.left), ev(n.right)
        if not (isinstance(a, int) and isinstance(b, int)):
            raise ConfigError(f"{where}: arithmetic needs integers in {expr!r}")
        try:
            return _OPS[type(n.op)](a, b)
        except ZeroDivisionError:
            raise ConfigError(f"{where}: division by zero in {expr!r}") from None

    return ev(check_expr(expr, where))


_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def expand(template: str, names: dict, where: str) -> str:
    return _PLACEHOLDER.sub(lambda m: str(evaluate(m.group(1), names, where)), template)


# ---- forwards ------------------------------------------------------------------


def listener(kind: str, spec: str, where: str) -> str:
    """What a forward binds: ``tcp:PORT`` or ``unix:PATH`` (the bind address is ignored)."""
    rest = spec
    if rest.startswith("["):  # [ipv6]:port...
        end = rest.find("]:")
        if end < 0:
            raise ConfigError(f"{where}: bad forward {spec!r}")
        rest = rest[end + 2 :]
        fields = rest.split(":")
        port = fields[0]
    else:
        fields = rest.split(":")
        if fields[0].startswith("/"):
            return f"unix:{fields[0]}"
        if kind == "dynamic" or len(fields) == 1:
            port = fields[-1] if kind == "dynamic" else fields[0]
            if kind == "dynamic" and len(fields) > 2:
                raise ConfigError(f"{where}: bad dynamic forward {spec!r}, want [BIND:]PORT")
        elif len(fields) == 4 or (len(fields) == 3 and fields[2].startswith("/")):
            port = fields[1]  # bind:port:host:hostport, bind:port:/socket
        elif len(fields) in (2, 3):
            port = fields[0]  # port:/socket, port:host:hostport
        else:
            raise ConfigError(f"{where}: bad forward {spec!r}")
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ConfigError(f"{where}: bad port {port!r} in forward {spec!r}")
    if kind != "dynamic" and len(fields) == 1 and kind == "local":
        raise ConfigError(f"{where}: local forward {spec!r} has no destination")
    return f"tcp:{int(port)}"


# ---- tunnels -------------------------------------------------------------------


@dataclass
class Alias:
    """An ssh ``Host`` block written where a tunnel lands, so you can ``ssh NAME`` through it."""

    name: str
    port: str
    on: str  # "to" or "from"
    user: str | None = None
    options: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict, where: str, has_remote: bool) -> Alias:
        unknown = set(d) - {"name", "port", "user", "on", "options"}
        if unknown:
            raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
        if not isinstance(d.get("name"), str) or "port" not in d:
            raise ConfigError(f"{where}: needs name and port")
        on = d.get("on", "to" if has_remote else "from")
        if on not in ("to", "from"):
            raise ConfigError(f"{where}: on must be \"to\" or \"from\"")
        opts = d.get("options", {})
        if not isinstance(opts, dict):
            raise ConfigError(f"{where}: options must be a table")
        return cls(d["name"], str(d["port"]), on, d.get("user"), {k: str(v) for k, v in opts.items()})


@dataclass
class Tunnel:
    name: str
    src: str  # selectors, as written
    dst: str
    keep: str = "manual"
    description: str = ""
    local: list[str] = field(default_factory=list)
    remote: list[str] = field(default_factory=list)
    dynamic: list[str] = field(default_factory=list)
    vars: dict[str, str] = field(default_factory=dict)
    reclaim: bool = True
    ssh_options: list[str] = field(default_factory=list)
    alias: Alias | None = None

    @classmethod
    def of(cls, e: Entity, v: Mapping, settings: Settings) -> Tunnel:
        """A tunnel with the values ``v``: the entity's own, or those of one of its links."""
        where = f"[tunnels.{e.name}]"
        if not any(v[kind] for kind, _ in FORWARDS):
            raise ConfigError(f"{where}: give at least one of local, remote, dynamic")
        vars_ = {k: str(x) for k, x in v["vars"].items()}
        for k, x in vars_.items():
            if not k.isidentifier():
                raise ConfigError(f"{where}: bad var name {k!r}")
            check_expr(x, f"{where} vars.{k}")
        alias = Alias.from_dict(v["alias"], f"{where} alias", bool(v["remote"])) if v["alias"] is not None else None
        return cls(e.name, text(e["from"]), text(e["to"]), v["keep"], str(v["description"]), v["local"], v["remote"],
                   v["dynamic"], vars_, settings.reclaim if v["reclaim"] is None else v["reclaim"],
                   v["ssh_options"], alias)  # fmt: skip


@dataclass
class Link:
    """One tunnel rule between two hosts: one ssh process, run on ``src``."""

    tunnel: Tunnel  # with the values that hold between these two
    src: Host
    dst: Host
    forwards: list[tuple[str, str]]  # (kind, expanded spec)
    names: dict

    @property
    def name(self) -> str:
        return f"{self.tunnel.name}.{self.dst.name}"

    @property
    def keep(self) -> str:
        return self.tunnel.keep

    def forward_args(self) -> list[str]:
        flags = dict(FORWARDS)
        return [a for kind, spec in self.forwards for a in (flags[kind], spec)]

    def listeners(self) -> list[tuple[str, str]]:
        """(host name, tcp:PORT|unix:PATH) for each listening socket this link opens."""
        out = []
        for kind, spec in self.forwards:
            host = self.dst.name if kind == "remote" else self.src.name
            out.append((host, listener(kind, spec, f"[tunnels.{self.tunnel.name}]")))
        return out

    def remote_ports(self) -> list[int]:
        return [int(lis[4:]) for kind, spec in self.forwards if kind == "remote"
                for lis in [listener(kind, spec, "")] if lis.startswith("tcp:")]  # fmt: skip

    def digest(self) -> str:
        t = self.tunnel
        text = repr((self.forwards, self.dst.destination, t.ssh_options, t.reclaim, t.keep))
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def alias_block(self) -> tuple[str, str] | None:
        """(host the alias lives on, ssh config text)."""
        a = self.tunnel.alias
        if a is None:
            return None
        where = f"[tunnels.{self.tunnel.name}] alias"
        name = expand(a.name, self.names, where)
        port = expand(a.port, self.names, where)
        lines = [f"Host {name}", "    HostName localhost", f"    Port {port}", f"    HostKeyAlias {name}",
                 "    ProxyJump none"]  # fmt: skip
        if a.user:
            lines.append(f"    User {expand(a.user, self.names, where)}")
        lines += [f"    {k} {expand(v, self.names, where)}" for k, v in a.options.items()]
        return (self.dst.name if a.on == "to" else self.src.name), "\n".join(lines)


@dataclass
class TunSpec:
    settings: Settings
    hosts: dict[str, Host]
    tunnels: dict[str, Tunnel]
    links_from: dict[str, list[Link]]  # by host

    def links(self, src: Host) -> list[Link]:
        """The links ``src`` runs, in config order."""
        return self.links_from.get(src.name, [])

    def all_links(self) -> list[Link]:
        return [lk for links in self.links_from.values() for lk in links]

    def link(self, name: str, src: Host) -> Link:
        for lk in self.links(src):
            if lk.name == name:
                return lk
        raise KeyError(name)

    def select(self, names: list[str], src: Host) -> list[Link]:
        """Links named ``TUNNEL`` (all its links) or ``TUNNEL.HOST``."""
        links = self.links(src)
        out = []
        for n in names:
            hit = [lk for lk in links if n in (lk.name, lk.tunnel.name)]
            if not hit:
                if n.split(".")[0] in self.tunnels:
                    raise ConfigError(f"tunnel {n} has no link from {src.name}")
                raise ConfigError(f"no tunnel {n!r}; see `dee list tun`")
            out += [lk for lk in hit if lk not in out]
        return out

    def collisions(self) -> list[str]:
        """Two links that would listen on the same port or socket of one host."""
        seen: dict[tuple[str, str], str] = {}
        out = []
        for lk in self.all_links():
            for key in lk.listeners():
                who = f"{lk.name} (from {lk.src.name})"
                if key in seen and seen[key] != who:
                    out.append(f"{key[0]}: {key[1]} is opened by both {seen[key]} and {who}")
                seen.setdefault(key, who)
        return out

    def aliases_on(self, host: Host) -> list[str]:
        """The ssh Host blocks for tunnels that land on ``host``."""
        blocks, names = [], set()
        candidates = [lk for h in self.hosts.values() if h.name != host.name for lk in self.links(h)]
        candidates += self.links(host)
        for lk in candidates:
            got = lk.alias_block()
            if got and got[0] == host.name:
                name = got[1].split("\n", 1)[0]
                if name not in names:
                    names.add(name)
                    blocks.append(f"# from tunnel {lk.tunnel.name}, {lk.src.name} -> {lk.dst.name}\n{got[1]}")
        return blocks


def _link(t: Tunnel, src: Host, dst: Host) -> Link:
    where = f"[tunnels.{t.name}] from {src.name} to {dst.name}"
    names: dict = {"from": src.name, "to": dst.name, "from_id": src.id, "to_id": dst.id}
    for k, expr in t.vars.items():
        names[k] = evaluate(expr, names, f"{where}: vars.{k}")
    forwards = []
    for kind, _ in FORWARDS:
        for spec in getattr(t, kind):
            s = expand(spec, names, where)
            listener(kind, s, where)
            forwards.append((kind, s))
    return Link(t, src, dst, forwards, names)


def build(model: Model, hosts: dict[str, Host]) -> TunSpec:
    """The tunnel part of a loaded manifest, with every host's links."""
    raw = model.settings.get("tun", {})
    if not isinstance(raw, dict):
        raise ConfigError("[tun] must be a table of settings")
    settings = Settings.from_dict(raw)
    tunnels = {e.name: Tunnel.of(e, e.values, settings) for e in model.entities("tunnels")}
    links: dict[str, list[Link]] = {name: [] for name in hosts}
    for p in model.items("tunnels"):
        src, dst = hosts[str(p.at["from"])], hosts[str(p.at["to"])]
        links[src.name].append(_link(Tunnel.of(p.entity, p.values, settings), src, dst))
    return TunSpec(settings, hosts, tunnels, links)

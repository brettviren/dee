"""Changing the manifest or the hosts file from the command line, keeping your comments and layout."""

from __future__ import annotations

from pathlib import Path

import teli
import tomlkit
from teli.hosts import default_path as hosts_path
from tomlkit.items import Table

from dee.config import ConfigError, parse
from dee.config import Manifest as Config


def load_doc(path: Path) -> tomlkit.TOMLDocument:
    try:
        return tomlkit.parse(path.read_text())
    except FileNotFoundError:
        return tomlkit.document()
    except Exception as e:  # tomlkit raises its own ParseError subclasses
        raise ConfigError(f"{path}: {e}") from None


def save(path: Path, doc: tomlkit.TOMLDocument) -> Config:
    """Check the edited manifest, then replace the file."""
    made = []
    teli.save(path, tomlkit.dumps(doc), lambda text: made.append(parse(text, path)))
    return made[0]


def save_hosts(manifest: Path, doc: tomlkit.TOMLDocument) -> Config:
    """Check that the manifest is good with the edited hosts file, then replace that."""
    have, made = manifest.read_text() if manifest.exists() else "", []
    teli.save(hosts_path(), tomlkit.dumps(doc), lambda text: made.append(parse(have, manifest, text)))
    return made[0]


def _super(doc: tomlkit.TOMLDocument, key: str) -> Table:
    if key not in doc:
        doc.add(tomlkit.nl())
        doc[key] = tomlkit.table(is_super_table=True)
    return doc[key]


def set_tunnel(doc: tomlkit.TOMLDocument, name: str, fields: dict, replace: bool = False) -> None:
    tunnels = _super(doc, "tunnels")
    if name in tunnels and not replace:
        raise ConfigError(f"tunnel {name} exists; use --replace, or `dee edit`")
    t = tomlkit.table()
    for k, v in fields.items():
        if v in (None, [], {}, ""):
            continue
        if isinstance(v, dict):
            it = tomlkit.inline_table()
            it.update(v)
            v = it
        t[k] = v
    tunnels[name] = t


def remove_tunnel(doc: tomlkit.TOMLDocument, name: str) -> None:
    if name not in doc.get("tunnels", {}):
        raise ConfigError(f"no tunnel {name!r}")
    del doc["tunnels"][name]


def set_host(doc: tomlkit.TOMLDocument, name: str, *, tags: list[str] | None = None, add: list[str] = (),
             remove: list[str] = (), id: int | None = None, clear_id: bool = False, ssh: str | None = None,
             aliases: list[str] | None = None) -> None:  # fmt: skip
    hosts = _super(doc, "hosts")
    if name not in hosts:
        h = tomlkit.table()
        h["tags"] = []
        hosts[name] = h
    h = hosts[name]
    cur = list(h.get("tags", []))
    if tags is not None:
        cur = list(tags)
    cur += [t for t in add if t not in cur]
    cur = [t for t in cur if t not in remove]
    h["tags"] = cur
    if id is not None:
        h["id"] = id
    elif clear_id and "id" in h:
        del h["id"]
    if ssh is not None:
        if ssh and ssh != name:
            h["ssh"] = ssh
        elif "ssh" in h:
            del h["ssh"]
    if aliases is not None:
        h["aliases"] = aliases


def remove_host(doc: tomlkit.TOMLDocument, name: str) -> None:
    if name not in doc.get("hosts", {}):
        raise ConfigError(f"no host {name!r}")
    del doc["hosts"][name]

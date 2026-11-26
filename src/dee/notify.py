"""Telling the network what happened: messnet events, and optionally mail.

Events (emitted with ``messnet emit``, producer ``dee``):

- ``dee.sync.v1`` (subject: host): a sync that did something or failed;
  data ``host``, ``config``, ``actions`` (list, unit actions), ``files``
  (count written or removed), ``errors`` (list).
- ``systemd.unit.failed.v1`` (subject: unit): sent by ``dee-notify@UNIT``,
  which every unit dee manages has as ``OnFailure=``; data ``host``, ``unit``,
  ``result``, ``status``, ``restarts``, ``log`` (the last journal lines).

Hosts without messnet just log; notification never makes the caller fail.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from dee.systemd import Systemctl

log = logging.getLogger(__name__)

SYNC_EVENT = "dee.sync.v1"
FAILED_EVENT = "systemd.unit.failed.v1"
LOG_LINES = 15


def find(exe: str) -> str | None:
    """``exe`` on PATH, or in ~/.local/bin (units may run with a short PATH)."""
    path = os.environ.get("PATH", "") + os.pathsep + str(Path.home() / ".local" / "bin")
    return shutil.which(exe, path=path)


def emit(event: str, subject: str, data: dict) -> bool:
    exe = find("messnet")
    if not exe:
        log.info("no messnet here; not emitting %s %s", event, subject)
        return False
    argv = [exe, "emit", event, "-s", subject, "-P", "dee", *(f"{k}:={json.dumps(v)}" for k, v in data.items())]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("messnet emit %s: %s", event, e)
        return False
    if p.returncode:
        log.warning("messnet emit %s: %s", event, (p.stderr or p.stdout).strip())
    return p.returncode == 0


def sync_data(host: str, config: Path, out) -> dict:
    """The dee.sync.v1 data for a sync's Outcome: unit actions in full, file writes counted."""
    files = [d for d in out.done if d.startswith(("write ", "remove "))]
    return {"host": host, "config": str(config), "actions": [d for d in out.done if d not in files],
            "files": len(files), "errors": out.errors}  # fmt: skip


def failure(sysctl: Systemctl, unit: str) -> dict:
    """What there is to say about a failed unit."""
    p = sysctl.run("show", "-p", "Result,ExecMainStatus,NRestarts", "--", unit, check=False)
    props = dict(line.partition("=")[::2] for line in p.stdout.splitlines() if "=" in line)
    try:
        j = subprocess.run(["journalctl", "--user", "-u", unit, "-n", str(LOG_LINES), "-o", "cat", "--no-pager"],
                           capture_output=True, text=True, timeout=30, check=False)  # fmt: skip
        lines = j.stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        lines = []
    return {"unit": unit, "result": props.get("Result", ""), "status": _int(props.get("ExecMainStatus")),
            "restarts": _int(props.get("NRestarts")), "log": lines}  # fmt: skip


def _int(value: str | None) -> int | None:
    """A systemctl show number, or None when systemd didn't say."""
    try:
        return int(value or "")
    except ValueError:
        return None


def mail(to: str, unit: str) -> bool:
    """Mail ``to`` about ``unit`` with systemd_email (as cron used to mail output)."""
    exe = find("systemd_email")
    if not exe:
        log.warning("[notify] email is set but systemd_email isn't installed; no mail about %s", unit)
        return False
    p = subprocess.run([exe, "--to", to, "--unit", unit], capture_output=True, text=True, timeout=60, check=False)
    if p.returncode:
        log.warning("systemd_email: %s", (p.stderr or p.stdout).strip())
    return p.returncode == 0

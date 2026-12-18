"""Every `dee ...` command that dee's messages, hints, generated units and README mention must exist.

The CLI went verb-first (dee VERB [KIND]); a hint naming an old command
(`dee apply --pending`, `dee diff`) sends you to "No such command".
"""

import re
from pathlib import Path

import click
import pytest

from dee import sync
from dee.cli import cli

ROOT = Path(__file__).parent.parent
SOURCES = sorted((ROOT / "src" / "dee").rglob("*.py")) + [ROOT / "README.org", ROOT / "examples" / "config.toml"]
# `dee ...` or =dee ...= (org), and hints like "Run: dee start tun x" in strings
MENTION = re.compile(r"(?:`|=|\(|(?:Run|Start it with|See|see|Check|Or|Try|try|run|with|use):? )"
                     r"dee ((?:[a-z][a-z-]*)(?: [a-z][a-z-]*)?)")
NOT_COMMANDS = {"daemon", "manifest", "process", "talks", "and", "units", "writes", "never", "runs", "starts",
                "is", "does", "keeps", "uses", "to", "the", "from", "has", "can", "there"}  # prose: "the dee daemon is"
PROSE = {"web front"}  # Description=dee web front door


def mentions():
    out = set()
    for path in SOURCES:
        for m in MENTION.finditer(path.read_text()):
            words = m.group(1).split()
            if words[0] in NOT_COMMANDS or " ".join(words) in PROSE:
                continue
            out.add((path.name, " ".join(words)))
    return sorted(out)


def resolve(words: list[str]) -> click.Command:
    """The command for VERB [KIND], as the CLI resolves it (kind aliases included)."""
    ctx = click.Context(cli)
    name, cmd, rest = cli.resolve_command(ctx, words[:1])
    if isinstance(cmd, click.Group) and len(words) > 1 and not words[1].startswith("-"):
        _, sub, _ = cmd.resolve_command(click.Context(cmd, parent=ctx), words[1:2])
        assert sub is not None
        return sub
    return cmd


def test_found_some():
    found = {m for _, m in mentions()}
    assert {"restart unit", "start daemon", "logs daemon", "list tun"} <= found


@pytest.mark.parametrize("where,mention", mentions())
def test_mentioned_command_exists(where, mention):
    words = mention.split()
    try:
        resolve(words)
    except click.UsageError as e:
        pytest.fail(f"{where} mentions `dee {mention}`: {e.format_message()}")


def test_generated_units_run_real_commands(tmp_path):
    from dee import config

    cfg = config.parse('[hosts.h]\n[units.x]\non = "*"\n', tmp_path / "c.toml")
    files = sync.generate(cfg, cfg.host("h"), argv=["/bin/dee"])
    for name in (sync.SYNC_SERVICE, sync.PENDING_SERVICE, f"{sync.NOTIFY}.service"):
        line = next(ln for ln in files[name].splitlines() if ln.startswith("ExecStart="))
        args = line.split()[1:]
        words = [a for a in args[args.index("info") + 1 if "info" in args else 2:] if not a.startswith("-")][:2]
        resolve(words)

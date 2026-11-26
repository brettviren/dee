This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```


## Development

dee is a Python package (src layout, `uv`, Click). The design is in `plan.md` (sections 2 and 5).

```bash
uv sync                  # after pyproject.toml changes
uv run pytest            # tests in tests/
uv run ruff check        # lint (ruff format for formatting; line length 120)
uv run dee --config examples/config.toml show HOST
```

Layering: `dee.config` (manifest: hosts, tags, accounts), `dee.select` (selector grammar `a+b`, `!a`, `a,b`, `*`, as in ssh-tun) and `dee.fleet` (ssh fan-out) are the general core. Domain-specific manifest sections live in their own modules — `dee.units` owns `[units]`, `[overrides]`, `[foreign]` for systemd user units. `dee.systemd` is the only place that runs `systemctl --user` (tests replace it with `FakeSystemctl` in `tests/test_sync.py`); `dee.sync` computes a `Plan` (pure apart from reading systemd and files) and `execute`s it. dee writes only under `~/.local/share/systemd/user` (`$DEE_UNIT_DIR`) and `~/.local/state/dee` (`$DEE_STATE_DIR`), never `systemctl enable` (that writes into the vcsh-tracked `~/.config/systemd/user`). `dee.cli` holds no logic beyond argument handling and output. Every command accepts `-h/--help`. Tests set `DEE_CONFIG`/`DEE_HOST` (see `tests/conftest.py`) so they never read the real manifest.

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
uv run dee --config examples/config.toml show host HOST
```

Layering: `dee.config` (loads the manifest and the shared `~/.config/hosts.toml` through [teli](https://github.com/brettviren/teli), which owns the general language: hosts, tags, selectors, defaults, `[[override]]`/`[[exclude]]`), `dee.fleet` (ssh fan-out) and `dee.paths` are the general core. Domain-specific manifest sections live in their own modules, each with its teli `KINDS`, the plain `SETTINGS` tables it reads itself, and a `build(model, hosts)` — `dee.units` owns `[units]`, `[unit_tags]`, `[tools]`, `[foreign]`, `[notify]` for systemd user units; `dee.tun.config` owns `[tun]` and `[tunnels]` (ssh tunnels, formerly ssh-tun); `dee.web.config` owns `[web]`, `[services]`, `[instances]` (front door, formerly web-ui). `dee.systemd` is the only place that runs `systemctl --user` for sync (tests replace it with `FakeSystemctl` in `tests/test_sync.py`); `dee.sync` computes a `Plan` (pure apart from reading systemd and files) and `execute`s it. dee writes only under `~/.local/share/systemd/user` (`$DEE_UNIT_DIR`), `~/.local/state/dee` (`$DEE_STATE_DIR`), `$XDG_RUNTIME_DIR/dee` and the ssh alias include (`[tun] ssh_include`), never `systemctl enable` (that writes into the vcsh-tracked `~/.config/systemd/user`).

The daemon (`dee.daemon`): `server` (asyncio main loop, control socket, request ops), `tunnels` (one `dee.tun.supervise.Supervisor` thread per link, including `web.HOST` links to peers' front doors), `procs` (web instances as child processes), `activation` (systemd sockets and sd_notify), `client` (what the CLI uses: JSON request per connection on `dee.sock`, autostarting the daemon). The web front door (`dee.web.proxy`) runs inside the daemon. `dee.cli` is verb-first (`dee VERB [KIND]`), holds no logic beyond argument handling and output, and asks the daemon for anything running. Every command accepts `-h/--help`. Tests set `DEE_CONFIG`/`HOSTS_CONFIG`/`DEE_HOST` and a short `XDG_RUNTIME_DIR` (see `tests/conftest.py`) so they never read the real manifest or reach a real daemon; `tests/test_daemon.py` runs a daemon in a thread with a fake ssh (`tests/test_supervise.py`).

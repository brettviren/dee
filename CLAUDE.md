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

<!-- BEGIN KATA (managed by `kata init --with-agents`) -->
Use kata for changes, not questions, explanations, or no-change reviews.

Before a change, search for an issue:

    kata search "<one or two distinctive words>" --agent

Search matches every word. Reuse an open issue or create one:

    kata create "<title>" --body "<what and why>" --idempotency-key <key> --agent

Use --priority, not p0-p4 or priority: labels.

Reuse look-alikes unless the work differs (--force-new).
Link related work with --related <ref> or its parent with --parent <ref>.

Claim before you work:

    kata claim <ref> --if-unowned --ttl 2h --agent

Renew before expiry by claiming again with --ttl, without --if-unowned.
When asked only to record something, create the issue and stop.

Comment only with findings a later reader needs. Use a quoted heredoc;
replies such as --reply c:<id> take --body-stdin too:

    kata comment <ref> --body-stdin --agent <<-'EOF'
	<finding>
	EOF

Correct your own comment with kata comment edit <ref> <comment-uid>. Keep
live status in work.attention_msg and an open PR's URL in work.pr_url:

    kata meta set <ref> work.attention_msg "<what remains>"
    kata meta set <ref> work.pr_url <url>

Before replacing the URL, clear work.pr_state. The tool with forge access
records open (including draft and queued PRs), merged, or closed.

A PR that is open and not merged is unfinished. If you stop before the work is
done, leave the issue open, update work.attention and work.attention_msg, and
run kata label add <ref> needs-review.

Close a done issue that has a PR with --pr <url>; otherwise --commit <sha> or
--test "<command>" is valid evidence.

Close verified work with a message of 40+ characters and evidence.
For work without a PR:

    kata close <ref> --done --message "<what changed and how you verified it>" --test "<command>" --agent

Run kata delete or kata purge only when the user asks for that exact action.

For subagents, inboxes, attention signals, scheduling, and relationship rules,
run kata quickstart.
<!-- END KATA -->

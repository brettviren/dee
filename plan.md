# Plan: wrangling systemd

This plan covers the goals in `README.org`:

1. Move services from supervisord, and jobs from cron, to systemd user units.
2. Keep one central config, shared by every account through vcsh, that handles
   what all hosts share and what differs between them.
3. Apply config changes without interrupting running services.
4. Upgrade my own services where the first three goals need it.
5. Run most services whether or not I'm logged in, and tie a few to an X11 session.

It's based on a survey of hokum as of 2026-11-26 (section 1). The other
accounts weren't reachable from the sandbox (`~/.ssh` is hidden), so step 0
of the migration is to repeat the survey on each of them.

---

## 1. What runs today

> **Update (2026-11-26):** a survey of every reachable account is in
> `docs/survey/`. It corrects this section in several places: the FATAL
> programs are blocked by orphaned processes; agentsview push is live on
> haiku and wcgpu0; ssh-tun runs on haiku, not hierocles; linger is off on
> hierocles and yobox; heather is `bviren@heather`; hal looks retired. The
> survey's discrepancy list is authoritative where the two disagree.

### 1.1 Accounts

| account | manycron fragments / extra lines | notes |
|---|---|---|
| bv@hokum | supervisord, recoll, vcsh, restic | X11 seat (herbstluftwm), linger=yes, systemd 257 |
| bv@haiku | supervisord, vcsh, recoll, restic + MoCA `ping` every minute | seat |
| bv@hal | supervisord, vcsh | |
| bviren@wcgpu0 | (none) | work; runs agentsview, maggie and wckb via web-ui |
| bviren@hierocles | supervisord, vcsh + `update-doxy.sh` daily at 01:00 | work; the ssh-tun hub |
| bv@heather | not in manycron | in scope. X11 laptop |
| bv@yobox, bv@yozen | not in manycron | home LAN. Not yet integrated with vcsh, manycron, ssh-tun or web-ui |
| (future) | | two macOS laptops: dee must not assume systemd everywhere |

### 1.2 supervisord programs (`~/scripts/supervisor.conf`, the same on every host)

| program | state on hokum | needs X? | notes |
|---|---|---|---|
| syncthing | RUNNING | no | `-gui-address=unix://…/gui.sock` for web-ui. Debian ships `/usr/lib/systemd/user/syncthing.service` |
| arbtt | FATAL: `/usr/bin/arbtt-capture` is missing | yes (`DISPLAY=:0`) | |
| emacs-atomic-chrome | RUNNING | yes | `--fg-daemon`. Emacs supports `Type=notify` |
| emacs-sticky | RUNNING | yes | same |
| emacs-org-mcp | RUNNING | no | MCP on :8007 |
| grasp-server | FATAL: exited too quickly | no | `~/dev/grasp/server/grasp_server.py` |
| llama-cpp-embedding | FATAL: exited too quickly | no (GPU) | downloads its model on first run; only belongs on GPU hosts |
| promnesia-server | RUNNING | no | `promnesia-control serve`; `stopasgroup` |

### 1.3 cron jobs (via manycron)

| job | schedule | hosts |
|---|---|---|
| `supervisord -c …` | @reboot | all except wcgpu0 |
| `recollindex` | 05:00 daily | hokum, haiku |
| `vcsh-extra cron` (fetch + probe, uses keychain) | hourly | hokum, haiku, hal, hierocles |
| `backup full` (restic) | 03:43 daily | hokum, haiku |
| `ping -c 1 192.168.1.1` | every minute | haiku |
| `update-doxy.sh` | 01:00 daily | hierocles |

`messnet serve` is also running on hokum, started outside supervisord (most
likely by `messnet install cron`). Check whether it's started this way on
every host.

### 1.4 systemd user units already in place (`~/.config/systemd/user`, tracked by vcsh `dots`)

| unit | state | problem |
|---|---|---|
| buku_grasp_sync.{service,timer} | failed | written by `dron`. Its `timers.target.wants/` symlink is **tracked in vcsh**, which enables it on every host |
| tailreceive.service | disabled | `~/scripts/tailrecv` ignores the `--verbose --loop` arguments the unit passes; it does a single `tailscale file get` and exits |
| agentsview-pg-watch.service | disabled, not tracked in vcsh | hard-codes a path inside the uv tool's site-packages, so it breaks on upgrade |
| voxtype.service | enabled, never starts | `WantedBy=graphical-session.target`, which herbstluftwm never activates (`is-active` reports `inactive`) |

### 1.5 My services

- **ssh-tun** already has full systemd integration. `ssh-tun install`
  generates `ssh-tun-*.service` units in `~/.local/share/systemd/user`, along
  with an `ssh-tun-sync.path` that runs `sync` when the config changes. Its
  `keep = session` mode relies on `graphical-session.target`, so it has the
  same herbstluftwm problem as voxtype. It isn't installed on hokum yet.
- **web-ui** has `web-ui gen systemd`, which writes `web-ui-proxy.service`
  (with `ExecReload` = SIGHUP) and `web-ui-tunnel@.service`. The proxy
  reloads its config on SIGHUP and when the file's mtime changes. It starts
  sub-services as transient `systemd-run --user` units, or as plain children
  with `runner = "process"`.
- **messnet** has `messnet install systemd`, which writes
  `~/.config/systemd/user/messnet.service`. That path is in the vcsh-tracked
  directory, so it needs care (section 2.2). `serve` already follows changes
  to `config.toml` and `etc/peers` without a restart, and a lock makes a
  second instance a no-op.
- **agentsview** (third party) is started on demand by web-ui as a
  singleton on wcgpu0. `pg push --watch` is a separate long-running process.

---

## 2. Target design

### 2.1 Principles

- **systemd user manager plus linger.** With `loginctl enable-linger`, the
  user manager starts at boot and keeps running when I'm not logged in. That
  covers goal 5 for "always" services. Hosts where linger isn't allowed are
  handled in section 4.6.
- **Three keep modes**, the same vocabulary ssh-tun uses:
  - `always`: wanted by `dee-always.target`, which is wanted by `default.target`.
  - `session`: wanted by `dee-session.target`, which is bound to my X11 session (section 2.4).
  - `manual`: installed but never started automatically.
- **Generic unit files, host-specific selection.** A unit file says *how* to
  run something. Which units a host runs, plus any per-host overrides, comes
  from one central manifest.
- **Version-controlled and generated files stay apart.**
  - `~/.config/systemd/user/` (vcsh `dots`) holds hand-written, host-neutral units.
  - `~/.local/share/systemd/user/` (not in vcsh) holds generated content:
    per-host drop-ins, the two `dee-*.target` files and their `Wants=`, and
    units written by ssh-tun, web-ui and messnet. systemd searches both
    directories, including for `*.d/` drop-ins.
  - No `*.wants/` symlinks go into vcsh. The `timers.target.wants`
    symlink that's tracked now must be removed, and `*.wants/` added to
    `.gitignore.d/dots`.
- **Specifiers, not hard-coded paths.** Use `%h`, `%t` and `%H` instead of
  `/home/bv` or `/run/user/1001`, because the account is `bviren` on the work hosts.
- **One environment for everything.** Put
  `~/.config/environment.d/50-dee.conf` in vcsh with `PATH` (`~/.local/bin`,
  mise shims, `~/go/bin`, `~/bin`, `~/scripts`) and
  `SSH_AUTH_SOCK=${XDG_RUNTIME_DIR}/openssh_agent`. hokum's
  `ssh-agent.service` already provides that socket. This makes the PATH hacks
  in `promnesia-control`, `backup` and elsewhere unnecessary, and replaces
  `keychain` for the hourly vcsh fetch.

### 2.2 The central manifest

There's one file, `~/.config/dee/config.toml`, in vcsh `dots`. It is shared
verbatim by every account, the same way the ssh-tun and web-ui configs are.

```toml
[hosts.hokum]      { tags = ["home", "seat", "x11"] }
[hosts.haiku]      { tags = ["home", "seat", "x11"] }
[hosts.hal]        { tags = ["home"] }
[hosts.wcgpu0]     { tags = ["work", "gpu"], account = "bviren" }
[hosts.hierocles]  { tags = ["work", "hub"], account = "bviren" }

# A unit file in ~/.config/systemd/user/ (or one shipped by a package, e.g. syncthing.service).
[units.syncthing]
unit = "syncthing.service"           # the packaged unit
on = "*"                             # selector: same syntax as ssh-tun
keep = "always"
on_change = "restart"                # what to do when its effective definition changes
dropin = '''
[Service]
ExecStart=
ExecStart=/usr/bin/syncthing serve --no-browser --no-restart --gui-address=unix://%h/.config/syncthing/gui.sock
'''

[units.emacs-sticky]
on = "seat"
keep = "session"
on_change = "defer"                  # never restart a running editor; apply at next session

[units.arbtt]
on = "haiku,heather,hierocles"
keep = "session"

[units.grasp-server]
on = "x11"
keep = "session"

[units.backup]
unit = "backup.timer"
on = "home"

[units.moca-ping]
unit = "moca-ping.timer"
on = "haiku"

# Per-host overrides: become ~/.local/share/systemd/user/<unit>.d/50-dee-host.conf
[overrides.haiku.backup]
dropin = '''
[Timer]
OnCalendar=*-*-* 04:13
'''

# Units owned by other tools: dee reports on them but never writes them.
[foreign]
units = ["ssh-tun-*", "web-ui-*", "messnet.service", "app-*"]
```

Selectors: names, tags, `a+b` (and), `!a` (not), `a,b` (or), and `*`.
Reuse ssh-tun's selector parser so there is one grammar.

`on_change` policy (goal 3):

| value | action when the unit's definition or tracked config changes |
|---|---|
| `none` | `daemon-reload` only. The service picks up its own config (web-ui, messnet, ssh-tun, syncthing) |
| `reload` | `systemctl --user reload` (needs `ExecReload=`) |
| `restart` | `try-restart`, for cheap, stateless services |
| `defer` | mark pending. Applied at the next session start or on `dee apply --pending` |

`daemon-reload` never stops running services by itself. The only
interruption comes from an explicit restart, so the policy decides when one
happens.

### 2.3 Hand-written units (vcsh, `~/.config/systemd/user/`)

Long-running services, all with `Restart=on-failure`, `RestartSec=10` and
`OnFailure=dee-notify@%n.service`:

- `emacs@.service`: one template for `atomic-chrome`, `sticky` and
  `org-mcp`. Uses `Type=notify` and `ExecStart=/usr/local/bin/emacs
  --fg-daemon=%i …`. The X instances use `PartOf=graphical-session.target`.
  The per-instance init differences go in `emacs@sticky.service.d/` drop-ins
  in vcsh, which are host-neutral.
- `arbtt.service` (session), with
  `ConditionPathExists=/usr/bin/arbtt-capture` so hosts without it skip it
  cleanly.
- `grasp-server.service`, `promnesia.service`. Promnesia needs no
  `stopasgroup`, because systemd kills the whole cgroup by default.
- `llama-cpp-embedding`: not ported. See section 3.
- `agentsview-pg-watch.service`: deactivate it, and don't port it (section 3).
- `tailreceive.service`: fix `tailrecv` to actually loop, or use
  `tailscale file get --loop`.

Scheduled jobs, each a `.service` (oneshot) plus `.timer` with `Persistent=true` so missed runs fire after a reboot or suspend:

| timer | from | schedule |
|---|---|---|
| `recoll-index.timer` | cron | `*-*-* 05:00`, `Nice=19`, `IOSchedulingClass=idle` |
| `vcsh-fetch.timer` | cron | `hourly`, `RandomizedDelaySec=5m` |
| `backup.timer` | cron | `*-*-* 03:43`, `Persistent=true` |
| `moca-ping.timer` | cron (haiku) | `OnUnitActiveSec=1min`, `AccuracySec=5s` |
| `update-doxy.timer` | cron (hierocles) | `*-*-* 01:00` |
| `buku-grasp-sync.timer` | dron | `daily`. Take it from dron and drop the `<MANAGED BY DRON>` header |

Cron's mail-on-output goes away. In its place:

- `dee-notify@.service` (oneshot) runs on any `OnFailure=`. It does
  `messnet emit systemd.unit.failed.v1 unit=%i host=%H` and, if configured,
  `systemd_email`.
- `backup --quiet` is no longer needed under systemd, since output goes to
  the journal. Keep the flag for manual use.

Logging: everything goes to the journal (`journalctl --user -u X`).
Check that `/var/log/journal` exists on every host so user journals
survive reboots (it does on hokum). Remove the per-service
`StandardOutput=append:` files.

### 2.4 Session-contingent services (X11 under herbstluftwm)

herbstluftwm doesn't activate `graphical-session.target`, so voxtype and
ssh-tun's `keep = session` don't work today. Add a target that binds to it:

```ini
# ~/.config/systemd/user/x11-session.target
[Unit]
Description=X11 session (herbstluftwm)
BindsTo=graphical-session.target
Wants=graphical-session-pre.target dee-session.target
After=graphical-session-pre.target
```

and in `~/.xsession`, around the window manager:

```bash
systemctl --user import-environment DISPLAY XAUTHORITY
dbus-update-activation-environment --systemd DISPLAY XAUTHORITY
systemctl --user start x11-session.target
$WINDOW_MANAGER
systemctl --user stop x11-session.target
systemctl --user unset-environment DISPLAY XAUTHORITY
```

Session units use `PartOf=graphical-session.target` and
`After=graphical-session.target`. They then start when I log into X and
stop when I log out, and they get `DISPLAY` from the manager instead of a
hard-coded `:0`. This fixes voxtype, arbtt, the two X emacs daemons and
ssh-tun `keep = session` all at once.

**SSH-session contingency.** No supervisord program needs this today.
If one turns up, give it `keep = manual` and start it from `~/.profile` for
interactive ssh logins. There's no reliable hook that fires when the last
ssh session ends, so avoid relying on one. Without linger, though, the whole
user manager stops at the last logout, which is the same thing at the
account level (section 4.6).

### 2.5 Reacting to config changes (goal 3)

There are three kinds of change:

1. **Unit files and the manifest** (`~/.config/systemd/user/**`,
   `~/.config/dee/config.toml`). `dee-sync.path` (a `PathChanged=` on each)
   runs `dee sync`, which:
   1. regenerates the targets and drop-ins in `~/.local/share/systemd/user`;
   2. runs `daemon-reload`;
   3. compares each unit's effective definition (`systemctl --user cat`)
      against a stored digest, as ssh-tun does, and applies `on_change` only
      to units whose digest changed;
   4. starts units newly selected for this host and stops and disables ones
      no longer selected.

   Add `dee sync` to the vcsh `post-pull` hook as well (next to
   `vcsh-extra probe`), since path units can miss a rename-heavy `git checkout`.
2. **A service's own config** (e.g. `~/.config/web-ui/config.toml`). Best
   is for the service to watch the file itself (web-ui, messnet and ssh-tun
   already do). Otherwise the manifest can list `watch = ["%h/.config/foo/x.toml"]`
   for a unit, and dee generates a `<unit>-watch.path` that triggers
   `reload` or `restart` according to `on_change`.
3. **Package or binary upgrades** (`uv tool upgrade web-ui`). These are
   not automatic. `dee status` flags units whose `ExecStart` binary is newer
   than the running process (compare mtime with the process start time), and
   `dee apply --pending` restarts them at a time I choose.

**Zero-downtime restarts, where it matters.** For the proxy-like services
(web-ui's `front.sock` and `:8484`, messnet's `:7701`), use **socket
activation**: systemd holds the listening socket, so a restart queues new
connections instead of refusing them. This is the main service upgrade in
section 3.

---

## 3. Changes to my services

| service | change | why |
|---|---|---|
| **web-ui** | 1. Add `web-ui install` (like ssh-tun): write units to `~/.local/share/systemd/user`, not stdout or `~/.config`. Use `%h` and `environment.d` instead of freezing `$PATH` into the unit. 2. Support socket activation (`LISTEN_FDS`) for `front.sock` and the TCP port, shipping `web-ui-proxy.socket`. 3. `Type=notify` (send `READY=1` once routes are loaded). 4. Prefer `runner = "systemd"` everywhere, so instances survive a proxy restart, and have a restarted proxy re-adopt the running transient units. 5. Replace the "start remote with `serve --detach`" fallback with `systemctl --user start web-ui-proxy` when the remote has a user manager. | Goals 1, 3 and 5. Today a proxy restart drops connections and may kill `process`-runner children |
| **messnet** | 1. `install systemd` writes to `~/.local/share/systemd/user` (not the vcsh-tracked `~/.config`). 2. `Type=notify`, keeping `serve`'s double-start lock. 3. Optional socket activation for `listen`. 4. `messnet uninstall cron` during migration, plus a check that refuses to install systemd while a cron-started daemon holds the lock (partly there already). 5. Event types `systemd.unit.failed.v1` and `dee.sync.v1` with schemas. | One copy per host. Failures become visible across the network |
| **ssh-tun** | 1. Install on hokum and the rest. 2. No code change needed for `session` once `x11-session.target` exists. 3. Optional: export its selector parser as a small module for dee to reuse. | Already conforms |
| **agentsview** (3rd party) | Run it locally on each host where it's used and view it through web-ui. **Deactivate every PostgreSQL push** (`agentsview-pg-watch.service` and any other push config), and don't port it. | Decided 2026-11-26 |
| `promnesia-control` | Drop the PATH preamble, which environment.d now covers. `serve` stays the unit's entry point. | |
| `backup` | Use `SSH_AUTH_SOCK` from the agent socket if `cron-ssh` turns out not to be needed under systemd (test it first; it may still be the most robust option). | |
| `vcsh-extra` | Make `cron` use the agent socket instead of `keychain`. Add `dee sync` to the generated hooks. | |
| `tailrecv` | Loop (or `--loop`) as the unit expects. | Never worked as a service |
| grasp-server | Find out why it's FATAL on hokum, then run it in every X11 session (`keep = session`, tag `x11`). | |
| llama-cpp-embedding | **Don't port it.** Remove it from supervisord. It's being reworked as a separate project: use the BNL BRAIN LLM service (reachable from outside bnl.gov only with special setup, which haiku has and the heather and hokum laptops don't yet), and/or run one embedding service on an internal host that others reach. | Tracked as a beads issue |

---

## 4. Migration

### 4.0 Per-account preflight (all accounts, before any cutover)

For each of hokum, haiku, hal, wcgpu0 and hierocles (and heather and helios
if they're in scope), record:

- `systemctl --user --version` and `systemctl --user is-system-running`. Is there a working user manager over ssh?
- `loginctl show-user $USER -p Linger`, and if it's no, whether `loginctl enable-linger` is allowed. Polkit may forbid it on the work hosts.
- `supervisorctl -c ~/scripts/supervisor.conf status`: what actually runs and what's FATAL.
- `crontab -l`: compare with `manycron diff` to catch unmanaged lines (e.g. messnet's).
- whether `/var/log/journal` exists, and which binaries are present (arbtt, emacs, syncthing, llama-cpp, GPU).

`dee survey` (section 5) automates this. Until it exists, use a one-off
`parallel --nonall` script.

### 4.1 Repo hygiene (one commit in vcsh `dots`, safe on every host)

1. `git rm --cached .config/systemd/user/timers.target.wants/buku_grasp_sync.timer`, and add `.config/systemd/user/*.wants/` to `.gitignore.d/dots`. Each host keeps its local symlink for now.
2. Add `environment.d/50-dee.conf`, `x11-session.target`, `dee-notify@.service` and the `.xsession` change. None of these change running behaviour until something wants them.
3. Remove the `<MANAGED BY DRON>` units from dron's control.

### 4.2 Pilot on hokum, by hand, before the tool exists

Write the units from section 2.3 and drop-ins by hand, and enable them on
hokum only (`systemctl --user enable`, writing into the now-ignored `*.wants/`).
Cut over one service at a time:

```sh
supervisorctl -c ~/scripts/supervisor.conf stop syncthing
systemctl --user enable --now syncthing.service
# verify: web-ui → http://syncthing.hokum.localhost:8484/ ; journalctl --user -u syncthing
```

Order, from least to most disruptive: promnesia → emacs-org-mcp →
syncthing → emacs X daemons (after logging into X with the new `.xsession`)
→ arbtt and voxtype → the broken ones once fixed.

When `supervisorctl status` shows nothing running: `supervisorctl
shutdown`, then remove the `supervisord` fragment from
`[crontabs.hokum]` and `manycron apply hokum`.

Cron jobs: for each, install and start the timer, **then remove its line
from manycron in the same sitting**, so nothing runs twice (two concurrent
restic runs, for instance). `systemctl --user list-timers` should show the
next run. Use `systemctl --user start backup.service` for a test run.

messnet: `messnet uninstall cron && messnet install systemd`, then check
`messnet state` still updates.

Reboot hokum once with nobody logged in, and confirm the `always` units are
up (via ssh) and the `session` units aren't.

### 4.3 Build dee (section 5) from what the pilot taught

Replace the hand enables on hokum with `dee sync`, and check it reaches the
same state: `dee diff` is empty and nothing restarts.

### 4.4 Roll out per account

Order: **haiku** (seat, like hokum) → **hal** (headless home) →
**hierocles** (work hub; ssh-tun depends on it, so do this during a quiet
time) → **wcgpu0** (work GPU, with web-ui and agentsview) → **heather**, **yobox**, **yozen** (after onboarding).

On each account:

1. `vcsh dots pull`, `uv tool upgrade` the upgraded services, then `loginctl enable-linger` (or apply the fallback in section 4.6).
2. By hand: for each supervisord program the manifest covers on this host, run `supervisorctl stop` on it (and kill any orphans), then `dee sync` and check `dee status`. Once all are moved, shut supervisord down.
3. By hand: for each manycron fragment with a timer equivalent, check that `dee sync` has the timer active, then remove the fragment from this host's manycron entry and run `manycron apply <account>`.
4. `messnet uninstall cron && messnet install systemd`. `ssh-tun install`. `web-ui install`.
5. `dee status` is green. Reboot when convenient to prove linger startup.

`supervisor.conf` and the manycron fragments are shared, so they stay in
place until the **last** account has migrated. Removing a fragment from
one host's entry doesn't affect the others.

### 4.5 Retire the old tools

After every account is done:

- `git rm ~/scripts/supervisor.conf` and remove supervisord from the
  packages I install. Remove `web-ui/examples/supervisor.conf` or replace it
  with a systemd example.
- manycron's config is now empty, or holds only the fallback hosts from
  section 4.6. Either retire manycron or keep it just for those.
- Stop using dron.

### 4.6 Hosts without linger or without a usable user manager

If a work host refuses `enable-linger`, the user manager runs only while I
have a session there. Options, from most to least preferred:

1. Ask the admins to enable linger. It's a one-line, low-risk change.
2. Leave the `always` units there as session-bound. That's acceptable if I'm
   usually logged in through a persistent tmux and ssh-tun session.
3. Keep a single cron `@reboot` fallback that runs the few services that
   must survive. In the manifest that's `fallback = "cron"` on the host, and
   dee generates a manycron fragment for it, so manycron keeps a narrow role.

---

## 5. A new CLI tool: `dee`

### 5.1 Is it warranted?

Yes, but it should stay small. Plain systemd plus vcsh gets most of the way
(generic units, `ConditionHost=`, enabling by hand on each host). Three
things make a tool worth having:

- **Per-host selection from one shared file.** A `ConditionHost=` list in
  each unit scatters the host matrix across many files, has no tags, and
  still needs per-host `enable`. The current tracked `*.wants/` symlink shows
  how that goes wrong.
- **Change-aware, non-interrupting apply (goal 3).** This means digests and
  an `on_change` policy. Nothing in stock systemd decides which services to
  restart after a `git pull`.
- **Fleet operations.** manycron already exists because doing this across
  five accounts by hand gets old, and dee replaces its role for services.

ssh-tun, web-ui and messnet already each generate their own units. dee
doesn't replace that. It treats them as `foreign`, reports on them, and
manages only its own units.

### 5.2 Scope

Python, click, installed with `uv tool install`, the same as manycron and
ssh-tun. It reuses ssh-tun's selector parser and digest-marked unit approach,
and manycron's ssh fan-out.

| command | does |
|---|---|
| `dee sync` | Make this host match the manifest: generate targets and drop-ins, `daemon-reload`, start or stop by selection, apply `on_change` to changed units. Idempotent. Run by `dee-sync.path` and the vcsh hook |
| `dee diff` / `dee plan` | What `sync` would do, without doing it |
| `dee status [--all]` | Per unit: selected?, active?, failed?, pending change?, binary newer than process? `--all` fans out over ssh to every account in the manifest |
| `dee apply --pending [UNIT…]` | Run the deferred restarts now |
| `dee logs UNIT` | `journalctl --user -u`, locally or on `--host` |
| `dee survey [--all]` | The preflight in section 4.0 |
| ~~`dee migrate supervisord\|cron`~~ | Dropped 2026-11-26: the supervisord and manycron cutover is done by hand on each host. Was: | The one-time cutovers in section 4.4. Reads `supervisor.conf` and the manycron config to propose manifest entries (`--emit`) and performs the stop/start/verify swap |
| `dee install` | Installs `dee-sync.path`, `dee-sync.service` and `dee-notify@.service` into `~/.local/share/systemd/user`, and the vcsh hook |

It emits `dee.sync.v1` events to messnet, so `messnet tui` and `web`
show when each host last applied config and whether anything failed.

Out of scope: system (root) units, containers, and replacing systemd's own
CLI. For anything ad hoc, use `systemctl --user`.

### 5.3 Milestones

1. **M1 `sync`, `diff`, `status`** for local units: enough to replace the hand enables on hokum (section 4.3).
2. **M2 `on_change` policies, `dee-sync.path`, the vcsh hook, `apply --pending`** (goal 3).
3. **M3 `status --all`, `survey`, `logs --host`** (fleet).
4. ~~**M4 `migrate supervisord|cron`**~~: dropped; the cutover is done by hand.
5. **M5 messnet events and `dee-notify@`.**

---

## 6. Ongoing management

- **Add or change a service:** write or edit the unit in `~/.config/systemd/user/`,
  add an entry to `~/.config/dee/config.toml`, `vcsh dots commit` and push,
  then `vcsh-extra sync` (or wait for the hourly fetch, which also pulls).
  Each host's `dee sync` applies it according to `on_change`.
- **Host-specific tweak:** an `[overrides.<host>.<unit>]` drop-in in the
  manifest. Don't use a host-specific file in vcsh.
- **See what's going on:** `dee status --all`, `systemctl --user
  list-timers`, `journalctl --user -u X -f`, failures in messnet.
- **New account:** add it to `[hosts]` in the dee, ssh-tun and web-ui
  configs, then `vcsh clone`, `uv tool install dee ssh-tun web-ui messnet`,
  `loginctl enable-linger`, `dee install && dee sync`.
- **Upgrade a service binary:** `uv tool upgrade X`, then `dee status` shows
  it pending, then `dee apply --pending X` when convenient.

---

## 7. Decisions (answers of 2026-11-26)

1. heather is in scope. helios is gone. yobox and yozen (home LAN) are
   added and need onboarding. Two macOS laptops will come later, so the
   manifest and core must allow non-systemd (launchd) accounts.
2. Linger is allowed on every host but isn't enabled everywhere yet. Enable
   it during each account's rollout. Section 4.6's fallbacks are only a backstop.
3. agentsview runs locally and is reached through web-ui. All PostgreSQL push
   config gets deactivated.
4. arbtt runs only on haiku, heather and hierocles, during their X11
   session. grasp-server runs in every X11 session. llama-cpp-embedding is
   reworked separately (section 3).
5. Whether restic over `cron-ssh` works under systemd is unknown, so it needs testing.
6. The name is **dee**, for both the repo and the tool. dee may grow to
   handle other cross-account "meta" configuration, so its core (hosts and
   tags manifest, selectors, ssh fan-out) is kept separate from the systemd part.
7. Background from the earlier chat is in `initial-chat.md`. Points from it
   that the plan adopts:
   - track sources and generate per-host files;
   - `sync` disables managed units that are no longer wanted, matched by
     glob, so deleted units don't keep running;
   - check `NeedDaemonReload`;
   - for ssh-tun, ControlMaster `ssh -O forward` / `-O cancel` can change
     forwards without dropping connections.

Remote survey results are in `docs/survey/`, and work items are in beads (`bd ready`).

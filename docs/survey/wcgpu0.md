# bviren@wcgpu0 — survey 2026-11-26

## System

| item | value |
|---|---|
| hostname | wcgpu0.phy.bnl.gov |
| OS | **Debian 12 (bookworm)**, kernel 6.1.0-23 |
| systemd | **252** (252.26-1~deb12u2) |
| user manager | `degraded` (xdg-desktop-portal{,-gtk}.service failed, which is harmless headless) |
| Linger | yes (polkit implicit yes) |
| dbus-user-session / libpam-systemd | installed |
| /var/log/journal | present |
| display manager | gdm3, **inactive** (a headless GPU server) |
| uptime | 160 days |

## supervisord

The user supervisord is a **uv tool** (`~/.local/bin/supervisord`, pid 1530151).
It was started **by hand** on Nov 18 from `session-36472.scope` (an ssh login),
since there is no crontab. It survives because the session scope lingers.

| program | state |
|---|---|
| arbtt | FATAL: no /usr/bin/arbtt-capture |
| emacs-atomic-chrome, emacs-sticky | FATAL: no `/usr/local/bin/emacs` (only /usr/bin/emacs 30.1) |
| emacs-org-mcp | FATAL: exited too quickly |
| grasp-server | FATAL |
| llama-cpp-embedding | FATAL (llama-server *is* present in ~/opt) |
| promnesia-server | RUNNING |
| syncthing | RUNNING |

## crontab

`no crontab for bviren`. This matches manycron (`lines = []`, no fragments).
supervisord therefore has **no @reboot** here.

## systemd user units

`~/.config/systemd/user`: agentsview-pg-watch.service,
`default.target.wants/agentsview-pg-watch.service`, buku_grasp_sync.* (symlinks to
**`/home/bv/...`**, a path that does not exist for user bviren), tailreceive.service,
masks (gvfs-daemon, pipewire.{service,socket} → /dev/null), `podman.service.d/`,
`sockets.target.wants/podman.socket`. `~/.local/share/systemd/user` is absent.

| unit | state |
|---|---|
| agentsview-pg-watch.service | **enabled, running**, but failing to push (see below) |
| web-ui-proxy, web-ui-maggie-{firep,xero,xerosere}, web-ui-files-html | running, all **transient** (no persistent unit, so no restart at boot) |
| buku_grasp_sync.timer | enabled via vcsh symlink, dangling |
| ssh-agent.service | masked. gpg-agent-ssh.socket active. No SSH_AUTH_SOCK/DISPLAY in the manager env |

## Processes

- `agentsview serve` (pid 3320097) is a child of `agentsview pg push --watch` (3320023), on 127.0.0.1:8080. It was **not** started by web-ui, although web-ui config.toml has a `[services.agentsview]` entry.
- No emacs daemons (only a tramp-rpc server), no messnet, no ssh-tun.

## Tools

vcsh 1.20190621, uv 0.9.25, ssh-tun 0.1.0 (installed, but no config and no
units), web-ui 0.1.0, agentsview, manycron, syncthing, /usr/bin/emacs 30.1,
keychain, supervisord (uv), ~/opt/llama-cpp/bin/llama-server.
GPU: **2× RTX 4090 (24 GiB)**, driver 555.42.06.
Absent: **messnet**, arbtt-capture, recollindex, restic, /usr/local/bin/emacs.

## vcsh

Only `dots` (in sync). It has 2 modified files: `.config/bwrap-cwd/brain.sh`,
`.config/web-ui/config.toml`. Present: ~/scripts, ~/.config/manycron,
~/.config/web-ui/config.toml. Missing: ssh-tun and messnet config.

## agentsview push

| place | state |
|---|---|
| agentsview-pg-watch.service | **enabled and running**. ExecStart hard-codes the python3.13 site-packages path |
| `default.target.wants/agentsview-pg-watch.service` | symlink present |
| `~/.agentsview/config.toml` | `[pg] url = <redacted>` (localhost:5432) |
| `~/.agentsview/pg-watch-health.json` | **failing since 2026-11-24**: connection refused on 127.0.0.1:5432 (the haiku tunnel is not there) |
| `~/.agentsview/pg-watch.3320023.json` | runtime state of the watcher |
| cron | none |

**To deactivate:** `systemctl --user disable --now agentsview-pg-watch.service`
(this also stops the `agentsview serve` child, so web-ui would then need to start
agentsview on demand), remove the unit, and remove `[pg]` from config.toml.

# bv@hokum (local) — survey 2026-11-26

## System

| item | value |
|---|---|
| hostname | hokum (no FQDN) |
| OS | Debian GNU/Linux 13 (trixie), kernel 6.12.101+deb13 |
| systemd | 257.13-1~deb13u1 |
| user manager | `degraded` (buku_grasp_sync.service failed) |
| Linger | yes (polkit `set-self-linger`: implicit yes) |
| dbus-user-session / libpam-systemd | installed / installed |
| /var/log/journal | present |
| uptime | 14 days |

## supervisord

Two supervisords: the system one (`/etc/supervisor/supervisord.conf`,
`supervisor.service`, conf.d empty) and the user one
(`supervisord -c ~/scripts/supervisor.conf`, pid 2290, started at boot by cron).

| program | state |
|---|---|
| arbtt | FATAL: `/usr/bin/arbtt-capture` missing |
| emacs-atomic-chrome | RUNNING |
| emacs-org-mcp | RUNNING |
| emacs-sticky | RUNNING |
| grasp-server | FATAL: exited too quickly. **But** an orphan `grasp_server.py` (pid 2436, ppid 1) has been running since boot (Nov 11) |
| llama-cpp-embedding | FATAL: exited too quickly. **But** an orphan `llama-server` (pid 2437, ppid 1) has been running since boot |
| promnesia-server | RUNNING |
| syncthing | RUNNING |

The orphans hold their ports (llama-server :8080, grasp's port), so the copies supervisord restarted
on Nov 18 die at once. These "FATAL" states are really "the old child was never
stopped" (no `stopasgroup`/`killasgroup`), not broken programs. This changes the
reading of plan.md section 1.2.

## crontab

`crontab -l` fails inside the sandbox (`crontabs/bv/: fopen: Permission denied`).
I read it with `ssh bv@hokum crontab -l`:

```
# BEGIN MANYCRON
@reboot supervisord -c $HOME/scripts/supervisor.conf
0 5  * * * RCLCRON_RCLINDEX= RECOLL_CONFDIR=$HOME/.recoll recollindex
0 * * * * $HOME/scripts/vcsh-extra cron
43 3 * * * /home/bv/scripts/backup full
# END MANYCRON
# BEGIN messnet serve (managed by 'messnet install cron'; ...)
@reboot PATH=... /home/bv/.local/bin/messnet serve
*/10 * * * * PATH=... /home/bv/.local/bin/messnet serve
# END messnet serve
```

- The MANYCRON block matches manycron `crontabs.hokum`.
- **Unmanaged:** the messnet block (`@reboot` plus a `*/10` watchdog). messnet pid 2412 was started by cron at boot.

## systemd user units

`~/.config/systemd/user`: agentsview-pg-watch.service (file, not in vcsh),
buku_grasp_sync.{service,timer} (symlinks to `~/.config/dron/units/`, which exists
here), tailreceive.service, voxtype.service,
`graphical-session.target.wants/voxtype.service`,
`timers.target.wants/buku_grasp_sync.timer` (tracked in vcsh dots).
`~/.local/share/systemd/user` does not exist.

| unit | state |
|---|---|
| buku_grasp_sync.timer | enabled, fires daily at 00:00; the service **failed** |
| voxtype.service | enabled (graphical-session.target.wants), never starts |
| agentsview-pg-watch.service | disabled, inactive |
| tailreceive.service | disabled |
| ydotool.service | enabled and running (not in the plan) |
| ssh-agent.service | active (`SSH_AUTH_SOCK=/run/user/1001/openssh_agent`); gcr-ssh-agent.socket and gpg-agent-ssh.socket also active, so three ssh agents compete |

No ssh-tun, web-ui or messnet units are installed.

## Session / X11

- lightdm is active. `~/.xsession` execs herbstluftwm (pid 2849) on Xorg :0.
- `graphical-session.target`: **inactive**.
- The user-manager environment has `DISPLAY=:0` and `XAUTHORITY=~/.Xauthority`.

## Tools

| tool | present |
|---|---|
| vcsh | yes (`vcsh UNKNOWN` version) |
| uv | 0.13.5 (via mise) |
| ssh-tun | **no** |
| web-ui | 0.1.0 |
| messnet | yes |
| agentsview | v0.32.1 |
| manycron | yes |
| syncthing | v1.29.5 |
| emacs | /usr/local/bin/emacs 31.1 (no /usr/bin/emacs); `~/.local/bin/emacs` wrapper |
| arbtt-capture | **no** |
| recollindex, restic 0.18.0, keychain | yes |
| nvidia-smi | GTX 1650 Max-Q, 4 GiB, driver 550.163.01 |
| llama-server | ~/opt/llama-cpp/bin/llama-server present |

## vcsh

Repos: bbdb, dots, git, mr, ssh, systemd, tmux, wcdo, weechat.
- dots: in sync with origin, 1 modified file.
- ssh: ahead 2. weechat: ahead 1. bbdb: behind 7.
- Note that `vcsh dots status --terse` is not a valid option. I used `status -sb`.

Present: ~/scripts, ~/.config/manycron, ~/.config/web-ui/config.toml,
~/.config/messnet/config.toml. Missing: ~/.config/ssh-tun/config.toml.

The `Include config.local` in `~/.ssh/config` is a dangling target: the
`config.local -> config.hokum` symlink does not exist.

## agentsview push

| place | state |
|---|---|
| `~/.config/systemd/user/agentsview-pg-watch.service` | disabled and inactive. ExecStart hard-codes `.../uv/tools/agentsview/lib/python3.12/site-packages/agentsview/bin/agentsview pg push --watch` |
| `~/.agentsview/config.toml` | has a `[pg] url = postgres://<redacted>` (localhost:5432, which needs a tunnel to haiku) |
| `pg push` process | none |
| `~/.agentsview/pg-watch.log` | last written Jul 5, ends with connection refused to 127.0.0.1:5432 |
| cron | none |

**To deactivate:** remove or comment out `[pg]` in config.toml, and delete or mask
the stale unit file (it is already disabled).

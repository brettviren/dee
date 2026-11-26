# bviren@hierocles — survey 2026-11-26

## System

| item | value |
|---|---|
| hostname | hierocles.phy.bnl.gov |
| OS | Debian 13 (trixie), kernel 6.12.85+deb13 |
| systemd | 257.9-1~deb13u1 |
| user manager | running (only because sessions are open; uptime 203 days) |
| Linger | **no**. Polkit `set-self-linger` is implicit yes, so `loginctl enable-linger` should work |
| dbus-user-session / libpam-systemd | installed |
| /var/log/journal | present |

## supervisord

- Only the **system** supervisord runs (`supervisor.service`).
- The user supervisord is **not running**: `supervisorctl` reports `unix:///home/bviren/.cache/supervisor/socket no such file`. The `@reboot` line exists, so it died at some point after the May 6 boot.
- syncthing runs **outside supervisord**, started by hand as `syncthing --no-browser` (pid 3645401, Oct 2, monitor child 687548) inside `session-10390.scope`. It uses the default GUI address, not the unix socket web-ui expects.

## crontab

```
# BEGIN MANYCRON
0 1 * * * $HOME/public_html/wire-cell/update-doxy.sh
@reboot supervisord -c $HOME/scripts/supervisor.conf
0 * * * * $HOME/scripts/vcsh-extra cron
# END MANYCRON
```

This matches manycron `crontabs.hierocles`. There are no unmanaged lines.

## systemd user units

`~/.config/systemd/user`: buku_grasp_sync.* (symlinks to `/home/bv/...`,
dangling), tailreceive.service, `timers.target.wants/buku_grasp_sync.timer`.
No `~/.local/share/systemd/user`. No failed units.
gnome-keyring-daemon and gcr-ssh-agent.socket are enabled. ssh-agent.service is inactive.

## Session / X11

- lightdm active. herbstluftwm `--locked` on Xorg :0, under `/usr/bin/ssh-agent /usr/bin/im-launch`.
- `graphical-session.target`: inactive.
- The manager env has DISPLAY and XAUTHORITY, but no SSH_AUTH_SOCK.

## Tools

vcsh, uv **0.7.13** (old), manycron, syncthing, /usr/bin/emacs 30.1, keychain,
supervisord (Debian package). GPU: **GTX 1060 3 GB**.
Absent: **ssh-tun** (plan.md calls hierocles "the ssh-tun hub"; it is only the
*target* of haiku's tunnels), **web-ui**, **messnet**, **agentsview**,
arbtt-capture, recollindex, restic, /usr/local/bin/emacs, ~/opt/llama-cpp.

## vcsh

Repos: bbdb (1 modified), dots (clean, in sync). Present: ~/scripts,
~/.config/manycron, and `~/.config/web-ui/config.toml` (from vcsh, although web-ui
is not installed). Missing: ssh-tun and messnet config.

## agentsview push

| place | state |
|---|---|
| unit / process / cron | none (agentsview is not installed) |
| `~/.agentsview/config.toml` | has `[pg] url = <redacted>`. It is dormant |
| `~/.agentsview/pg-client.sh` | notes only |

**To deactivate:** only the `[pg]` stanza in config.toml, for hygiene.

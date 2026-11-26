# heather: survey 2026-11-26 (bviren@heather)

A BNL laptop, now on the home LAN. ssh config: `Host heather helios` → `%h.pigeon-alpha.ts.net`, User bviren.

## System

| item | value |
|---|---|
| OS / kernel | Debian 13 (trixie), 6.12.107 |
| systemd | 257.13. User manager `running` |
| Linger | **no** |
| journal | `/var/log/journal` present |
| dbus-user-session, libpam-systemd | installed |
| X11 | lightdm active. herbstluftwm (`~/.xsession`). `graphical-session.target` inactive |
| user-manager env | `DISPLAY=:0`, `XAUTHORITY`, `SSH_AUTH_SOCK=/run/user/1001/openssh_agent` |
| ssh agents enabled | ssh-agent.socket, gcr-ssh-agent.socket, gpg-agent-ssh.socket, gnome-keyring-daemon (too many again) |

## Services

- **No user supervisord is running.** The crontab's `@reboot supervisord -c
  $HOME/scripts/supervisor.conf` evidently fails, so `~/.cache/supervisor/socket`
  doesn't exist. Only the *system* supervisord (`/etc/supervisor`) runs.
- **syncthing already runs as the packaged systemd user unit** (`syncthing.service` enabled), without the gui.sock option.
- `yubikey-touch-detector`, `pulseaudio` and `pipewire` are enabled (desktop stock).
- `~/.config/systemd/user`: `buku_grasp_sync.{service,timer}`, `tailreceive.service` and `timers.target.wants` (all from vcsh).

## cron (unmanaged: heather isn't in manycron)

```
@reboot supervisord -c $HOME/scripts/supervisor.conf
0 * * * * $HOME/scripts/vcsh-extra cron
```

## Tools

- Present: vcsh, uv (mise shim), manycron, syncthing, `/usr/bin/emacs`, `/usr/bin/arbtt-capture`, keychain.
- Absent: ssh-tun, web-ui, messnet, agentsview (not on PATH, though `~/.agentsview` exists), recollindex, restic, nvidia-smi, `/usr/local/bin/emacs`.

## vcsh

The repos are `bbdb`, `dots` and **`dot-ssh`**. The name differs from the other hosts' `ssh`; check this.
`dots` is behind origin by 1 and has local modifications (`.config/clones/config.toml`, `.config/mise/config.toml`, `.ssh/config`).

## Changes made 2026-11-26 (with user approval)

- Commented out `[pg]` in `~/.agentsview/config.toml`, with a backup in `~/.local/state/dee/retired/`. There was no push unit to disable.

## Actions

- Enable linger. Add heather to manycron, or straight to dee timers.
- Install the uv tools ssh-tun, web-ui and messnet, and agentsview if wanted.
- Note that the supervisor.conf emacs programs use `/usr/local/bin/emacs`, which heather doesn't have. arbtt is installed, which suits its arbtt plan.
- Reconcile `dot-ssh` with the `ssh` repo name, and fix the dirty `dots` checkout.
- Add a drop-in for syncthing's gui.sock (the same plan as everywhere).

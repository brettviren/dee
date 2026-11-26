# bv@haiku — survey 2026-11-26

## System

| item | value |
|---|---|
| hostname | haiku.home.local |
| OS | Debian 13 (trixie), **running kernel 6.5.0-0.deb12.4** (a bookworm-backports kernel; it has not been rebooted into a trixie kernel since the upgrade, uptime 63 days) |
| systemd | 257.9-1~deb13u1 |
| user manager | running |
| Linger | yes (polkit implicit yes) |
| dbus-user-session / libpam-systemd / systemd-container | all installed |
| /var/log/journal | present |
| other | system `postgresql@17-main` (the agentsview PG server), `supervisor.service` (conf.d empty), podman.socket |

## supervisord (user, pid 1849936)

It was restarted on Nov 18 from inside `user@1000.service`, not by cron @reboot.

| program | state |
|---|---|
| arbtt | FATAL: exited too quickly |
| emacs-atomic-chrome | EXITED (Nov 24) |
| emacs-org-mcp | RUNNING. **Plus** an orphan `emacs --fg-daemon=org-mcp` (pid 2151, ppid 1, since Sep 23) |
| emacs-sticky | RUNNING |
| grasp-server | FATAL. **But** an orphan `grasp_server.py` (pid 2154, ppid 1, since Sep 23) is running |
| llama-cpp-embedding | FATAL (no ~/opt/llama-cpp here) |
| promnesia-server | RUNNING |
| syncthing | RUNNING |

These are the same orphan-after-restart problem as on hokum.

## crontab

```
# BEGIN MANYCRON
HOSTNAME=haiku
* * * * * ping -c 1 192.168.1.1 > /dev/null 2>&1
@reboot supervisord -c $HOME/scripts/supervisor.conf
0 * * * * $HOME/scripts/vcsh-extra cron
0 5  * * * RCLCRON_RCLINDEX= RECOLL_CONFDIR=$HOME/.recoll recollindex
43 3 * * * /home/bv/scripts/backup full
# END MANYCRON
# BEGIN messnet serve (managed by 'messnet install cron')
@reboot PATH=... messnet serve
*/10 * * * * PATH=... messnet serve
# END messnet serve
```

- The MANYCRON block matches manycron. The deployed ping line has `> /dev/null`, while config.toml has `/dev/null` without the `>`, so the config is buggy and the deployed crontab is the corrected one. Worth checking with `manycron diff`.
- **Unmanaged:** the messnet block. The running messnet (pid 1279364) lives in `session-29474.scope`, so it was started by hand from an ssh session on Oct 11.

## systemd user units

`~/.config/systemd/user`: agentsview-pg-watch.service, buku_grasp_sync.*
(the symlinks dangle because `~/.config/dron/units` is missing here),
tailreceive.service, `default.target.wants/` → agentsview-pg-watch and 4 ssh-tun units plus ssh-tun-sync.path.
`~/.local/share/systemd/user`: 5 `ssh-tun-*.service`, ssh-tun-sync.{path,service}.

| unit | state |
|---|---|
| ssh-tun-gitea-home.{hierocles,wcgpu0}, ssh-tun-sshst.{hierocles,wcgpu0} | enabled, running |
| ssh-tun-bnl.hierocles.service | running but **static** (not enabled, so it won't come back after a reboot) |
| ssh-tun-sync.path | enabled, waiting |
| web-ui-proxy, web-ui-tunnel-wcgpu0, web-ui-wckb-kb | running as **transient** units (`/run/user/1000/systemd/transient/`). Nothing restarts the proxy after a reboot |
| agentsview-pg-watch.service | **enabled, running** |
| buku_grasp_sync.timer | enabled via the vcsh symlink, unloadable (dangling) |
| failed units | none |
| ssh agents | ssh-agent.service active, but `SSH_AUTH_SOCK` in the manager env is gpg-agent's (`gnupg/S.gpg-agent.ssh`). herbstluftwm also runs under its own `/usr/bin/ssh-agent` |

## Session / X11

- lightdm. herbstluftwm (`--locked`) on Xorg :0 under `ssh-agent`.
- `graphical-session.target`: inactive.
- The manager env has DISPLAY and XAUTHORITY.

## Tools

vcsh, uv 0.11.32 (mise), ssh-tun 0.1.0, web-ui 0.1.0, messnet, agentsview v0.33.1,
manycron, syncthing, `/usr/local/bin/emacs` 31.1 (no /usr/bin/emacs),
**arbtt-capture present** (so the arbtt FATAL is a runtime failure, likely
DISPLAY or X auth, not a missing binary), recollindex, restic 0.18.0, xpra.
GPU: **GTX 750 Ti, 2 GiB**.
Absent: **keychain** (which `vcsh-extra cron` uses), ~/opt/llama-cpp.

## vcsh

Repos: bbdb (ahead 2), dots (clean, in sync). Present: ~/scripts,
~/.config/manycron, and all three configs (ssh-tun, web-ui, messnet).

## agentsview push

| place | state |
|---|---|
| agentsview-pg-watch.service | **enabled and running** (pid 2073 `agentsview pg push --watch`, since Sep 23). It pushes to the local postgres on haiku. ExecStart hard-codes the python3.12 site-packages path |
| `default.target.wants/agentsview-pg-watch.service` | symlink present |
| `~/.agentsview/config.toml` | `[pg] url = <redacted>` |
| `~/.agentsview/pg-init.sh`, `pg-client.sh` | setup notes only, nothing runs them |
| postgresql@17-main (system) | serves db `agentsview`. It is the push target for every host (via tunnels or LocalForward) |
| cron | none |

**To deactivate:** `systemctl --user disable --now agentsview-pg-watch.service`,
remove the unit file, and remove `[pg]` from config.toml. Optionally retire the
postgres DB or service; that is the user's choice.

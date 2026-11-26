# bv@yobox — survey 2026-11-26

This is a home-LAN machine. It is not yet in manycron and not in the cross-account config.

## System

| item | value |
|---|---|
| hostname | yobox (no FQDN; `/etc/hosts` 127.0.1.1) |
| reachable as | `yobox` → tailscale MagicDNS 100.94.129.63. `~/.ssh/config` on hokum has **no** entry for it, so it falls through to the `Match host *` defaults |
| OS | Debian 13 (trixie), kernel 6.12.85+deb13 |
| systemd | 257.13-1~deb13u1 |
| user manager | `starting` on the first probe, then `running`. It only exists while an ssh session is open |
| Linger | **no** (polkit implicit yes) |
| dbus-user-session / libpam-systemd | installed |
| /var/log/journal | present, `Storage=persistent` |
| display manager | lightdm **inactive**. No Xorg running |
| GPU | none (no nvidia-smi) |

## Services

- No supervisord, either installed (`supervisorctl` absent) or running.
- `crontab -l`: `no crontab for bv`.
- None of syncthing, emacs daemons, messnet, web-ui, ssh-tun or agentsview are running.
- systemd user units: only the vcsh-shipped buku_grasp_sync.* (dangling, no `~/.config/dron/units`), tailreceive.service, `timers.target.wants/buku_grasp_sync.timer`. No failed units.

## Tools

| present | absent |
|---|---|
| vcsh, uv 0.9.13, syncthing, /usr/bin/emacs 30.1, restic 0.18.0 | supervisord, **keychain** (needed by `vcsh-extra cron`), **manycron**, ssh-tun, web-ui, messnet, agentsview, recollindex, arbtt-capture, /usr/local/bin/emacs, ~/opt/llama-cpp, nvidia-smi |

## Integration state (what is missing)

- vcsh: only `dots` (origin `gogs@haiku.pigeon-alpha.ts.net:bv/dots.git`, in sync). Missing compared to hokum: `ssh`, `bbdb`, `mr`, `git`, `systemd`, `tmux` and the rest.
- `~/.ssh/` is a **plain copy** made Oct 3 (config, config.{haiku,heather,helios,hokum}). It is not vcsh-managed, and there is no `config.yobox` or `config.local`.
- `authorized_keys` has bv@hal, bv@haiku, bv@hokum.
- `~/scripts` is a plain copy made Oct 3 (370 files). Its `supervisor.conf` is an **older version** without `[program:promnesia-server]`.
- `~/.agentsview/config.toml` is an old-format copy (with `claude_project_dirs` pointing at `/home/bviren/...`) and has a `[pg] url`.
- There is no manycron `[crontabs.yobox]` entry, and it is not in the vcsh-hosts lists.
- None of web-ui, messnet or ssh-tun config exist.

## agentsview push

Nothing runs it. Only the `[pg]` stanza in the copied `~/.agentsview/config.toml`
exists, and removing it (or the whole stale `~/.agentsview`) is enough.

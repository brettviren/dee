# Account survey — 2026-11-26

This is the per-account preflight (plan.md §4.0). It was strictly read-only:
nothing was started, stopped, enabled or edited on any host.

## How it was run

The sandbox hides the normal ssh config defaults, and `~/.ssh` is read-only, so
ControlMaster cannot be used. Every connection used this recipe:

```sh
timeout 90 ssh -F ~/.ssh/config -o BatchMode=yes -o ConnectTimeout=8 \
    -o ControlMaster=no -o ControlPath=none -o ForwardX11=no ACCOUNT 'bash -s' < survey.sh
```

- Two bundled scripts ran on each host: identity/systemd/supervisord/cron/units/processes/tools/vcsh/agentsview, then process origins (ppid, start time, cgroup unit), transient units, polkit linger and vcsh detail.
- hokum ran the scripts locally. `crontab -l` is blocked by the sandbox, so for hokum only it ran via `ssh bv@hokum`.
- Secrets are redacted: `[pg] url`, auth_token, cursor_secret.

Per-host files: [hokum](hokum.md), [haiku](haiku.md), [wcgpu0](wcgpu0.md),
[hierocles](hierocles.md), [yobox](yobox.md), [hal](hal.md),
[heather](heather.md), [yozen](yozen.md). helios is gone and was ignored.

## Cross-host summary

| host | account | reachable | OS | systemd | linger | user supervisord | programs actually up | cron lines | X11 / WM | GPU | vcsh repos |
|---|---|---|---|---|---|---|---|---|---|---|---|
| hokum | bv | local | Debian 13 | 257 | yes | running (cron @reboot) | syncthing, promnesia, emacs ×3; grasp + llama as **orphans** (sv says FATAL); arbtt missing | manycron 4 + **messnet 2** | lightdm, herbstluftwm | GTX 1650 4G | 9 (bbdb dots git mr ssh systemd tmux wcdo weechat) |
| haiku | bv | yes | Debian 13 (**kernel 6.5 deb12**) | 257 | yes | running (restarted Nov 18) | syncthing, promnesia, emacs-sticky, org-mcp (+orphan), grasp **orphan**; arbtt FATAL; atomic-chrome EXITED | manycron 5 + HOSTNAME + **messnet 2** | lightdm, herbstluftwm | GTX 750 Ti 2G | bbdb dots |
| wcgpu0 | bviren | yes | **Debian 12** | **252** | yes | running, **started by hand** (uv tool, no cron) | syncthing, promnesia only; emacs ×2 FATAL (no /usr/local/bin/emacs) | none | gdm3 inactive (headless) | 2× RTX 4090 24G | dots |
| hierocles | bviren | yes | Debian 13 | 257 | **no** | **not running** (system supervisord only) | syncthing started by hand in an ssh session | manycron 3 | lightdm, herbstluftwm | GTX 1060 3G | bbdb dots |
| yobox | bv | yes | Debian 13 | 257 | **no** | not installed | nothing | none | lightdm inactive | none | dots |
| hal | bv | **no** (timeout; tailscale offline 199 d) | ? | ? | ? | ? | ? | (manycron: sv, vcsh) | ? | ? | ? |
| heather | **bviren** | **no** (timeout; offline 2 d) | ? | ? | ? | ? | ? | not in manycron | ? | ? | ? |
| yozen | bv | **no**: publickey rejected | Debian 13 (sshd banner) | ? | ? | ? | ? | ? | ? | ? | ? |

Other facts that hold on every reachable host:

- `dbus-user-session` and `libpam-systemd` are installed, and `/var/log/journal` exists.
- polkit `org.freedesktop.login1.set-self-linger` is implicit **yes**, so `loginctl enable-linger` needs no admin, including on the BNL hosts.
- `graphical-session.target` is inactive everywhere.

Service tools by host:

| | hokum | haiku | wcgpu0 | hierocles | yobox |
|---|---|---|---|---|---|
| ssh-tun | — | ✔ (5 units) | ✔ (no config) | — | — |
| web-ui | ✔ (not running) | ✔ (transient) | ✔ (transient) | — (config only) | — |
| messnet | ✔ (cron) | ✔ (manual) | — | — | — |
| agentsview | ✔ | ✔ | ✔ | — | — |
| manycron | ✔ | ✔ | ✔ | ✔ | — |
| keychain | ✔ | **—** | ✔ | ✔ | — |
| /usr/local/bin/emacs | ✔ 31.1 | ✔ 31.1 | — (/usr/bin 30.1) | — (/usr/bin 30.1) | — (/usr/bin 30.1) |
| arbtt-capture | — | ✔ | — | — | — |
| llama-server | ✔ | — | ✔ | — | — |
| recoll / restic | ✔/✔ | ✔/✔ | —/— | —/— | —/✔ |

## Discrepancies vs plan.md

1. **§1.2 FATALs are partly misdiagnosed.** On hokum, grasp-server and llama-cpp-embedding *are* running as orphans (ppid 1) from the boot-time supervisord generation. On haiku, grasp and an extra emacs org-mcp are orphans too. When supervisord restarts, its fresh children die on the ports the orphans hold. The systemd units need `KillMode=control-group` (the default) and the orphans have to be killed at cutover.
2. **The supervisord program set differs per host in practice**, even though the conf is shared. wcgpu0 lacks `/usr/local/bin/emacs` (emacs-* are FATAL). hierocles' user supervisord is dead. yobox's `~/scripts/supervisor.conf` is an older copy with no promnesia. arbtt only exists on haiku, where it still fails.
3. **§1.3 supervisord "@reboot on all except wcgpu0" is not how things run:** wcgpu0 and haiku were started by hand on Nov 18, and on hierocles it is not running at all.
4. **messnet's own cron block** (`@reboot` plus `*/10`) is on hokum and haiku, as plan.md suspected. On haiku the running instance was nevertheless started by hand in an ssh session. messnet is absent from wcgpu0, hierocles and yobox.
5. **§1.1 "hierocles: the ssh-tun hub"**: ssh-tun is not installed on hierocles. haiku is the one running the tunnels, to hierocles and wcgpu0, and ssh-tun is also installed on wcgpu0 (without config). `ssh-tun-bnl.hierocles` on haiku is running but `static` (not enabled).
6. **§1.1 hierocles linger** is not recorded in the plan. It is **no**, as on yobox.
7. **§1.4 buku_grasp_sync**: the vcsh-tracked symlinks point at `~/.config/dron/units`, which exists only on hokum. On wcgpu0 and hierocles they point at `/home/bv/...`, which does not exist for user bviren. So the timer is enabled-but-dangling on every other host.
8. **§1.4 agentsview-pg-watch** is not just "disabled": it is **enabled and running on haiku and wcgpu0** (failing on wcgpu0 since Nov 24, pg on localhost:5432 refused). Its `agentsview serve` child is the agentsview instance on wcgpu0, not web-ui.
9. **§1.5 web-ui** runs as **transient** units (`web-ui-proxy.service` in `/run/user/*/systemd/transient`) on haiku and wcgpu0. Nothing restarts it after a reboot.
10. **§1.1 heather** is the account `bviren@heather` in the ssh config, not bv. **yobox and yozen are not in plan.md at all.**
11. **hal** has been offline for 199 days. It is probably out of scope, but manycron still targets it.
12. haiku's deployed MoCA ping line has `> /dev/null`, while manycron's config.toml has `/dev/null` (missing `>`).
13. **ssh agents:** ssh-agent.service, gcr-ssh-agent.socket and gpg-agent-ssh.socket are all enabled on hokum and haiku, and herbstluftwm is also wrapped in `/usr/bin/ssh-agent` on haiku and hierocles. `SSH_AUTH_SOCK` in the user manager env differs per host (openssh_agent on hokum, gpg-agent on haiku, unset on hierocles and wcgpu0). This matters for ssh-tun and web-ui-tunnel under systemd.
14. haiku runs a bookworm kernel (6.5) on a trixie userland, so it needs a reboot. hokum's `~/.ssh/config` `Include config.local` has no `config.local` symlink.
15. `vcsh dots status --terse` (plan/brief) is not a valid option. Use `status -sb`.

## Per-host action list (issue candidates)

**All hosts**
- Retire the vcsh-tracked `buku_grasp_sync.*` and `timers.target.wants/` symlinks (plan §4.1).
- Kill the orphaned grasp, llama and org-mcp processes at cutover.
- Pick one ssh agent and export its socket into the user manager.
- Stop deploying `agentsview-pg-watch.service`. Remove `[pg]` from every `~/.agentsview/config.toml` (all 5 reachable hosts have one).

**hokum**
- agentsview: delete the disabled `agentsview-pg-watch.service` and remove `[pg]`.
- Install ssh-tun.
- Move the messnet cron block to a unit.
- Fix arbtt (install it or drop the program).
- Add the missing `~/.ssh/config.local` symlink.

**haiku**
- **Deactivate agentsview push:** `disable --now agentsview-pg-watch`, remove the unit and the `default.target.wants` link, remove `[pg]`. Decide on postgresql@17 and the `agentsview` DB.
- Enable `ssh-tun-bnl.hierocles`.
- Make web-ui-proxy persistent (`web-ui gen systemd`).
- Install keychain (used by `vcsh-extra cron`).
- Debug the arbtt runtime failure.
- Fix the ping line in manycron config.
- Reboot into a trixie kernel.

**wcgpu0**
- **Deactivate agentsview push:** `disable --now agentsview-pg-watch` (this also stops the `agentsview serve` child, so let web-ui start it), remove the unit, remove `[pg]`.
- Make web-ui-proxy persistent.
- supervisord has no @reboot here, so bring it into systemd first.
- Drop or host-gate the emacs-*, arbtt and grasp programs. Point llama at the RTX 4090s.
- Decide whether messnet belongs here.
- Note: systemd 252 (bookworm) is the lowest version in the fleet.

**hierocles**
- `loginctl enable-linger bviren` (polkit allows it).
- The user supervisord is dead, and syncthing was started by hand: replace it with `syncthing.service`.
- Remove `[pg]` from the agentsview config.
- Decide whether ssh-tun, web-ui and messnet should be installed (web-ui config is present but the tool is not).
- Upgrade uv (0.7.13).

**yobox**
- Enable linger.
- Bootstrap the cross-account config: vcsh `ssh` and the other repos, replacing the plain `~/.ssh` and `~/scripts` copies; keychain, manycron, uv tools.
- Add a manycron `[crontabs.yobox]` entry and add it to vcsh-hosts.
- Add a `Host yobox` ssh stanza.
- Remove the stale `~/.agentsview`.

**yozen**
- Fix ssh: add hokum's `id_rsa.pub` (bv@hokum) to `authorized_keys` from the console or a password login. Add a ssh config stanza.
- Then run the survey and do the same bootstrap as yobox.

**hal**
- Decide whether it is retired. If so, remove it from manycron, vcsh-hosts and the ssh config.

**heather**
- Retry the survey when it is online, as `bviren@heather`.
- Decide whether it is in scope. It is not in manycron.

**plan.md**
- Update §1.1 to §1.5 with the corrections above.
- Add yobox and yozen.
- Record the hierocles linger state.

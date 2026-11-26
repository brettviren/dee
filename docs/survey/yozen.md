# bv@yozen — survey 2026-11-26 (UNREACHABLE)

- There is no entry in `~/.ssh/config`. The name resolves through tailscale MagicDNS to `yozen.pigeon-alpha.ts.net` (100.69.47.6). `yozen.local` resolves to 192.168.1.173 on the LAN. The host is up (OpenSSH_10.0p2 Debian-7+deb13u4, so trixie).
- `ssh -v bv@yozen` offers these agent keys: `~/.ssh/id_rsa` (bv@hokum, SHA256:GpVgKoWhNQzSRsJFB+HM8juRk7DGtrhu0sglIWpyn6w) and `id_hierocles` (SHA256:0gPQJTmL...). Both are **rejected**, giving `Permission denied (publickey,password)`. `id_haiku` is not in the agent and is not offered.
- **Fix:** add hokum's `~/.ssh/id_rsa.pub` to `bv@yozen:~/.ssh/authorized_keys`, from the console or a password login (`ssh-copy-id -o PreferredAuthentications=password bv@yozen.local`). Also add a `Host yobox yozen` stanza to the vcsh `ssh` repo's config.
- Like yobox, it will need vcsh/dots, keychain, manycron and the rest bootstrapped.

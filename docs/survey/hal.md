# bv@hal — survey 2026-11-26 (UNREACHABLE)

- ssh config: `Host haiku hokum hal handle` → `%h.pigeon-alpha.ts.net`, User bv.
- I tried `hal.pigeon-alpha.ts.net` (100.89.224.4): **connection timed out**. `hal.local` does not resolve, and no LAN address is recorded in any ssh config (only `config.old` has `hal.bandyv` via a gateway that is no longer used).
- `tailscale status` reports hal as **offline, last seen 199 days ago**.
- Status: in manycron (`supervisord`, `vcsh`), but the machine looks retired or powered off. The user needs to decide whether it is still in scope.

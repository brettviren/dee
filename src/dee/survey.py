"""Preflight an account: what it has for running user services (plan.md section 4.0).

One POSIX sh script, fed to ``sh -s`` on each host (directly here, over ssh
elsewhere), prints KEY=VALUE lines.  Nothing on the host is changed and
nothing of dee need be installed there.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from dee import fleet
from dee.config import Host

SCRIPT = r"""
PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$HOME/bin:$PATH"
k() { printf '%s=%s\n' "$1" "$(printf '%s' "$2" | tr '\n' ' ' | sed 's/ *$//')"; }
env_of() { systemctl --user show-environment 2>/dev/null | sed -n "s/^$1=//p"; }
k hostname "$(hostname -f 2>/dev/null || hostname)"
k os "$(. /etc/os-release 2>/dev/null && echo "$NAME $VERSION_ID" || uname -s)"
k kernel "$(uname -r)"
k systemd "$(systemctl --version 2>/dev/null | awk 'NR==1 {print $2}')"
k manager "$(systemctl --user is-system-running 2>/dev/null)"
k linger "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)"
k journal "$([ -d /var/log/journal ] && echo persistent || echo volatile)"
k supervisord "$(pgrep -u "$(id -u)" supervisord 2>/dev/null | wc -l)"
k cron "$(crontab -l 2>/dev/null | grep -cvE '^[[:space:]]*(#|$)')"
k dee "$(command -v dee || echo -)"
k dee_sync "$(systemctl --user is-active dee-sync.path 2>/dev/null)"
k session "$(systemctl --user is-active graphical-session.target 2>/dev/null)"
k failed "$(systemctl --user list-units --state=failed --plain --no-legend 2>/dev/null | awk '{print $1}')"
k display "$(env_of DISPLAY)"
k ssh_auth_sock "$(env_of SSH_AUTH_SOCK)"
missing=
for t in vcsh uv dee ssh-tun web-ui messnet syncthing; do command -v "$t" >/dev/null 2>&1 || missing="$missing $t"; done
k missing "$missing"
k vcsh "$(vcsh list 2>/dev/null)"
"""

COLUMNS = (("OS", "os"), ("SYSTEMD", "systemd"), ("MANAGER", "manager"), ("LINGER", "linger"),
           ("SUPERVISORD", "supervisord"), ("CRON", "cron"), ("DEE", "dee_sync"), ("SESSION", "session"),
           ("FAILED", "failed"), ("MISSING", "missing"))  # fmt: skip


@dataclass
class Survey:
    host: Host
    online: bool = True
    why: str = ""
    facts: dict[str, str] = field(default_factory=dict)

    def get(self, key: str) -> str:
        v = self.facts.get(key, "")
        if key == "failed":
            return str(len(v.split())) if v else "0"
        if key == "dee_sync" and self.facts.get("dee") == "-":
            return "-"
        return v or "-"


def parse(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.isidentifier():
            out[k] = v.strip()
    return out


def survey(host: Host, local: str | None, timeout: float = 60) -> Survey:
    r = fleet.run_one(host, ["sh", "-s"], local, timeout, input=SCRIPT)
    if r.offline:
        return Survey(host, False, r.why)
    return Survey(host, facts=parse(r.stdout))

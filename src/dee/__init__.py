"""dee: one shared manifest for what runs on each of your accounts.

The core (``config``, ``select``, ``fleet``) knows about hosts, tags,
selectors and reaching other accounts over ssh.  What to do on a host lives
in per-domain modules; the first is ``units`` (systemd user units).
"""

__version__ = "0.1.0"

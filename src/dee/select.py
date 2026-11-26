"""Host selectors: which hosts a manifest entry applies to.

The grammar is the one ssh-tun uses, so a selector means the same thing in
every config file:

    "seat"            hosts tagged seat, or named seat
    "home+seat"       tagged home AND seat
    "work+!laptop"    work but not laptop
    "haiku, hokum"    either (a list of strings is the same as joining with commas)
    "*"               every host ("any" is a synonym)

``,`` binds loosest, then ``+``, then ``!``.  There are no parentheses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
WILD = ("*", "any")


class SelectorError(ValueError):
    pass


@dataclass(frozen=True)
class Selector:
    """``"a+b, c+!d"`` is (a and b) or (c and not d)."""

    text: str
    alternatives: tuple[tuple[tuple[bool, str], ...], ...]  # OR of ANDs of (negated, term)

    @classmethod
    def parse(cls, value: str | list[str]) -> Selector:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
            raise SelectorError('expected a host selector string, like "home+seat"')
        joined = ",".join(value)
        alts = []
        for alt in joined.split(","):
            terms = []
            for t in alt.split("+"):
                t = t.strip()
                neg = t.startswith("!")
                t = t[1:].strip() if neg else t
                if not t or not (t in WILD or NAME_RE.match(t)):
                    raise SelectorError(f"bad selector {joined!r}")
                terms.append((neg, t))
            alts.append(tuple(terms))
        return cls(", ".join(v.strip() for v in value), tuple(alts))

    def matches(self, name: str, tags: Iterable[str] = ()) -> bool:
        have = {name, *tags}

        def has(term: str) -> bool:
            return term in WILD or term in have

        return any(all(has(t) != neg for neg, t in alt) for alt in self.alternatives)

    def terms(self) -> set[str]:
        """Every name or tag the selector mentions (not ``*``)."""
        return {t for alt in self.alternatives for _, t in alt if t not in WILD}

    def __str__(self) -> str:
        return self.text

# How to disable a unit

dee runs a unit on the hosts that its `on` selector matches. To disable a
unit, make it match fewer hosts, or none. The next `dee sync` stops the unit
where it is no longer selected and removes the drop-ins dee wrote for it. The
unit file itself is left alone.

## Everywhere

Keep the definition and select no host with `!*` ("not every host"):

```toml
[units.myunit]
on = "!*"           # disabled; was "home+seat"
```

To enable it again, restore the old selector. An empty selector (`on = ""` or
`on = []`) is an error.

Deleting or commenting out the whole `[units.myunit]` table, along with any
rule that names it, also stops the unit: dee remembers what it manages.

## On some hosts

Narrow the selector:

```toml
on = "home+!haiku"  # home hosts, except haiku
```

or leave `on` as it is and add a rule, which can cover several units:

```toml
[[exclude]]
on = "haiku"
units = ["myunit", "otherunit"]
```

## Apply and check

```sh
dee sync -n         # dry run: expect "stop myunit.service (no longer selected)"
dee sync
dee show host       # myunit is gone from "units:"
```

`dee sync` acts on this host only. The others follow when they get the changed
manifest. After `dee install`, a sync also runs by itself when the manifest
changes, so `dee sync` may find nothing left to do.

## If the unit still runs

- **The selector still matches.** Compare it with the `tags:` line of
  `dee show host HOST`. `!TAG` matches every host that lacks the tag, so if no
  host has it, `!TAG` means every host.

  This is easy to hit with a tag meant for all hosts. In `hosts.toml`,
  `X.tags = ["Y"]` means that a host with `X` also has `Y`, not the reverse:

  ```toml
  [tags]
  all.tags = ["home", "work"]   # wrong: gives no host the tag "all"

  home.tags = ["all"]           # right: every home host is also "all"
  work.tags = ["all"]
  ```

  The built-in `*` needs no tag, and also matches hosts you add later.

- **Something else starts it.** Deselecting only makes dee let go of a unit.
  A package, a socket, a timer or another unit may still start it. To prevent
  that, keep the unit selected and mask it:

  ```toml
  [units.myunit]
  on = "*"
  keep = "masked"
  ```

- **dee never managed it on that host.** Then dee does not stop it. Use
  `systemctl --user stop` (and `disable`, if it was enabled).

## Just for now

`dee stop unit myunit` stops it without changing the manifest. With
`keep = "always"`, it starts again at the next sync or login. To have dee
install a unit but never start it, use `keep = "manual"`; that does not stop
one that is already running.

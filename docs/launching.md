# Launching `claude`

`cswap pin N` writes the pin into `.claude.json`, which Claude Code applies at
startup, so every `claude` started afterwards goes through the pin with no
wrapper. What can go stale is the daemon behind that address: a crash, a
reboot, an upgrade that lost a dependency. `cswap pin --ensure` repairs it
before a launch. It restarts a dead daemon on the same port or, if it cannot,
removes the wiring so the session starts unpinned instead of dialling a port
nothing answers. It prints nothing, always exits 0, and does nothing when no
pin is set.

**The trigger is every `claude` launch**, in whatever every launch passes
through: a shell function for hand launches, and the script
`CLAUDE_CODE_PROCESS_WRAPPER` names, so the daemon and background sessions
Claude Code spawns itself are covered too.

**Run it in the background, never in front of the launch.** It returns in
about 70 ms when nothing is pinned (measured; that is interpreter start-up) and
is cheap on a healthy pin (a state read and one loopback connect). With a dead
daemon it can take tens of seconds: up to 10 s waiting for the spawn lock, up
to 10 s for a new daemon to come up, then up to three 1 s probes of the old
port before it unwires. A launch that starts before it finishes uses whatever
wiring was there; a daemon that comes back comes back on the same port, so
that session picks it up.

`cswap run` needs none of this when it starts Claude Code with the default login
and no `CLAUDE_CONFIG_DIR`: it repairs the pin itself before it execs. It leaves
the variable out when your shell exports none, and drops an exported one when it
knows the account (`cswap run N`, or a mapped directory). With a profile of its
own, or with the variable passed on, it neither repairs nor adds the pin. A
profile `cswap run` made whose config is already wired still uses the pin: run
`cswap pin --ensure` before that launch. It repairs the pin and never writes the
pin's account or wiring into that profile. From such a profile `--ensure` works
on `~/.claude.json`, not on a `CLAUDE_CONFIG_DIR` your shell exported before
`cswap run` replaced it. With `CLAUDE_CONFIG_DIR` naming the profile, it removes
a wiring there whose port no longer answers, and that launch then runs without
the pin. Without the variable, such a profile stays wired to the dead port.
`cswap pin <account>` typed in a shell whose `CLAUDE_CONFIG_DIR` names such a
profile pins `~/.claude.json` too. cswap's TUI opened there refuses to pin and
names that command.

## Interactive shells

The same line works in `~/.zshrc` and in `~/.bashrc`:

```bash
claude() { (cswap pin --ensure >/dev/null 2>&1 &); command claude "$@"; }
```

The subshell keeps the background job out of your shell's job table, so there
are no `[1] Done` lines.

## Unattended launchers

A bot, a daemon, a systemd unit, a cron job or a `CLAUDE_CODE_PROCESS_WRAPPER`
script reads no rc file, so put the line in the launcher, before it execs
Claude Code:

```sh
#!/bin/sh
cswap pin --ensure >/dev/null 2>&1 &
exec "$@"        # or: exec claude ...
```

A daemon that `--ensure` starts inherits this launcher's environment, except a
`CLAUDE_CONFIG_DIR` that names a `cswap run` profile, any
`CLAUDE_SECURESTORAGE_CONFIG_DIR` beside it, and a
`CLAUDE_SECURESTORAGE_CONFIG_DIR` that itself names such a profile. That daemon
needs `cswap` on the launcher's `PATH` (`uv tool dir --bin` prints where uv put
it) and, if your chain needs them, the same `NODE_EXTRA_CA_CERTS` and
`CSWAP_PIN_ALLOW_DIRECT` you pin with.

**Not from a systemd service's `ExecStart`.** A daemon that `--ensure` starts
there joins that unit's cgroup, and with the default `KillMode=control-group`
it dies when the unit stops, freeing the port every pinned session is wired
to. Run the line from a launcher that is not a service's `ExecStart`, and
after the first pin check where the holder runs:

```bash
pgrep -f '[c]swap_pin.proxy --hold-port'    # the holder's pid
cat /proc/<pid>/cgroup                    # a last component ending in .service is that unit's
```

## A settings `env` overrides the pin

Claude Code applies the `env` block of `.claude.json` first and then the `env`
of every settings file on top of it: user, project, local and managed (read in
Claude Code 2.1.287). So an `HTTPS_PROXY`, `https_proxy`, `ALL_PROXY` or
`NODE_EXTRA_CA_CERTS` in any `settings.json` replaces the pin's value, and
nothing says so: requests skip the pin, or the session stops trusting the
pin's CA and every pinned request fails TLS. Keep proxy and CA variables out of
settings files. Export them where you pin instead; the pin chains through the
proxy and merges the CA for you.

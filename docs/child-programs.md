# Keeping the programs Claude Code starts off the pin

**What the pin wires, and who inherits it.** `cswap pin N` writes
`HTTPS_PROXY`, `https_proxy`, `ALL_PROXY`, `all_proxy`, `NODE_EXTRA_CA_CERTS`
and `CSWAP_PIN_PORT` into the `env` block of `~/.claude.json`. Claude Code puts that
block into its own environment at start, and every program it starts inherits
its environment: the Bash tool's shells, command hooks, stdio MCP servers, the
status line, and everything those run (`aws`, `git`, `curl`). Their HTTPS then
goes through the pin, which tunnels every host except `api.anthropic.com`
unopened. If you want those programs off the pin (say one of them fails through
it), and Claude Code itself still on it, this section is the way. It is opt-in:
the pin never sets `CLAUDE_CODE_SHELL_PREFIX` for you.

**What it is.** Claude Code runs the Bash tool, every command hook, every stdio
MCP server and the status line through the executable that
`CLAUDE_CODE_SHELL_PREFIX` names, handing it the whole command as one argument
(measured on Claude Code 2.1.296). The pin ships such an executable that
sets the six proxy variables (`HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY`,
`http_proxy`, `ALL_PROXY`, `all_proxy`) to the proxy you had before the pin wired
itself in, or unsets them when you had none, and then runs the command.
`NO_PROXY` and `no_proxy` are left alone. `NODE_EXTRA_CA_CERTS` and
`CSWAP_PIN_PORT` stay, so a Node child still trusts the pin's CA (see
[Trust](trust.md)).

Before it rewrites them, the script records the route the session was started
with in `CSWAP_PIN_SESSION_ROUTE`: `name=value` for each of `https_proxy`,
`HTTPS_PROXY`, `all_proxy` and `ALL_PROXY` that was set, in that order, separated
by spaces; empty when none was. It is taken once per Claude Code process
(`CSWAP_PIN_SESSION_ROUTE_PID` is the `CLAUDE_PID` it was taken for), so a prefix
of your own that chains back into the script does not record the rewritten
values, and a Claude Code started from a Bash command records its own route. The
status line reads it, because by the time it runs the variables no longer say.

**1. Write it.** If `cswap pin --help` lists `--print-shell-prefix-path`, run

```bash
cswap pin --print-shell-prefix-path
```

and otherwise run the same thing with the Python that `cswap` runs in (for a uv
tool install, `$(uv --color never tool dir)/claude-swap/bin/python`):

```bash
"$(uv --color never tool dir)/claude-swap/bin/python" -m cswap_pin print-shell-prefix-path
```

Either prints one absolute path and nothing else: `<data>/pin-proxy/shell-prefix`,
where `<data>` is cswap's data directory (see [Undo, stop,
remove](install.md#undo-stop-remove)). By default that is
`~/.local/share/claude-swap/pin-proxy/shell-prefix` on Linux and
`~/.claude-swap-backup/pin-proxy/shell-prefix` on macOS, printed with your home
directory spelled out; on Linux `$XDG_DATA_HOME`, when set, moves it to
`$XDG_DATA_HOME/claude-swap/pin-proxy/shell-prefix`. Running the command again
changes nothing while the file is current. The file is mode 755 and holds
exactly this:

```sh
#!/bin/sh
# the proxy the user had before the pin wired itself in: the pin writes it next to this file, or leaves it empty
p=${0%/*}/shell-prefix.proxy; CSWAP_PIN_CHILD_PROXY=; [ -r "$p" ] && IFS= read -r CSWAP_PIN_CHILD_PROXY < "$p"; export CSWAP_PIN_CHILD_PROXY
# the route this Claude was started with, taken once per Claude before the rewrite below (a chain that comes back here, or a Claude inside a Bash command, is told by CLAUDE_PID); the status line reads it
[ "${CSWAP_PIN_SESSION_ROUTE_PID-?}" = "${CLAUDE_PID-}" ] || export CSWAP_PIN_SESSION_ROUTE="$(r=; for k in https_proxy HTTPS_PROXY all_proxy ALL_PROXY; do eval "v=\${$k-}"; [ -z "$v" ] || r="$r $k=$v"; done; printf %s "${r# }")" CSWAP_PIN_SESSION_ROUTE_PID="${CLAUDE_PID-}"
u='for k in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy ALL_PROXY all_proxy; do if [ -n "$CSWAP_PIN_CHILD_PROXY" ]; then export "$k=$CSWAP_PIN_CHILD_PROXY"; else unset "$k"; fi; done; unset k'; eval "$u"
# Bash tool (Claude puts no CLAUDE_PROJECT_DIR there): remember which Claude this is
[ -z "${CLAUDE_PROJECT_DIR+x}" ] && export SHELL_PREFIX_CLAUDE_PID="${CLAUDE_PID-}"
# the shells below run $u again after their startup files, and take the holder with them
u="$u; unset CSWAP_PIN_CHILD_PROXY"
# the user's own earlier prefix gets the command exactly as Claude gave it; the variable is
# dropped first, so a chain that comes back to this file ends here; a missing file or a relative name is skipped
p=${CSWAP_PIN_PREV_SHELL_PREFIX-}; unset CSWAP_PIN_PREV_SHELL_PREFIX
case $p in /*) [ -f "$p" ] && [ -x "$p" ] && { unset CSWAP_PIN_CHILD_PROXY; exec "$p" "$1"; } ;; esac
# Bash tool: the shell Claude chose (it sets SHELL); set again after its startup files
[ -z "${CLAUDE_PROJECT_DIR+x}" ] && exec "${SHELL:-/bin/sh}" -c "$u; $1"
# hook or statusLine: Claude stamped its own pid on it; run it under /bin/sh, as without a prefix
[ -n "${CLAUDE_PID+x}" ] && [ "$CLAUDE_PID" != "${SHELL_PREFIX_CLAUDE_PID-}" ] && exec /bin/sh -c "$u; $1"
# stdio MCP server: one quoted command; become it, so Claude's signals reach the server
unset CSWAP_PIN_CHILD_PROXY; eval "exec $1"
```

**Which proxy.** The one you had before the pin wired itself in, so a program
that needs a proxy to reach the network keeps its way out. The pin records it
next to the script, in `<data>/pin-proxy/shell-prefix.proxy`, when a session
starts and when it refreshes the script or you run the command above: one line,
a URL as you gave it (a credential in it stays; the file is as readable as
`upstream.json` beside it), or empty. The script reads that file, from its own directory, for every command
and parses nothing; so `CLAUDE_CODE_SHELL_PREFIX` has to be the absolute path
(see step 2): a relative name looks for the file in the wrong directory, and the
six are then unset. The one value goes into all six, also those you had not set.
It is chosen by the first hop in `upstream.json` (`proxy`):

- No proxy recorded: none. The six are unset.
- A first hop that is not on this machine (only a local hop is asked what it
  chains to, so a `next` behind any other is one an earlier hop left): that
  proxy, as you exported it.
- A local first hop that answered `/health` (a cache proxy, `cache` is set): the
  proxy it chains to, never its own address; none when it chains to nothing.
- A local first hop that answered `/health` with an error, or has no `next`
  recorded yet: that proxy.
- A local first hop with a `next` recorded and nothing known about it yet: none,
  since it may be a cache proxy; unless the file already holds that hop, which
  the daemon, having asked it, wrote, and a session start does not undo.

Whatever the rule gives is dropped when it is the pin itself, by any port the
pin has (`--set_port`, `proxy.json`, `port.hint`, the global config).

The pin learns what a local hop is by asking its `/health`, at a session start
or on the daemon's half-minute timer, which rewrites the file as it learns. Until
then a cache proxy that chains to something passes none, and one that chains to
nothing passes its own address.

A `cswap pin` you run from such a program (a Bash command) has the hop behind
the recorded one in its environment. While the recorded local hop is down, the
pin does not take it for the hop in front: the record keeps its first hop.
While that hop serves, it is preferred anyway, so a record written the wrong
way round (the outer proxy first) is still put right from the shell that
exports the inner one.

**2. Set it**, in one of two places.

- In `settings.json` (`~/.claude/settings.json`), with the path the command
  printed (the Linux default, here):

  ```json
  { "env": { "CLAUDE_CODE_SHELL_PREFIX": "/home/you/.local/share/claude-swap/pin-proxy/shell-prefix" } }
  ```

  Claude Code expands no `~`, `$HOME` or `${HOME}` in this value (measured on
  2.1.296), so a `settings.json` needs the absolute path.
- Or as a line in your shell rc, which expands the `~` for you. Use this when
  one `settings.json` is shared by machines whose home directories differ. Take
  the printed path and write your home directory as `~`:
  `/home/you/.local/share/claude-swap/pin-proxy/shell-prefix` becomes

  ```bash
  export CLAUDE_CODE_SHELL_PREFIX=~/.local/share/claude-swap/pin-proxy/shell-prefix
  ```

  and on macOS `/Users/you/.claude-swap-backup/pin-proxy/shell-prefix` becomes
  `~/.claude-swap-backup/pin-proxy/shell-prefix`. A path outside your home
  directory (an `XDG_DATA_HOME` elsewhere) has no `~` form: use it as printed.
  The Linux line on a Mac names a missing file, and every Bash command then
  fails with exit 127 (see "If it breaks" below).

Set it in one place. It applies to Claude Code sessions started afterwards;
sessions already open keep what they started with.

**What it runs under.** The Bash tool: the shell Claude Code chose, with the six
set again after that shell's startup files, so a `.zshenv` that exports a
proxy does not undo it. Hooks and the status line: `/bin/sh`, as without a
prefix. A stdio MCP server: the server itself, started in place of the script,
so Claude Code's signals reach it.

**Check it.** Start a new session and ask Claude to run this with the Bash tool:

```bash
echo "shell=$0"; env | grep -iE '^(https?|all)_proxy=' | sed 's|//[^@/]*@|//|'
```

It should print your shell and then the six variables, each with the proxy you
had before the pin (the sed hides a credential), or nothing after the shell when
you had none. A line with the pin's port (`cswap pin --get_port`) means the
prefix is not applied. Then ask Claude to show that Claude itself is still on
the pin:

```bash
lsof -a -p "$CLAUDE_PID" -iTCP -n -P
```

Its connections should land on the pin's port (`cswap pin --get_port`).

**What it does not cover.** The prefix does not reach these:

- exec-form hooks (a hook written as `command` plus an `args` list is run
  without a shell, so without the prefix; it keeps the pin's proxy variables);
- Claude Code's own `git` and `gh`, its helpers and LSP servers, which it
  starts without a shell, and WebFetch. They stay on the pin, which passes
  everything except `api.anthropic.com` through as an unopened tunnel;
- Claude Code's Bash sandbox mode. Its sandbox has its own proxy variables,
  and the unset would remove them and leave a sandboxed command no way out. This
  is read from the code, not measured.

A program the prefix reaches gets the proxy you had before the pin, or none when
you had none (see "Which proxy"). A program that needs a different proxy gets it
from you: in an MCP server's own `env` block, in the hook's command, or in the
Bash command.

**You already have a prefix.** Claude Code runs one prefix. Move yours to
`CSWAP_PIN_PREV_SHELL_PREFIX`, as an absolute path to an executable file with
no arguments, in the same place you would set the other (`settings.json` `env`
or an rc `export`), and set `CLAUDE_CODE_SHELL_PREFIX` to the pin's file. The
pin's script sets the proxies as above and then hands your prefix the command
exactly as Claude Code gave it. A relative name, a missing file or one that is not
executable is skipped and the command still runs. With a prefix chained, hooks
run under that prefix's shell instead of `/bin/sh`, and a `.zshenv` that
re-exports a proxy wins, as it does with your prefix alone.

**With cache-fix too.** cache-fix ships its own script of this kind, with its own
variable for a previous prefix. Set one of them as `CLAUDE_CODE_SHELL_PREFIX`.
Chaining one product's script through the other gains nothing.

**Turning it off.** Remove the setting (and the rc line). New sessions only. The
file stays until you delete `<data>/pin-proxy/shell-prefix`; `cswap pin --clear`
does not touch it, since the pin never wrote the setting.

**If it breaks.** Everything below means `CLAUDE_CODE_SHELL_PREFIX` names a file
that is missing or not executable (a wrong path, a deleted `<data>/pin-proxy/`):

| where | what you see |
| :-- | :-- |
| Bash tool | every command fails, `no such file or directory: <path>` with exit 127, or `permission denied: <path>` with exit 126 |
| a hook | `hook error`, `not found` or `Permission denied` |
| a stdio MCP server | status `failed`, `ENOENT` or `EACCES` in Claude Code's debug log |
| the status line | blank |

`No module named cswap_pin.__main__` from the write command means the installed
cswap-pin predates it (0.1.339 and earlier have no such command). Install a newer
one: the install line in the [README](../README.md#quick-start) takes the latest.

Run the write command again, which recreates the file at mode 755, or remove the
setting. After an upgrade of the pin, `cswap pin --ensure` rewrites the file by
itself when it exists and differs, but only while a pin is wired; it never
creates one you did not ask for. The file is the pin's: a symlink you put at
that path is replaced by a regular file, so keep your own script or symlink at
another path and name that one in the setting. If
the Bash tool prints `shell=/bin/sh`, Claude Code itself was most likely started
with `CLAUDE_PROJECT_DIR` already in its environment (from a hook or another
tool): start it without.

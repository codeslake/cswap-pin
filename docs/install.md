# Install and undo

## Prerequisites

- **macOS or Linux.** The pin needs POSIX file locks and FIFOs; on Windows
  `cswap pin` refuses.
- **Not root, unless inside a container.** As root outside one, `cswap pin`
  refuses to run, and `cswap pin --ensure` exits 0 having done nothing.
- **[uv](https://docs.astral.sh/uv/)**. `pipx` should take the same arguments,
  but this was verified with `uv` only.
- **Python 3.12 or newer** for the tool. That is claude-swap's floor;
  `cswap-pin` on its own accepts 3.10, but it never runs on its own. uv can
  supply one (see [Install](#install)).
- **Claude Code, logged in with a claude.ai (OAuth) account that cswap
  manages**: `cswap list` has to show it. An API-key account cannot be pinned,
  because Remote Control and Artifacts need an OAuth bearer.
- **If you reach the internet through a proxy**: its URL, exported as
  `HTTPS_PROXY` in the shell where you run `cswap pin N`. See
  [Proxy chains](proxy-chains.md).
- **If anything on that path re-signs TLS** (a local caching or inspecting
  proxy, a corporate TLS inspector): its CA certificate as a PEM file,
  exported as `NODE_EXTRA_CA_CERTS` in the same shell.

## Install

The pin is an optional extra of claude-swap, not a standalone tool: it reads
cswap's account store, rewrites the config cswap already manages, and the
`cswap pin` command itself lives in the host. Installing `cswap-pin` on its own
does nothing useful.

The command is in [Quick start](../README.md#quick-start) step 1.

```console
$ cswap --version
cswap 1.9.0
$ cswap pin
No cloud account pinned
Desktop follows: off
Connectors follow pin: off
```

- **`--python 3.12`**, because claude-swap needs 3.12 or newer and without the
  flag uv takes whichever interpreter it finds first. Under a narrowed `PATH`
  that was a 3.11, and the install failed. With the flag uv uses a 3.12 it
  finds, or downloads one (under `env -i` it downloaded 3.12.14 and the Quick
  start line installed cleanly). Any 3.12+ works: `--python 3.13`, or a path to
  an interpreter.
- **Already have claude-swap as a uv tool?** If its interpreter is 3.12 or
  newer, reuse it, so whatever already runs `cswap` keeps the same runtime:

  ```bash
  grep -E '^(home|version_info)' "$(uv tool dir)/claude-swap/pyvenv.cfg"
  ```

  and pass `--python <home>/python3`.
- **`cryptography`** (for the pin's CA) is installed into the tool's own
  environment as a dependency of `cswap-pin`. A uv tool never uses the system
  Python or its packages, so there is nothing to install there.
- **`--force`** replaces an existing `claude-swap` tool, whatever it was
  installed from.

**Coming from the fork's build** (`cswap --version` says 1.8.0b1 or older,
from `codeslake/claude-swap`): run the install line. No `cswap pin --clear` is
needed first. The pin stays set, the running proxy replaces itself on the same
port, and a later `cswap pin --clear` gives back the proxy you had (checked
from 1.8.0b1).

**Do not run a plain `uv tool install claude-swap` over the pin's install**,
the line a bootstrap script usually carries: it takes `cswap-pin` and
`cryptography` out of the tool (measured with uv 0.14.0). The pin can then no
longer respawn its daemon, and the first `cswap pin --ensure` that finds the
daemon dead removes the wiring. Make a bootstrap script install claude-swap only
when it is missing:

```sh
[ -d "$(uv --color never tool dir)/claude-swap" ] || uv tool install -q claude-swap
```

`--color never` because uv colours even piped output when `FORCE_COLOR` is set,
and Claude Code sessions export it; the path then carries escape codes and the
test never matches.

**On a machine running claude-swap from a checkout, keep it editable.** Any
`uv tool install --force` replaces the tool, extras included, so pointing one
at an editable install swaps your checkout out, and a line without the `pin`
extra also drops `cswap_pin` from the tool env. The daemon already running
survives (its code is in memory) but every successor it spawns dies with
`ModuleNotFoundError`, which is invisible until something tries to restart it:

```bash
uv tool install --force --python 3.12 --editable '.[pin]'     # from the checkout
```

### Upgrading a machine that is already serving

Nothing to do beyond the install line; the running daemon notices its own code
changed and replaces itself, on the same port, without dropping anything.
Measured across a real code change on a live daemon: **68,168 requests, 0
refused, 0 reset, 0 unanswered**, same port, new pid.

**`refused=0` on its own is not that claim**, and it is worth saying because
this package spent several releases believing it was. The port is held by a
process that outlives the daemon, so during a handover it stays bound and
every arrival queues in the backlog: a probe that only counts
`ConnectionRefusedError` is structurally incapable of failing, however long
nobody is behind the socket. One machine drained for 30 seconds that way —
`refused=0` the whole time, and 30 requests died on a 3s timeout with no
reply. The numbers above count a request that connects and is never answered
as a failure, which is what it is to a session.

This used to need a procedure, and a procedure is not an answer — a deploy is
not something someone follows, it is whatever the running code does. Two
machines taught that: both moved their port mid-upgrade (53749 → 54264,
36301 → 45357) and stranded every session that had the old number baked in at
exec, because the successor came up with no holder above it. Every spawn now
lands under one.

## Use

**An account has to exist first.** The pin points at one of cswap's managed
accounts by number, so on a machine that has none, the first command in this
section is the one that fails:

```console
$ cswap pin 2
Error: Account-2 does not exist
$ cswap list
No accounts are managed yet.
No active Claude account found. Please log in first.
```

Log in with `claude`, add that account with `cswap add` (`cswap list` shows
the numbers), then, in a plain shell (never inside a pinned Claude Code
session) that exports your chain (see [Proxy chains](proxy-chains.md)):

```bash
cswap pin 2          # RC / artifacts / ultrareview → account 2
cswap pin            # show the current pin
cswap pin --state    # OK / NOT-OK / UNKNOWN on stdout, the detail on stderr, exit 0
cswap pin --clear    # remove it
```

The pinned account is re-read per request, so `cswap pin <other>` takes effect
under a live daemon — no session restart. The one thing a re-pin cannot move is
a Remote Control session that is **already open**: the server fixed its owner
when it was created, so reconnecting inside it is what mints a new one under
the new pin.

## Undo, stop, remove

Pinning rewrites files Claude Code reads at startup (every one is listed under
[What the pin writes](#what-the-pin-writes)). This is the full way back.

**`cswap pin --clear` is the undo**, and it works even when the `cswap-pin`
package is broken or gone. It:

- removes the `env` keys the pin added to `.claude.json` (`HTTPS_PROXY`,
  `https_proxy`, `ALL_PROXY`, `all_proxy`, `NODE_EXTRA_CA_CERTS`, `CSWAP_PIN_PORT`) and puts
  back any value they replaced, so a proxy you had set before comes back;
- points `oauthAccount` in the same file back at the account you are logged in
  as;
- drops the pin record from cswap's `settings.json`, unless that file is
  shared across machines (below).

It prints `Unpinned the cloud account` (or `No cloud account pinned`) and exits
0. Any other message comes with exit 1 and says what is left and what to do.
When Claude Code is holding the config lock, run it again.

**A settings file shared across machines.** When `<data>/settings.json` is a
symlink (for example into a dotfiles repo that several machines link), the pin
record in it belongs to all of them, so `--clear` unpins THIS machine only. It
unwires `.claude.json`, leaves the shared record alone and writes
`<data>/pin-cleared`; the other machines keep their pin, and so does the shared
file you commit. `cswap pin <account>` removes `pin-cleared` and pins this
machine again. With no pin recorded there is nothing to keep, so `--clear`
writes no `pin-cleared` and a pin recorded later from another machine reaches
this one. `cswap pin --clear --everywhere` drops the shared record, for
every machine that links it. A `cswap pin <account>` that fails puts the shared
record, and this machine's `pin-cleared`, back as they were. A claude-swap too
old to know `pin-cleared` drops the shared record in its own `--clear`, as
before. The `pin-cleared` written there stays behind, and hides a pin recorded
later from another machine until `cswap pin <account>` runs on this one.

What it does not undo:

- The proxy keeps running. A session that is already open had the pin's port
  fixed in its environment when it started, so it keeps going through the
  proxy, now unpinned, and stopping the proxy would cut it. So stop the proxy
  (below) once the last pinned session has closed.

**By hand, when `cswap` itself will not run.** `<data>` below is cswap's data
directory: `~/.local/share/claude-swap` on Linux (`$XDG_DATA_HOME/claude-swap`
when that is set), `~/.claude-swap-backup` on macOS.

1. Find the receipt for your config: `<data>/pin-wiring/<key>.json`, where
   `<key>` is the first 16 hex digits of the SHA-256 of the config's absolute
   path.

   ```bash
   printf %s "$HOME/.claude.json" | sha256sum | cut -c1-16    # macOS: shasum -a 256
   ```

2. In `~/.claude.json` (`$CLAUDE_CONFIG_DIR/.claude.json` if you use that),
   delete from `env` every key the receipt lists under `_cswapPinWiredKeys`,
   then add back every key and value under `_cswapPinWiredKeysSaved`. An older
   cswap-pin kept those two keys at the top level of `.claude.json` instead;
   if they are there, use them and then delete them.
3. Delete the receipt.
4. Only now, delete `pinnedEmail` and `pinnedOrganizationUuid` under
   `remoteControl` in `<data>/settings.json`. The order matters: while the
   wiring is still there, the next `cswap pin --ensure` rebuilds a missing
   record from it.
5. If `oauthAccount` in `.claude.json` still names the pinned account, switch
   to (or log in as) the account you want; that rewrites it.

**Stopping the proxy**, once no session started under the pin is still open
(each one would lose its connection):

```bash
pkill -HUP  -f 'cswap_pin.proxy --standby'     # the standby ignores TERM and INT
pkill -TERM -f 'cswap_pin.proxy --hold-port'   # the holder stops its daemon, then frees the port
pgrep -f cswap_pin.proxy                       # should print nothing
```

The standby goes first because a standby whose holder is gone puts a new holder
back on the port (see [When the holder and its daemon die
together](port.md#when-the-holder-and-its-daemon-die-together)). A pid still listed
afterwards is a daemon running without a holder; `kill` it.

**Removing it completely.** `--clear` undoes the pin; these also remove what
you and the pin added around it:

1. Take out the `cswap pin --ensure` line (the rc `claude()` function, a
   launcher or `CLAUDE_CODE_PROCESS_WRAPPER` script), and the
   `CLAUDE_CODE_SHELL_PREFIX` setting or rc line from [Keeping the programs
   Claude Code starts off the pin](child-programs.md)
   if you added one.
2. Run `cswap pin --clear`. With `CLAUDE_CONFIG_DIR` set there are two
   configs, `~/.claude.json` and `$CLAUDE_CONFIG_DIR/.claude.json`, each with
   its own receipt; `--clear` clears both when `CLAUDE_CONFIG_DIR` is exported
   in its own environment, and only `~/.claude.json` from a shell without it.
3. Stop the proxy as above, once the last pinned session has closed.
4. Delete `ca-trust.d/cswap-pin.pem` under `~/.claude` (and under
   `$CLAUDE_CONFIG_DIR`) if it is there, and `<data>/pin-proxy/`. The pin's CA
   is a full CA (`CA:TRUE`, no name constraints) and its private key stays in
   `pin-proxy/ca.key` until you delete it.

## What the pin writes

`<data>` is cswap's data directory (see [Undo, stop,
remove](#undo-stop-remove)); `cswap pin --get_certdir` prints
`<data>/pin-proxy`.

| where | what | after `cswap pin --clear` |
| :-- | :-- | :-- |
| `~/.claude.json` `env` (`$CLAUDE_CONFIG_DIR/.claude.json` when that is set, except that `--ensure` and the daemon never write the pin's account or wiring into a profile `cswap run` made; `--ensure` with the variable naming one removes a wiring there whose port no longer answers) | sets `HTTPS_PROXY`, `https_proxy`, `ALL_PROXY` and `all_proxy` to the pin's loopback address, `NODE_EXTRA_CA_CERTS` to the pin's CA (or to `ca-bundle.pem` when a hop's CA is merged in) and `CSWAP_PIN_PORT` to its port; deletes `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` | the six removed and whatever they replaced restored (a proxy or `NODE_EXTRA_CA_CERTS` you have pointed elsewhere since stays as you set it); the three deleted put back |
| `~/.claude.json` `oauthAccount` | the pinned account's identity, re-asserted by every `--ensure` | the account you are logged in as |
| `<data>/pin-wiring/<key>.json` | the receipt: `_cswapPinWiredKeys` (what was set), `_cswapPinWiredKeysSaved` (what that replaced), `writtenBy`, and `config` and `port` (a wired receipt names its config file and port) | emptied |
| `<data>/pin-wiring/.prune-list` | the receipts of settings files that are gone, those that name none and still list wired keys (at any age), and the emptied ones over 7 days old that name none: file name, config (`-` for none), date and number of wired keys. Written once; on its own it removes nothing | left in place; can be deleted with the pin |
| `<data>/pin-wiring/.prune-yes` | you create it, after reading `.prune-list`, to let the pin remove dead receipts (at most once an hour). One that names no config and still lists wired keys goes only if `.prune-list` names it, it is over 7 days old and it has not been written since the list | left in place; can be deleted with the pin |
| `<data>/pin-wiring/.prune-lock` | an empty file: keeps the removing passes one at a time, and its time says when the last one ran | left in place; can be deleted with the pin |
| `<data>/pin-wiring/.pruned` | each removed receipt, whole, so it can be put back. Only this file and `.pruned.1` are kept, so the oldest records go at the second rotation. Its saved values are what the wiring replaced, so they can hold a proxy password | left in place; can be deleted with the pin |
| `<data>/pin-wiring/.pruned.1` | the earlier `.pruned`, moved here once that passes 5 MB, with the same content | left in place; can be deleted with the pin |
| `<data>/settings.json`, `remoteControl` | `pinnedEmail`, `pinnedOrganizationUuid` (a `debugSlowMs` you add there is yours and is left alone) | the two pin keys dropped; when the file is a symlink (shared across machines) they are left alone unless you add `--everywhere` |
| `<data>/pin-cleared` | written only by a `--clear` on a symlinked `settings.json` that records a pin: this machine reads the shared record as "nothing pinned" while it exists | removed by `cswap pin <account>` and by `--clear --everywhere` |
| `<data>/pin-proxy/` | the CA and its keys, `ca-bundle.pem`, `upstream.json`, `shell-prefix.proxy` (the proxy the opt-in shell prefix hands the programs Claude Code starts), `proxy.json` (port and pid), `port.hint`, `settings.json` (from `--set_port`), `daemon.log`, locks and a FIFO, and `shell-prefix` only if you ran the command that writes it | left in place |
| `~/.claude/ca-trust.d/cswap-pin.pem` (under `$CLAUDE_CONFIG_DIR` when that is set) | a copy of the pin's CA, for a launcher that builds one trust bundle from that directory. That is a launcher convention, not Claude Code's: with no such launcher nothing reads it | left in place |
| `~/.claude/jobs/<id>/state.json`, and a transcript's `bridge-session` record | the account in the bridge pointer of a session that is not running, restamped (see [Keeping a session's bridge when the account rotates](design.md#keeping-a-sessions-bridge-when-the-account-rotates)) | not touched |

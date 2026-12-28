# cswap-pin

Keep Claude Code's **Remote Control**, **Artifacts** and **Claude in Chrome** on
one account while inference keeps following
[`cswap`](https://github.com/realiti4/claude-swap)'s account switching.

When cswap switches accounts, everything Claude Code does moves to the new one.
For inference that is the point. For the rest it is not: your phone and the web
lose the Remote Control session, republishing an artifact fails with a 403, and
the Chrome extension no longer connects. cswap-pin keeps those three, and
ultrareview, on the account you choose.

```
claude ──► cswap-pin (127.0.0.1) ──► your proxy, if you use one ──► api.anthropic.com
             Remote Control, Artifacts, Claude in Chrome, ultrareview: the pinned account
             inference: the account cswap has active
```

## Quick start

1. Install claude-swap with its `pin` extra:

   ```bash
   uv tool install --force --python 3.12 'claude-swap[pin]'
   ```

2. Log in with `claude`, then run `cswap add`. `cswap list` shows the number the
   account got.

3. Pin that number, from a plain shell and not from inside Claude Code:

   ```bash
   cswap pin 2
   ```

   Behind a proxy, name it: `HTTPS_PROXY=http://127.0.0.1:<port> cswap pin 2`.

4. Add this line to `~/.bashrc` or `~/.zshrc`. It repairs the pin in the
   background each time you start `claude`:

   ```bash
   claude() { (cswap pin --ensure >/dev/null 2>&1 &); command claude "$@"; }
   ```

Every `claude` you start from now on uses the pin, except in a
[`cswap run` profile](https://github.com/codeslake/cswap-pin/blob/main/docs/launching.md)
of its own. `cswap pin --clear` undoes it.

## Requirements

- macOS or Linux, not as root (inside a container root is fine)
- [uv](https://docs.astral.sh/uv/); it brings Python 3.12 if you have none
- Claude Code logged in with a claude.ai account. An API-key account cannot be
  pinned.

## Commands

| command | what it does |
|---|---|
| `cswap pin` | show the pin |
| `cswap pin <N>` | pin account N; sessions already on the pin follow without a restart |
| `cswap pin --state` | print `OK`, `NOT-OK` or `UNKNOWN`, and why |
| `cswap pin --ensure` | repair the pin silently; for launch scripts |
| `cswap pin --clear` | remove the pin and restore the settings it replaced |
| `cswap pin --desktop on` | Claude Desktop's Code tab uses the account cswap has active |
| `cswap pin --connectors on` | claude.ai connectors use the pinned account |

## Good to know

- **An open Remote Control session keeps its account.** After a new pin,
  reconnect inside the session to move it.
- **Settings can override the pin.** `HTTPS_PROXY`, `ALL_PROXY` or
  `NODE_EXTRA_CA_CERTS` in the `env` of a `settings.json` replaces the pin's own
  value without a warning. Take them out of there, and in the shell where you
  pin export the proxy as `HTTPS_PROXY` and its CA as `NODE_EXTRA_CA_CERTS`.
- **Upgrading is the install line again.** The running proxy replaces itself on
  the same port, and open sessions stay connected.
- **Security.** cswap-pin opens the TLS traffic to `api.anthropic.com` and
  `bridge.claudeusercontent.com` with a CA it creates on your machine, and to
  `mcp-proxy.anthropic.com` once `--connectors` is on; other hosts pass through
  unopened. It listens on `127.0.0.1` only, but any program that reaches that
  port can use the pinned account, so do not run it on a machine you share with
  people you do not trust.

## Documentation

| page | read it for |
|---|---|
| [Install and undo](https://github.com/codeslake/cswap-pin/blob/main/docs/install.md) | existing installs, checkouts, undoing by hand, complete removal, every file it writes |
| [Proxy chains](https://github.com/codeslake/cswap-pin/blob/main/docs/proxy-chains.md) | company proxies, TLS inspection, cache-fix, a proxy that goes down |
| [Launching `claude`](https://github.com/codeslake/cswap-pin/blob/main/docs/launching.md) | bots, systemd, wrappers, `cswap run` |
| [Child programs](https://github.com/codeslake/cswap-pin/blob/main/docs/child-programs.md) | keeping hooks, MCP servers and Bash commands off the pin |
| [Desktop and connectors](https://github.com/codeslake/cswap-pin/blob/main/docs/desktop-and-connectors.md) | the two opt-in switches |
| [Trust](https://github.com/codeslake/cswap-pin/blob/main/docs/trust.md) | the CA, who can use the port |
| [Design](https://github.com/codeslake/cswap-pin/blob/main/docs/design.md) and [the port](https://github.com/codeslake/cswap-pin/blob/main/docs/port.md) | which requests are pinned, how the port survives a crash, environment variables |
| [Development](https://github.com/codeslake/cswap-pin/blob/main/docs/development.md) | running the tests |

## License

MIT

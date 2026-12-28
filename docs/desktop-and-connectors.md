# Claude Desktop and claude.ai connectors

## Hosts that bring their own login (Claude Desktop)

The pin assumes that inference already follows cswap, and for the `claude` CLI
it does: it reads the Keychain cswap swaps. **Claude Desktop's Code tab
does not.** It spawns its bundled CLI with the app's own login in
`CLAUDE_CODE_OAUTH_TOKEN`, and under a desktop entrypoint Claude Code ignores
any settings `env` entry naming a variable the host set at spawn, so no
configuration reaches it. Desktop bills the account the app is signed into,
and after a rotation it is the one client left on "Weekly limit reached".

Its traffic comes through this proxy when the Code tab's `HTTPS_PROXY` names it
([not every Desktop does](#when-the-code-tab-does-not-reach-this-proxy)), and
its User-Agent names the entrypoint (`claude-cli/<ver> (external,
claude-desktop)`). So, opt-in, the proxy can re-bill it: turn on cswap's
`pin.desktopFollows` setting (a bool, default `false`). This flips it:

```bash
cswap pin --desktop on                        # or off
```

The setting is re-read every 2 seconds, so it reaches a daemon that is already
serving, with no restart. `CSWAP_PIN_INFERENCE_FOLLOWS=claude-desktop`
(comma-separated) wins over the setting, like `CSWAP_PIN_DEBUG` over
`trace-to`; an empty value forces it off. It is off by default, and while it
is off no request changes.

What it does, for a followed entrypoint only:

- `/v1/messages` gets the active account's bearer. Unlike the proposal this
  was adapted from (#60), `/v1/messages/count_tokens` does not: the wall and
  access-grant conversions match `/v1/messages` exactly, so a refusal on
  `count_tokens` could never be converted. Nothing else moves: ownership
  routes keep the pin, and `/api/oauth/*`, usage and profile calls keep the
  host's own login.
- The active credential is read by a thread of its own, never by a request:
  every 10 seconds while an entrypoint is followed, and at once after a switch
  the wall or the access-grant check converted into a 401. A request that
  finds no token yet, an unreadable one, one no read has landed in for a
  minute (a reader that hangs), or one within a minute of expiry goes out as
  the host sent it, and the proxy never refreshes one (refresh tokens are
  single-use; the CLI keeps the Keychain copy fresh). A request that carries
  an `x-api-key` unlike its bearer is the client's own pair and is left alone.
- Session affinity ([The port](port.md)) still applies, and an affinity entry wins. The
  follow swap runs first, so affinity sees the followed bearer: a warm Desktop
  session stays on the account its prompt cache is on after a switch, and a
  session with no warm entry follows the move.
- A followed request the account refuses with a 401 or 403 is resent on the
  host's own bearer, the same fail-open the pinned routes use, and the token is
  read again. A 404 is relayed as it came. A 403 that is the access-grant
  refusal is checked first: when the switch converts it, the client gets the
  401 the wall and access-grant conversions send and nothing is resent;
  otherwise it is taken back like any 403.

`/health` carries an `inference_follow` key (additive): `entrypoints`;
`swapped`, the requests whose bearer became the active account's (a warm
session's affinity entry may still send one on its kept slot); `taken_back` by
status code; `passthrough` by reason (`no-token`, `stale`, `expiring`,
`same-token`); `snapshot` (`age_s`, `failures`); and `since`, when this process
started counting. Counts only, and nothing is written to a file. `daemon.log`
records a refusal (at most one line per status code a minute).

### When the Code tab does not reach this proxy

Desktop builds the Code-session environment from its own environment plus the
session's environment variables, then fills `HTTPS_PROXY`, `HTTP_PROXY` and
`NO_PROXY` only where they are missing, from what its Chromium proxy settings
resolve for the API host. A Desktop started with `--proxy-server=<another
proxy>` (or behind a system proxy) therefore sends the Code tab around this
proxy, and the settings `env` this proxy writes cannot override that: under
the desktop entrypoint the launch environment wins. The symptom is `/health`'s
`inference_follow.swapped` staying 0 with an empty `passthrough`.

The remedy is a local environment in Desktop's Code tab (environment menu,
"Edit environment": Name, Folders, Environment variables) holding two of the
values this proxy writes into the CLI's config `env`, with `<port>` from
`cswap pin --get_port` and `<ca>` the file `NODE_EXTRA_CA_CERTS` names there
(`<certdir>/ca.pem`, or `<certdir>/ca-bundle.pem` when a hop's CA is merged in;
`<certdir>` is what `cswap pin --get_certdir` prints):

```
HTTPS_PROXY=http://127.0.0.1:<port>
NODE_EXTRA_CA_CERTS=<ca>
```

Start Code sessions from it. A new session takes it without a Desktop relaunch;
a running one keeps its proxy, and Desktop's chat keeps its own. Conditions:

- Fix the port first (`cswap pin --set_port <port>`): a version handover keeps
  the port, and a cold start rebinds the fixed one.
- An environment with no folder applies only to sessions started without a
  folder; otherwise its Folders must match the session's exactly.
- A Remote Control environment session does not take these variables.
- While this proxy is down, a new session from it fails rather than falling
  back to the other proxy.

## claude.ai connectors follow the pin (opt-in)

Claude Code lists your claude.ai connectors with `GET /v1/mcp_servers` on
`api.anthropic.com` and calls one at `https://mcp-proxy.anthropic.com/v1/mcp/<server_id>`,
both on the OAuth bearer, the id coming from the list. Today both go out as the
active account, so after a rotation the list and the calls name the account you
rotated to, not the pinned one. With the switch on, the pin sends both as the
pinned account: `/v1/mcp_servers` (bare or with its query, nothing broader) is
swapped like the other pinned routes, and `mcp-proxy.anthropic.com` is MITM'd
so every request under `/v1/mcp/` carries the pinned token, with the rest of
that host and every response (event streams included) relayed unchanged. A
401, 403 or 404 on either, the list included, is treated as on the artifact
routes: the pinned token is re-read once, and the pinned account's own answer
reaches the client (a 401 as a 403, so Claude Code does not refresh the active
account's token), never a resend as the active one. A request with no pinned
token to swap goes out as it came, never as a 503 of the pin's own.

It is **off by default**, and while it is off no request changes:
`mcp-proxy.anthropic.com` stays the blind tunnel it always was. The switch
puts the pin in the path of a host it has only ever tunnelled, so an upgrade
does not turn it on for anyone; it ships dark until it is chosen. For an
environment variable:

```bash
CSWAP_PIN_CONNECTORS_FOLLOW_PIN=1    # 1/true/on arms it; empty, 0, false, off force it off
```

The variable wins over cswap's `pin.connectorsFollowPin` setting (a bool,
re-read every 2 seconds like `pin.desktopFollows`, so it reaches a daemon that
is already serving). Set it with `cswap pin --connectors on|off`.

When Claude Code's own `disableClaudeAiConnectors` setting is true (or
`ENABLE_CLAUDEAI_MCP_SERVERS` is off) Claude Code never asks for the list or
calls mcp-proxy, so the switch has nothing to act on.

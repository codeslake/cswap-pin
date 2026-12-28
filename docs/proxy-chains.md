# Proxy chains

The pin is one more hop in front of whatever your machine already uses to
reach `api.anthropic.com`:

```
claude ──► pin (127.0.0.1:<port>) ──► first hop ──► next hop ──► api.anthropic.com
```

It learns the chain from the environment of the command that pins, `cswap pin
N` (and `cswap run` with the default login). Run that command from a plain
shell, never from inside a pinned Claude Code session: the shell there already
carries the pin as its `HTTPS_PROXY`, and the pin would record itself as its own
upstream. Export these in that plain shell:

- `HTTPS_PROXY` (or `https_proxy`): the **first** hop, as a URL. `http://`,
  `https://` and `http://user:password@host:port` all work.
- `NODE_EXTRA_CA_CERTS`: the CA certificate (a PEM file) of a hop that
  re-signs TLS.

What it learned goes into `upstream.json`, in the directory `cswap pin
--get_certdir` prints (the first successful pin creates it):

| key | holds | learned from |
| :-- | :-- | :-- |
| `proxy` | the first hop | `HTTPS_PROXY` / `https_proxy` when you pinned |
| `ca` | that hop's CA | `NODE_EXTRA_CA_CERTS` when you pinned |
| `next` | the hop behind the first one | the first hop's own `GET /health`, asked when you pin and again later by the running daemon. Only a loopback `http://` hop is asked, and only a JSON answer naming its `https_proxy` counts |
| `cache` | the first hop's `host:port`, when it answered `/health` with JSON | the same `GET /health`. Absent otherwise. Read only by the [opt-in shell prefix](child-programs.md), which then hands over `next` (or nothing), never the first hop |

The daemon re-reads this file on every connection, so an edit takes effect
without a restart. The `ca` is merged with the pin's own CA into
`ca-bundle.pem`, and that bundle is the `NODE_EXTRA_CA_CERTS` the pin hands
Claude Code, so a session trusts both.

**An unset variable never clears the record.** `cswap pin` usually runs in a
plain shell that cannot see the proxy a launcher gives Claude Code, so a
missing `HTTPS_PROXY` keeps what an earlier pin recorded. To take a hop out,
edit `upstream.json` and set `proxy` (and `next`) to `""`.

Ports below are examples (8118 is privoxy's default):

| your chain | export before `cswap pin N` | `upstream.json` then holds | when a hop dies |
| :-- | :-- | :-- | :-- |
| none: direct to the internet | nothing (`unset HTTPS_PROXY https_proxy`) | an empty `proxy` | nothing to fall through; the pin dials direct |
| privoxy, or any plain forwarding proxy | `HTTPS_PROXY=http://127.0.0.1:8118` | `proxy`; no `next`, since privoxy answers `/health` with a 400 | `503` until it is back; set `CSWAP_PIN_ALLOW_DIRECT=1` only when direct internet works, to dial direct instead |
| a local TLS-intercepting proxy that dials out itself | `HTTPS_PROXY=http://127.0.0.1:<its port>` and `NODE_EXTRA_CA_CERTS=<its CA>` | `proxy`, `ca` | `503` until it is back; set `CSWAP_PIN_ALLOW_DIRECT=1` only when direct internet works, to dial direct instead |
| a local intercepting proxy that reports its upstream on `/health`, in front of privoxy | the same two, for the intercepting proxy: the first hop, not privoxy | `proxy`, `ca`, and `next` (privoxy) once the intercepting proxy's `/health` names it | falls through to privoxy; `503` only while both are down |
| any other TLS-intercepting hop: a corporate inspector, a remote proxy | `HTTPS_PROXY=<its URL>`, and `NODE_EXTRA_CA_CERTS=<its root CA>` unless your system trust store already has it | `proxy`, `ca`; no `next`, because only loopback hops are asked | `503` until it is back |

**`next` is learned only from the first hop's `/health`.** It is recorded
only when that hop's `GET /health` returns JSON naming its `https_proxy`. A
generic intercepting proxy has no such endpoint, so in front of privoxy it
leaves no `next`, and a dead first hop gives `503` instead of falling through.
Then set `next` in `upstream.json` by hand (e.g.
`"next": "http://127.0.0.1:8118"`); it survives re-pins, because a pin that
learns no `next` keeps the recorded one.

**A dead hop is never bypassed silently.** The pin tries `proxy`, then `next`,
for 2.5 s, then answers Claude Code `503 Service Unavailable` with
`Retry-After: 2`, and Claude Code retries. While any hop is recorded it does
not fall back to a direct dial: where only the proxy may reach the internet, a
direct dial fails, and on the network this was measured on it answered 403,
which Claude Code shows as "Please run /login". If a direct dial from your
machine does reach the internet, `CSWAP_PIN_ALLOW_DIRECT=1` in the daemon's
environment restores the direct fallback (see [The port](port.md)). With no
hop recorded at all, direct is simply the route. [Falling through a dead
hop](design.md#falling-through-a-dead-hop) says why `next` is asked while the first hop
still answers.

**A chain recorded outer-first is fixed by a re-pin.** If the first pin ran
from a shell exporting the outer egress proxy, `upstream.json` holds it as
`proxy` and the cache proxy in front of it is skipped. Re-pin with `cswap pin
N` from the shell that exports the inner cache proxy: when that hop reports
its own upstream as `https_proxy` on `GET /health`, and the recorded hop
answers that request with a 4xx, the pin re-records the chain inner first.
Only a re-pin, or a `cswap run` with the default login, from that shell does
this; `--ensure` and `heal` never re-stamp a non-empty record, and fill an empty
one (T2753).

**Which certificates the pin itself checks.** Through a loopback hop the pin
does not verify `api.anthropic.com`'s certificate: it trusts the local hop, the
same way Claude Code trusts that hop's CA. Through a remote hop, or direct, it
verifies against the system trust store plus the `NODE_EXTRA_CA_CERTS` in its
own environment, which it inherits from whatever started it: `cswap pin N`,
`cswap run` with the default login, or `cswap pin --ensure`. So for a remote
intercepting hop whose CA is not in the system store, export
`NODE_EXTRA_CA_CERTS` in all three places, the launch hooks in [Launching
`claude`](launching.md) included.

## Using cswap-pin and cache-fix together

1. Run cache-fix in forward-proxy mode as a service:
   `CACHE_FIX_FORWARD_PROXY=on cache-fix-proxy install-service`. It listens on
   `127.0.0.1:9801` unless `CACHE_FIX_PROXY_PORT` says otherwise.
2. From a plain shell, not from inside a pinned session (there the shell
   already carries the pin as `HTTPS_PROXY` and the pin would record itself as
   its own upstream), pin through it:
   `HTTPS_PROXY=http://127.0.0.1:9801 NODE_EXTRA_CA_CERTS=<a file holding cache-fix's ca.pem and, behind a TLS-inspecting proxy, your corporate root> cswap pin <N>`.
3. Add only the pin's `claude()` line to your shell rc (the one in [Launching
   `claude`](launching.md#interactive-shells)). The pin writes its proxy and CA into the
   `env` block of `~/.claude.json`, which overrides cache-fix's client recipe
   for those keys, so do not also add cache-fix's client recipe or use
   `--remote-control`.
4. To keep the programs Claude Code starts (hooks, MCP servers, Bash commands)
   off the pin, see [Keeping the programs Claude Code starts off the
   pin](child-programs.md).

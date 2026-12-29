# Design

## The problem

cswap swaps the on-disk credential, so *everything* follows the swap —
including two things that are not inference and that you usually want to stay
put:

- **Remote Control** — a session's owner is fixed at creation by whichever
  bearer created it. Swap accounts and the phone/web loses the session; stale
  "ghost" sessions pile up on the old account.
- **Artifacts** — owned by the publishing bearer. After a swap a republish
  403s and the artifact "disappears" from the account you are logged into.
- **Claude in Chrome** — the extension pairs with Claude Code through a relay
  that checks the token Claude Code sends against the account the extension
  is signed in to. After a swap the relay answers `User mismatch` and the
  browser tools report "Browser extension is not connected".

Claude Code resolves all of these through one credential accessor and has no
per-operation token selector, so splitting auth *per operation inside one
session* means intercepting the requests.

## How it works

A local MITM forward proxy that swaps the `Authorization` bearer on exactly
the routes whose server-side ownership is decided by it, and passes everything
else (`/v1/messages` above all) through untouched (except under cswap's
`dynamic` strategy: see Session affinity in [The port](port.md)).

```
claude session
  HTTPS_PROXY ─► cswap pin proxy ──► (whatever HTTPS_PROXY was already set) ──► api.anthropic.com
                   swaps bearer on: /v1/code/sessions*, /v1/sessions/*,
                                    /v1/environments, /v1/environments/bridge*,
                                    /v1/environments/<env>/bridge/reconnect,
                                    /api/frame/*, /v1/ultrareview/*,
                                    /api/artifacts/mcp, /api/artifacts/mcp/upload/<id>,
                                    /api/claude_code/notification/preferences
                   passes through:  /v1/messages, /api/oauth/usage, everything else
                   NEVER swapped:   .../worker/*, .../client/presence,
                                    /v1/environments/<env>/work/*, ?beta=true
```

Inference keeps billing whichever account cswap has swapped onto. Only the
claude.ai-side assets are pinned. Under `dynamic`, a warm conversation bills the
account it is kept on instead.

**Claude in Chrome** goes to a second host, `bridge.claudeusercontent.com`, and
puts its bearer in the first WebSocket message (`{"type":"connect",
"oauth_token": ...}`) rather than a header. The pin MITMs that host too, so it
terminates TLS for the whole host, but rewrites only the connect frame of a
`GET /chrome/...` WebSocket upgrade: `oauth_token` becomes the pinned account's
token. Everything else on the host (Claude Code's `/devices/mcp`, over https
and wss) is relayed byte for byte. On the `/chrome/` socket the handshake and
every later frame pass through unchanged, and compression is left
unnegotiated there so the message stays readable. When there is nothing to swap
(the pin is the active account, or no pinned token can be minted) the host is
tunnelled blind, as before. The MITM leaf carries both names (and
`mcp-proxy.anthropic.com`, [opt-in](desktop-and-connectors.md#claudeai-connectors-follow-the-pin-opt-in)),
so an existing install gets a new leaf under the same CA on its next start.

### Remote Control has two front doors, and they own sessions differently

| you run | it creates | ownership route |
|---|---|---|
| `/remote-control` in the REPL | a bridge on the current session | `POST /v1/code/sessions/<id>/bridge` |
| `claude remote-control` | an ENVIRONMENT this machine offers | `POST /v1/environments/bridge` |

The second family is easy to miss, because `remote-control` is the
subcommand's name while the ownership it creates travels on a path that does
not contain it. Pin only the first and `claude remote-control` registers every
machine on whichever account is currently active — with nothing reporting a
fault, because nothing is failing. The machine is simply absent from the
pinned account's browser.

**A pinned route is only swapped on a path that reads the bearer, and there
are two.** The MITM terminates a `CONNECT` and inspects each request inside
it; the other forwards absolute-form requests (`POST https://host/path`),
which is plain-proxy form. Remote Control's bridge client speaks the second,
so adding its routes to the table changes nothing until that path swaps too.
Both now take the same decision from the same predicate, and both write a line
saying what they decided — an untraced path leaves exactly the evidence a
feature that is not running leaves.

A swap the upstream REFUSES (401/403/404) is taken back and the request goes
again with the bearer it arrived with. That is what lets an environment
registered before the pin knew this route keep working instead of dying on its
next poll.

Three exceptions inside the pinned prefixes are worth naming, because all
three were learned by breaking them:

- **`/worker/*`** carries the session's own channel credential, not an OAuth
  bearer. Swapping it makes the server reject every worker call and leaves
  Remote Control in a reconnect loop.
- **`/client/presence`** is *registration*, not ownership: it tells the server
  which process is attached and should receive events. Swapped, the server
  registers the pinned account while the process actually listening belongs to
  the active one — so inbound has nobody to reach. It returns `200` either way,
  which is what made it hard to find.
- **`/v1/environments/<env>/work/*`** is the same shape as `/worker/*`, one
  path over. In the bridge client every OAuth call goes through one wrapper
  that reads the account's access token — register, deregister,
  `bridge/reconnect`, archive — while `poll`, `ack`, `stop` and `heartbeat`
  each take a token as an *argument* and send whatever the caller hands them.
  Measured against an environment this proxy had just registered: the register
  answered fine swapped, and the very next `work/poll` on that same
  environment answered `401` swapped and `200` unswapped. Ownership is still
  the pin's, because the register is; the work queue is simply not an
  ownership route.

`?beta=true` under `/v1/environments` is excluded for a different reason: it
is a second product (the managed-agents SDK) sharing the path space with a
credential this proxy has never looked at. Swapping an `Authorization` nobody
has read is the mistake `/worker` already measured.

### A wrong guess cannot cost you a session

Route classification used to be a single point of *permanent* failure. Claude
Code treats `401/403/404` as terminal — its SSE transport sets `state="closed"`
and never reconnects — so one misrouted swap ended that session's Remote
Control for the life of the process (measured: 26 such responses severed four
sessions that were still running hours later).

Since 0.1.1 the proxy holds the response before any byte reaches the client,
and when the *swap* is what was refused it re-sends the request exactly as it
arrived. "Wrong about this route" degrades to "this request went out unpinned",
which is the failure mode everything else here is already built to tolerate.

### Keeping a session's bridge when the account rotates

Swapping the bearer is only half of it. Claude Code also writes a *pointer* —
naming the bridge, the sequence to resume at, and the account it believes it is
— and on the next launch compares that recorded account against
`~/.claude.json`'s `oauthAccount`. A mismatch is a veto:

```
reattach vetoed: the credential store account changed since this conversation's
pointer was persisted — minting fresh, history channels suppressed
```

The comparison is against the account cswap currently has **active**, never
against the pin. And Claude Code stamps the pointer with its own login, not
with the bearer this proxy swapped in — so under a perfectly working pin the
bridge belongs to the pinned account while the pointer names whichever account
happened to be active. Rotate once between two runs and the veto strands a
bridge that was reattachable the whole time. Measured on one machine: **14 of
14** live sessions held a pointer that disagreed with the login. What follows
from that — veto, fresh mint, history suppressed — is Claude Code's code path
as read at 2.1.233, not a second measurement and not documentation: none of
this is documented anywhere, it is decompiled. Nobody relaunched all fourteen
to watch it happen.

So since 0.1.81 the pin restamps the pointer of sessions that are **not
running** with the account that is live right now, and the pointer then agrees
with the login by construction. Two hooks, because neither covers the other's
sessions:

| hook | reached by | timing |
| --- | --- | --- |
| `heal` | `cswap pin --ensure`, the rc hook before every hand-launched `claude` | backgrounded by the rc file, so it can lose the race against the launch it precedes |
| `ensure_proxy` | a `cswap run` that starts Claude Code without `CLAUDE_CONFIG_DIR`, and a hand-typed `cswap pin <n>` | synchronous, before `execvpe`; a `cswap run` with a profile of its own never reaches it, so that profile is not swept |

Losing that race costs the current launch and nothing else: the pointer a pass
misses is restamped by the next launch on the machine, and a session that gets
vetoed once still ends up with a working bridge — just a new one.

**Restamped, not blanked.** Removing the owner also clears the veto, and it is
the more obvious move, but the same branch decides something else:

```js
if (!He) { He = Qe.id, Oe = Qe.seq;
           if (!Ir || !hzs()) Ke = true;      // Ir = owner matches the login
           … `${Ke ? "reattach-or-fail" : "fresh-mint fallback"}` }
```

No owner means no match means **reattach-or-fail, with the fresh-mint fallback
switched off** — so a pointer naming a bridge that has since been deleted (by
another machine's sweep, by `/cleanup-rc`, from claude.ai) leaves that session
with no Remote Control at all. A *matching* owner keeps the fallback, which
makes a wrong guess cost exactly what it costs today: a new bridge. That is why
nothing here has to prove which account owns a bridge, and why there is no
cache to go stale.

The `hzs()` in that condition is a server-side feature gate whose `true` is a
client default, so the fallback is Anthropic's to keep rather than something
this package can guarantee. Removing the owner loses it unconditionally;
matching loses it only if that gate is ever turned off.

**Two stores, and the live one is not the obvious one.** The pointer lives in
`~/.claude/jobs/<jobId>/state.json` when `CLAUDE_JOB_DIR` is set and in the
transcript's last `bridge-session` record otherwise. A session that has been
both keeps a stale transcript record forever — 12 of 13 live sessions here are
background jobs whose transcript record disagrees with their job record.

**What it restores is the bridge, not the backfill.** `noHistoryBackfill` is
copied through, and `if (Qe.noHistoryBackfill) le = true` runs on the reattach
branch too, so a pointer carrying it reattaches with history channels still
suppressed — 12 of 12 job records here carry it, and Claude Code ORs it forward
so it never clears. The session keeps the same conversation and the same
sequence position instead of starting over on a new bridge.

That `le` also skips Claude Code's own title derivation (the block is
`else if (!le)`), so the name does not come back from CC either — it comes from
this package: the daemon's sweep puts each session's local name on its bridge
whenever the server has invented one, which is what `titles_to_restore` is for
and what 0.1.80 shipped. Restamping and title restore are two halves of the
same outcome, and neither replaces the other.

Nothing here clears the flag. Doing that would push transcript history to the
server, which is not this proxy's call to make — and a draft that wrote the
flag ON, to preserve a suppression on a branch that turns out to be unreachable
at launch, would have cost every ownerless pointer its messages and its name,
permanently. It was removed.

## Gzipped request bodies

A `/v1/messages` body of 4 KiB or more that names no `Content-Encoding` goes
upstream gzipped (level 6), with `Content-Encoding: gzip` and the new
`Content-Length`; trace and retries keep the plaintext. A request that
names any encoding passes through byte for byte.

```bash
CSWAP_PIN_GZIP_REQUEST_BODIES=auto   # on, off or auto (default; anything else is auto)
```

`auto` gzips only when no CCF hop follows: CCF decodes, fixes and re-encodes the
body itself, so there only CCF compresses. `on` always gzips, `off` never. The
variable wins over cswap's `pin.gzipRequestBodies` setting (re-read every 2
seconds). cswap has no `config set` key for it yet: edit cswap's `settings.json`
by hand (`{"pin": {"gzipRequestBodies": ...}}`) until cswap knows the key. It
takes `true`/`false`, `"on"`/`"off"`/`"auto"`, and absent means auto.

## Falling through a dead hop

The pin dials through whatever egress proxy the machine already has, and that
proxy usually has one behind it. When a hop dies the request has to reach the
hop *behind* it — falling through to a direct dial is not "no proxy" on a
machine whose direct route is a TLS-inspecting corporate proxy, it is a `403`.

So the pin asks each hop what it chains through, **while that hop is still
answering** — the only moment the answer can be trusted, and the only moment it
is free. Measured on one machine: the record named a single hop for a day while
that hop's own `/health` had been naming the next one the entire time, because
the question was only ever asked at launch. When the inner hop died, a chain
that could have stepped one hop out went direct instead.

## IPv6 that resolves but does not route

Every upstream dial (direct, through a hop, and the blind tunnel) races the
resolved addresses the way RFC 8305 describes: IPv6 and IPv4 interleaved, the
next attempt started 250 ms after the previous one or at once when one fails,
the first to connect kept. A plain `socket.create_connection` gives each
address the whole 15 s in turn. On a machine whose IPv6 stops carrying traffic
while it keeps a global address (measured on a cellular modem), AAAA still
resolves first, so every pinned request hung while Claude Code's own direct
dials, which race the same way, kept working.

## A connection is not a thread

An upstream that accepts and never answers used to cost one OS thread per
connection, and a client that retries forever opens them faster than they
drain. Measured on a 48-core box: **27,491 threads / 44,121 FDs in 40
minutes**, load 16,483, rescued by hand.

Connections are multiplexed on one selector instead. Measured with
`tools/thread_probe.py`, idle CONNECT tunnels against a local upstream:

| open tunnels | before | after |
| --: | --: | --: |
| 50 | 55 threads | 5 |
| 150 | 155 threads | 5 |
| 300 | 305 threads | 5 |

A ceiling was tried first and removed: it turns the 257th retry into a
refused connection and leaves the coupling in place.

Tunnels to hosts that are not Anthropic's (the same population as the ceiling
below) run on a second selector thread of their own. Every command Claude Code
runs inherits `HTTPS_PROXY`, so one bulk `aws s3 sync` shared the bridges'
selector and deafened 12 of 17 Remote Control bridges. The cost is one flat
thread: `thread_probe.py` reads 6 threads idle and 7 from 50 tunnels up to 256.

One ceiling is back, for a different resource. A fan-out of tunnels to hosts
that are not Anthropic's (an agent's 48 parallel bulk transfers, measured at
~500 tunnels) used every fd the egress hop had, and Claude's own `/v1/messages`
CONNECTs through the same hop got `502`. So at most 256 blind tunnels to other
hosts are open at once; the 257th waits 2 s for a slot, then gets the same
`503` with `Retry-After: 2` as a dead hop, and nothing else is counted:
`anthropic.com`, `claude.ai`, `claude.com` and `claudeusercontent.com` (and
their subdomains) are never capped. It bounds the hop's fds, not threads, so
the coupling above stays gone. `thread_probe.py` tunnels to `127.0.0.1`, so its
300 row now tops out at 256.

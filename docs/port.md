# The port

Nothing is hardcoded. The first daemon binds port `0` — the OS picks — and
records what it got in `<cswap-backup>/pin-proxy/proxy.json`. Later starts try
to reclaim that number and fall back to another ephemeral port if anything else
already holds it, so a port you are using is never taken from you.

Reclaiming matters because a running session's `HTTPS_PROXY` is fixed when it
execs: coming back on a different port would leave that session dialling an
address nothing answers, and its requests would then go out *unpinned* rather
than fail loudly.

## The port outlives the daemon

The socket is bound by a **holder** — a process that never serves a request.
It binds, starts the daemon, and waits. The daemon accepts on that inherited
descriptor, so there is no relay and no extra hop: the connection the client
makes is the connection the daemon serves.

That is what makes a crash survivable. A planned restart already keeps the
port (the outgoing daemon hands its socket down), but a `kill -9`, an OOM
kill or a segfault skips every cooperative step — and an unowned port is
permanent for a live session, whose `HTTPS_PROXY` was fixed at exec.
Measured: **twelve `kill -9`s** of the daemon while four clients hammered the
port — **6,388 requests, 0 refused**, same port throughout, a new pid each
time. The 41 resets in that run are the killed daemon's own in-flight
requests, which a crash must cost; a *planned* restart costs none.

The reason it is zero rather than small is that the holder never releases the
socket between children. It binds once and keeps it; each daemon accepts on
the inherited descriptor. So there is no re-acquire to lose, and a connection
arriving mid-crash waits in the kernel's backlog instead of being refused. A
supervisor that closes and rebinds has a window there by construction, however
narrow — a peer measured 1 refusal in 40 requests on that shape.

The holder reads the daemon's exit rather than guessing:

| exit | meaning | what the holder does |
| :-- | :-- | :-- |
| `0` | idle teardown — it meant to go | release the port, do not respawn |
| `75` | `SIGTERM` under a holder: a redeploy | restart at once, same socket |
| other | killed or crashed | restart on a 0.25s → 5s ladder |

`CSWAP_PIN_SELF_HEAL=off` turns every automatic replacement off — the holder's
restart above and the self-upgrade below — for when you are debugging the
daemon and a respawner fighting you is worse than a dead port. `cswap pin
--heal` and a launch still repair, because those are you asking.

`CSWAP_PIN_ALLOW_DIRECT=1` restores the old fall-through to a DIRECT dial when
every configured hop is unusable. Off by default since 0.1.251: on the network
it was measured on, the direct route is a corporate TLS-inspecting proxy,
which answers 403 "Access restricted by network policy" to API and Remote
Control requests, and Claude Code renders that as "Please run /login" (measured
2026-09-07, 49 direct dials in 22 minutes, one fleet-wide login wave). That is
one network's behaviour: set the opt-in only when a direct dial from your
machine reaches the internet. Without
the opt-in the pin answers `503 Service Unavailable` with `Retry-After: 2` and
logs `egress REFUSED` once per outage; the client retries, nothing is asked to
log in. A host with no chain configured is unaffected and dials direct as
before. The daemon reads the opt-in from ITS OWN environment, fixed at exec,
so a running daemon never sees a later export: set it in the shell that starts
the next daemon (`export CSWAP_PIN_ALLOW_DIRECT=1; cswap pin --heal`).

`CSWAP_PIN_EXIT_WITH_PARENT=1` makes the holder die when the process that
started it dies. **Do not set this.** A holder is meant to outlive its
launcher — `cswap pin` spawns it and exits, a shell backgrounds it and the
shell exits — so with this on, a normal launch loses the port within a couple
of seconds and every session wired to it is stranded. It exists for a test
runner: a `SIGKILL`ed pytest otherwise leaves holders behind (151 of them,
9.17 GiB, measured), and the suite sets it for the one case that asserts that
cleanup.

`CSWAP_PIN_CODE_WATCH_S=<seconds>` sets how often the daemon checks whether
the code on disk changed, from 1 to 30 seconds; the default is 30, and any
other value is the default. **Do not set this on a fleet.** Only the throwaway
pin of the Rule 0 sandbox sets it, to shorten its rehearsal of a deploy. The
daemon reads it once, at start, and writes a `code watch ticks every` line to
`daemon.log` when it is not 30.

Two opt-in traces, both off unless you name a file:

```bash
CSWAP_PIN_DEBUG=/tmp/pin.log     # one line per request
CSWAP_PIN_SHAPE=/tmp/shape.log   # the message-array shape of each request body
```

And an opt-in slow-request report, off unless you name a threshold in
milliseconds. It writes to `daemon.log`, so it stays silent until asked —
always-on it produced about 38 lines an hour on one fleet, which is noise in
the file people read to find out why a daemon died.

It goes in the section `cswap pin <email>` already writes in cswap's own
`settings.json` (`~/.local/share/claude-swap/settings.json` on Linux,
`~/.claude-swap-backup/settings.json` on macOS), so there is no new path to
remember:

```json
"remoteControl": { "pinnedEmail": "you@example.com", "debugSlowMs": 1500 }
```

Edit it while the daemon serves; it is re-read within seconds. Restarting the
daemon is the one act guaranteed to hide an intermittent stall, so a switch
that needed a restart would be useless for this. `CSWAP_PIN_SLOW_MS` wins for
a deployment that would rather set it in the environment.

Each line splits the round trip three ways — inside the pin, waiting for the
server, and getting the request out through the chain — because the total
alone cannot say whose problem a stall is. The pin's own share names the
stage the time went to (`probe`, `lock`, `store`, `refresh`, `cfglock`,
`splice`, `deaf`, `retry`, `target`, largest first, and `other` for
what no stage covers), as in
`8451ms of it inside the pin (probe 8400ms, other 51ms)`. The route is logged
without its query string or session id.

**Session affinity (off by default).** When cswap switches the live account,
Claude Code's next request goes out on the new account's token and the prompt
cache the session built on the old one is lost. With session affinity armed, a
conversation whose last `/v1/messages` was within `autoswitch.cacheTtlSeconds`
keeps the account it was on: the pin sends that request with the kept slot's
*stored* access token. A conversation is a session's main thread
(`x-claude-code-session-id`) or one subagent of it (that and
`x-claude-code-agent-id`): each has a cache of its own and is kept on its own,
a new one on the account its first request arrives on. The pin sends a stored
token only while it has an `expiresAt` and is unexpired (it never refreshes one
and never spends a grant), the slot is not walled or disabled and every window
reads under the slot's keep bar (below), and the client's token and the kept one
both belong to a slot in your roster and to different
ones. A new or cold conversation, a Console API key or an expired one is forwarded
exactly as without it. A reply that shows a kept slot at or over its own
limit takes the slot out at once, without waiting for the next snapshot. If the kept account answers 401, 403 or
429, the pin takes that answer back before the client sees any of it, rests
the account (until the 429's reset, else 60 s) and resends on the client's own
token, so the client only ever hears from the live account. A 404 is the server
saying the thread a held send names is not on that account, and a resend on the
live account answered 404 again every time it was measured, so it is relayed to
the client, which replays the conversation in full and is routed to the kept
slot again; the conversation stays on it, the account is not rested, and a main
thread's kept body is forgotten. Each take-back
writes a line to `daemon.log` (the slot, the status code, the rest in
seconds, at most one a minute per slot and code; the take-backs it folded into
"; N more" are written by the next snapshot rebuild once the minute is up), the
account's usage headers on that reply always reach cswap's usage store (a 429
is never held back by the 30 s throttle), and a request sent on a kept token
shows `kept=<slot>` in the `trace-to` log.

A request never waits on the store or the Keychain for any of this. A
snapshot of the roster (which slot stores which token, which slots have
headroom) is rebuilt on a thread of its own, at most every 30 s and one at a
time, by whichever armed request finds it that old, or by a thread of the pin
while a session is inside the cache time (or carried in from a predecessor),
since with none nothing would read it; the request only reads it. With no
snapshot yet, one older than two minutes (a rebuild that failed or is stuck: `daemon.log` names
the exception class, and `/health` `cache_aware.snapshot` has `age_s`,
`last_rebuild_ms` and `failures`), or a client token the snapshot has not seen
yet (a token that rotated: the first request with it starts a rebuild at
once), the request goes out on the client's own token and the session keeps its account: it is not rebound to that token,
and its clock is not renewed, so the cache time still ends it. So with a stale
snapshot a session can go A, then B for the requests that find it stale, then A
again, and thinking blocks made on B are later sent to A. A rebuild that has
not returned after two minutes is abandoned, a `daemon.log` line says so, a new
one starts, and the abandoned one's late answer is thrown away. At most three
abandoned ones are left waiting: a store stuck for good costs four threads
(the three and the rebuild now running), and once the third is abandoned
`daemon.log` says affinity stays off until one of them returns or the daemon
restarts.

The keep bar under the `dynamic` strategy is where cswap leaves its primary,
99% used (its `PRIMARY_WALL_PCT`, 1 point short of full in a cswap without the
constant); the slot's own switch threshold or weekly cap applies when it is
lower. So a warm conversation stays through the engine's other moves until
its slot reaches that bar. A switch for an `expiring-window`, one away from an
`overloaded` account or one made by hand moves it to the target. In a cswap
without `last_engine_switch` the pin reads the engine's
`autoswitch_state.json`, where that first move is named `consume-first` and a
switch made by hand or by the pin is not recorded.

It is armed by cswap, not by a file here: `autoswitch.strategy` is `dynamic`
and `pin.cacheAware` is true (the old name, `autoswitch.cacheAware`, is read
while the new one is absent), re-read within seconds, so turning it off
takes effect without a restart. A cswap without the `dynamic` strategy never
arms it. The old switches, `remoteControl.sessionAffinity` in `settings.json` and the
`session-affinity` file in `<data>/pin-proxy/`, no longer arm anything. The
state is in memory and bounded. A daemon handover carries the bindings
(conversation id, slot, email, time of its last request: never a token, never a
conversation) in `affinity-carry.json` beside `proxy.json`, written by the
running daemon at most every 5 s while armed, and the successor lands them with
its first snapshot, so a conversation inside the cache time keeps its account across
the handover; the first release to carry them hands over cold, since the
predecessor writes none. The kept bodies (see Keep-alive) cross a handover in
memory only, never through a file: for five minutes after it starts, or until
it releases its own listener, the successor listens on `.carry-<pid>.sock`
(mode 0600) beside `proxy.json`, and the predecessor sends over it each `full`
body and each `held` one whose rebuild is ready, as the slot they went out on
(never a token; an `x-api-key` header keeps its name and loses its value) and
the idle clock as wall time, to the process `proxy.json` names, else the newest
socket. A release sends as it lets go of its listener, to a successor already
listening; a hand-down releases before its successor exists, so it sends once
that successor has published, and keeps its bodies until then. The successor
lands one for a session it has bound to that slot and holds no body of, when
its snapshot keeps the slot, on its own token for the slot, and starts its
sender. A successor that is not there, or slow, gets nothing: the whole send
stops at five seconds and the bodies are dropped, as they were before this, so
a release is never held up longer than that.

A snapshot older than two minutes is still used for a slot it read at least 10
points under its keep bar, for
up to an hour (cswap's own trust limit for a reading); a reply from the kept
account updates that reading. A slot whose stored token reads expired is not
kept this way: that expiry is as old as the snapshot, and cswap may have
refreshed the token since, so the session is left alone as for any old
snapshot. A fresh reading that lacks a window which has just
rolled (its last reading's `resets_at` has passed) counts that window as 0%
and scores the slot on the rest; one never measured is still no reading.

**Keep-alive.** While armed, the pin keeps each session's last main-thread
`/v1/messages` body that asks for the 1 h cache tier (in memory only, never
logged, bounded in count and bytes, dropped with the session's entry or when
the switch goes off; a subagent's request never replaces it). A main-thread
request that writes another cache drops it: a final breakpoint on the 5 minute
tier, a body too big to keep, or a `message-threads-` turn with no breakpoint
(it advances the history the server holds). A main-thread request with no
`cache_control` at all (a title or hook-evaluation call) writes no cache and
is ignored: the API's 1 h entry is still there. The body also records the
bearer its request went out on; when that is on another account than the
session is bound to (a stale snapshot sends the client's own token and leaves
the binding), the cache is not on the bound slot and the sender drops the body
(`sent on another account`) rather than write it there. A thread of its own
looks once a minute for a session whose body is about 55 minutes old (the
body's own clock: a subagent's request does not reset it, a 2xx ping does) and
whose slot the pin would keep, and it ends when the switch goes off or the
process hands its listener to a successor. It sends that body once more with `max_tokens` 0 and
`stream` false, on the kept slot's stored token, so the API's cache is renewed
before it expires: at most two per real request, and none for a prefix under
20,000 tokens (a held body's is unknown, so its first ping goes out and the
reply measures it; the rule is the pin's, and a cswap that ships
`autoswitch.keepalive_due` is asked first and must agree). A body is `held` when
it carries a `thread`
(a `message-threads-` request whose history the server holds) and `full`
otherwise, whatever the beta header says. A full body is replayed as it was. A
held body is never replayed: the server refuses a `continue` it has already
served (400 while its ~300 s thread lives, 404 after), so the pin rebuilds the
conversation as it relays it (the last `create`, then each reply, rebuilt from
the SSE it relayed with its thinking signatures and tool input, and each later
`continue`'s messages) and pings that as a `create`, the form `rebuilt`: the one
message breakpoint (`1h`) on its last block, the create's `system` and `tools`
as they were. It reads 30864 of 30866 tokens at 56 minutes idle with the
thread gone. The rebuild lives in memory beside the body, under the same
bounds, and is dropped, counted by reason, when it cannot be the conversation
the cache holds: a 404 (the thread is gone), a `continue` that does not name
the last reply, a rebuild over the body cap, a tee that failed. A `continue`
the API answered with a 429, a 5xx or a 400, or whose stream ended in an
`error` event, made no message, moved no thread and renewed no cache: the
rebuild gives it back, with the session's idle clock from before it, and its
retry carries on from the turn before. (A 429 on a request the pin sent on a
kept slot is another outcome: that slot refused it, the retry goes out on the
client's account where the cache is not, and the session's entry is dropped,
counted `taken back`.) A reply cut short (Esc, a dropped stream) leaves the
rebuild pingable, since the cache holds the request's messages, but no
`continue` chains to it. A held body with no rebuild is refused (`a held
thread with no rebuild`), as is a headless session's. To read the replies the
pin asks the upstream for an uncompressed one to an armed held request. It never refreshes,
consumes or probes a token: an expired stored token is refused. Any answer but
a 2xx, a 429 or a 401 included, is counted and ends that session's pings until
its next real request; it never reaches the wall, take-back, rest or switch
paths. A form no sandbox run has measured is refused (`form not measured`).
Each ping writes one line to `daemon.log`: the slot, the form, the status,
`cache_read` and `cache_creation`, whether it was a hit, and the reply's
`utilization` headers. A ping the API refuses writes `error.type`,
`error.details.error_code`, `error.message` (120 characters, control
characters and backticks made spaces) and the `request-id` header instead,
never the body as received.

`/health` carries a `cache_aware` key (additive): `armed`; per slot, `warm`
conversations, how many of them `kept`, `prefix_est` (tokens, summed; a held body
counts 0 until a ping measures it) and `ttl_left_min_s` (the kept body's own
clock where there is one, else the binding's); `pings` (`sent`, `hit`,
`refused` by reason, each reason counted once per request; a session not idle
long enough yet is the normal state and is not counted, and nor is one whose
slot is not kept until a ping is otherwise due (one that is, and is refused for
its slot, is, and `daemon.log` says the slot and why, once a minute at most per
slot and reason; spent pings or a small prefix keep their own reason); `cost`,
the `input`,
`cache_read`, `cache_creation` and `output` tokens the answered pings used; and
`forms`, the same four per ping form, `full` and `rebuilt`: `hit` over `sent`
of `rebuilt` is what a held session's keep-alive achieves); `rebuilds` (`kept`,
the held requests a rebuild took in, and `dropped` by reason); `carry`
(`sent`, `landed`: kept bodies sent to a successor and landed from a
predecessor, since this process started); `snapshot` (`age_s`, `last_rebuild_ms`, `failures`); `captures` (`kept`,
and `dropped` by reason, for main-thread requests; a subagent's, and one with
no `cache_control` at all, are neither); and `since`, when this process started
counting. Never a session id or a byte of a
conversation.

`CSWAP_PIN_LISTEN_FD` and `CSWAP_PIN_LISTEN_FROM` also appear in a daemon's
environment. They are how a process hands its listening socket to the next
one, written by the parent at spawn — not settings, and setting them by hand
makes a daemon adopt a descriptor that is not the one it was given.

A redeploy is the same story from the other side. Under a holder the daemon
does not hand its socket to a successor — it exits `75` and lets the holder
put the new code on the socket it already owns. Handing the port out of the
holder is what left one machine's pin unwired for 76 minutes while every
component reported healthy.

A daemon that is NOT under a holder still hands its socket down, and the
successor it starts gets a holder that **adopts** that socket rather than
binding a fresh one. There is no race to lose: the descriptor is already bound
and listening. That is what makes the first upgrade onto this version safe as
well as every one after it.

## A daemon that outlives its holder gets a new one

A holder can die without taking its daemon with it, and nothing looks wrong
afterwards: the daemon already holds the socket, so the port keeps answering.
What is gone is the property above — every spawn lands under a holder — so the
*next* death takes the port down for good.

The daemon notices by asking a question it was already able to answer. Its
`CSWAP_PIN_HELD_BY` names the holder that started it, and an orphan is
reparented to init, so the marker and `getppid()` disagree the moment the
holder dies. Nothing signal-specific: a `SIGHUP`, a `SIGQUIT`, a segfault and a
targeted kill all land the same way. It then hands over exactly as a code
change would, and the successor's holder adopts the socket.

Measured, under load across the whole orphaning: **110,188 requests, 0 refused,
0 reset**, same port, one holder afterwards.

## When the holder and its daemon die together

The two rows above both leave *something* alive that can put the port back. The
row neither covers is both going at once — `cswap` fully off, an OOM kill that
takes the process group, a machine being torn down. The descriptor is closed by
the kernel with the last process holding it, and a session's `HTTPS_PROXY` was
fixed at exec, so it has no way to learn the address moved. Measured with both
gone: **198 of 199 ConnectionRefused**, permanently.

**On Linux, killing the holder alone is already this row.** The daemon is
spawned to exit with its parent (`PR_SET_PDEATHSIG`, and see
`CSWAP_PIN_EXIT_WITH_PARENT`), so the kernel takes it down with the holder and
the descriptor closes with them both. macOS has no equivalent primitive, so
there the daemon outlives its holder still holding the socket and its own
watchdog puts a fresh holder back. Same command, same lineage shape, measured
the same day: **147 probes / 0 unanswered on a Mac, 232 of 241 refused on
Linux**. Anything reasoning about "the holder dies but the daemon survives" is
reasoning about Darwin.

The signal matters as much as the target, and in the same direction:
`SIGTERM` leaves the holder able to run its teardown — drain the daemon, hand
the socket down — while `SIGKILL` denies it exactly that. The handler *is* the
handover.

So a third process holds the same descriptor and does nothing with it. It is
spawned detached (its own session, so a `ctrl-C` or a group-delivered `TERM`
aimed at the holder misses it) and it **never accepts** — CPython only accepts
when you call `accept()`, so a listening socket can be held in silence. That is
what makes this a dormant holder rather than a relay: it forwards no bytes, so
none of the byte-shuffling failures a relay has to get right exist here.

`CSWAP_PIN_STANDBY_FROM` carries the pid it was born under. It acts only when
**both** are true:

- `getppid()` no longer reads that pid — *not* `== 1`, which never happens on a
  subreaper host (`systemd --user`); a standby that never arms while still
  holding the descriptor makes the address accept-and-hang, strictly worse than
  refusing.
- the daemon `proxy.json` names is gone — `kill(pid, 0)`, microseconds and no
  socket — **and** one 250ms probe to the port gets **no byte back**. The
  recorded pid is asked first because it is the cheapest and most direct
  evidence there is: silence is only a *proxy* for "nothing accepts", and a
  loaded daemon can stay silent longer than any window worth waiting. Any byte
  counts and the status is ignored — a live daemon answers `407` and a peer's
  carrying relay answers `503`, and both mean "somebody is behind this socket".

Either condition alone is wrong: while the holder lives it is already respawning
its own daemon, and a silent port during an ordinary daemon crash is a gap the
holder closes by itself (measured: 407 of 408 requests served across a daemon
`SIGKILL`, max time-to-first-byte 6.3ms).

When it does act it does not serve traffic — it puts a holder back on the
descriptor it was already holding, and requests that arrived meanwhile are
waiting in the backlog of a socket that never stopped listening.

**What it cannot preserve is the connections the dead daemon had already
accepted.** Those bytes are in a process that no longer exists and no successor
can produce them. Measured with a peer's instrument — sampling a real session's
ESTABLISHED connections every 200ms across the kill — the session's connections
drop to zero and are re-made about 851ms later. What survives is the *address*,
which is the part a session cannot relearn, and that is the whole point:
`HTTPS_PROXY` was fixed at exec, so a client that retries finds a listener
instead of the 198-of-199 ConnectionRefused above.

So **"zero requests lost" is a claim about a retrying client, not about
connection continuity**, and elapsed time cannot tell the two apart — a reset
that is re-made in under a second looks identical to no reset at all. The
upgrade path above is the stronger one: there the socket is handed on, so
connections are never reset in the first place.

**Only `SIGHUP` releases it.** `SIGTERM` and `SIGINT` are ignored outright:
`TERM` is what a supervisor, a `systemctl stop` or a stray `pkill` sends, and
that is exactly when the sessions still need the address. A peer on this design
measured their graceful path as *more destructive than `kill -9`* for want of
that distinction. `PortHolder.stop()` — a deliberate release — sends the
`SIGHUP` itself, so releasing the port really releases it.

## A daemon the macOS Keychain refuses is moved into the caller's session

On macOS a process outside the login session (one started over `ssh`, say) is
refused Claude Code's OAuth Keychain item (`security` rc=36), and every daemon
it spawns inherits that, successors included: every successor is born of the
holder. Such a daemon still serves and can report `can_pin` true, but its 429
wall cannot switch slots. Killing the trio to start another cuts the held
tunnels, so the **socket** moves instead.

- The daemon reads its own refusal once, at start, and `/health` says
  `"keychain_denied": true`. The key is absent for a daemon that is not
  refused, and off macOS.
- Exactly these commands trigger it: `cswap pin --ensure` (what the rc hook
  runs on every launch) and `cswap pin --heal`, through `heal`'s
  serving arm (`--ensure` reaches `heal`, never `ensure_proxy`), `cswap
  run` with the default login and a hand-typed `cswap pin <n>`, through
  `ensure_proxy`. Each finds such a daemon, and when the caller is **not**
  itself refused and sees the daemon's pid (host and container share `$HOME`,
  not pids), starts a **detached helper** (`python -m cswap_pin.proxy
  --relocate <certdir> <account> <email>`, stderr to `daemon.log`) and returns
  the current port **at once**: the old daemon keeps serving, its record stays
  valid (the helper's spawn does not mark it as handed over), and no launch
  waits on the move or on the helper's lock. The helper is the caller's own
  child, so it shares the caller's macOS audit session. The launch's own
  checks are reads, and its Keychain check is one read, never the two a second
  apart the helper makes. Only one runs at a time: a caller that finds the
  spawn lock held starts none. The helper takes the spawn lock, binds
  `pin-proxy/.successor-<pid>.sock` and waits 60 s; a daemon acts only on a
  rendezvous younger than 50 s, so it never connects to a socket nobody
  accepts on. The daemon's next watchdog tick (at most 30 s) sees it, whatever
  else that tick wanted (stale code, a blind mint), and asks its holder, which
  answers the daemon's own ask by sending the helper the live listening socket
  over that rendezvous instead of spawning (the holder's own replace of a
  wedged daemon never hands off). The helper runs `_spawn_daemon(listen_fd=)`
  itself, so the new holder is its child and `CSWAP_PIN_LISTEN_FROM` its pid,
  and the old daemon runs the ordinary gapless sequence: wait for the
  successor's record, stop accepting, drain **uncapped**, exit 0. The helper
  exits once the new daemon has published.
- **The old holder stands down on every exit of its draining daemon.** Once
  `proxy.json` names another live daemon, an exit 0 (the drain ended), 75 (a
  TERM during the drain) or a crash (an OOM kill) respawns nothing, the old
  lineage's standby is released while the drain still runs, and the socket is
  closed only after its daemon is gone.
- **One move per lineage.** The helper stamps `CSWAP_PIN_RELOCATED=1` into the
  lineage it starts, and a daemon that carries it is never moved again.
- **Off macOS nothing changes**: the refusal does not exist there, so a launch
  asks the daemon nothing extra (not even `/health`) and a daemon starts no
  thread to read it.
- **Opt-in: pull a daemon from another pid namespace.** A caller that sets
  `CSWAP_PIN_RELOCATE=1` (an env var, because host and container read one
  `$HOME`) and cannot see the recorded daemon's pid asks for its socket on
  `/health`'s word instead of the ps and `/proc` clauses (which read "not
  mine" across namespaces): the same successor-first move, on any platform.
  It is **directional**: only the side with the knob pulls, and only a pid it
  cannot see. One `/health` field, `"relocated"`, decides. It is published
  only by a daemon whose own holder runs this code (the holder marks the
  daemons it starts with its pid in `CSWAP_PIN_HOLDER_HANDS_ACROSS`, an
  internal mark and not a setting, and a daemon under an older holder carries
  no mark), so ABSENT refuses (the holder cannot hand across namespaces),
  `true` refuses (this lineage was already moved, the ping-pong backstop) and
  `false` allows the pull. A daemon outside the helper's namespace cannot
  see its pid either, so it finds the rendezvous by a connect instead of
  `kill 0` (the helper accepts until a descriptor arrives, under one
  deadline), and the old holder reads the successor from the port's `/health`
  unless its pid is a pin daemon of this certdir in the holder's own ps (a pid
  that merely answers `kill 0` may be an unrelated process here, T2948), so it
  stands down for a live successor and not for a dead one.
- **Nothing is cut and nothing is stranded if it fails.** If the helper dies
  or the successor never publishes, the old daemon keeps serving past its
  bound (no capped drain, no exit 75) and its holder keeps its respawn duty.
  The bound is `_RELOCATE_WAIT_S` (180 s), not the 10 s `_SPAWN_WAIT_S`: a
  helper-spawned successor measured 0.54 s to serve on a quiet box and 9 s with
  16 busy loops sharing its CPU, and 56-85 s on a loaded Mac (T1935).
- Not verified on a Mac: that a lineage spawned from the login session is read
  as not refused. The new daemon's own `/health` is the measurement, and a
  lineage that is read as refused anyway stays where it is (one move).

## `/health`'s `pin_identity_mismatch` is a verdict of one generation

An object means the bearer in the pinned slot answers as another account than
the pin (`{"pinned": ..., "bearer": ...}`). `false` means this daemon checked
its own bearer and it is the pinned account. `null` means no conclusive verdict
from this generation, for one of three causes:

- a fresh process or a handover successor before its first check;
- a check that ran and could not decide: the profile read raised, timed out or
  returned a non-dict, or there was no email to compare. It is retried after one
  backoff (`_IDENTITY_PROBE_BACKOFF_S`) and stays `null` while the profile read
  keeps failing;
- a pin that is the live login, where there is no spliced bearer to evaluate:
  the field stays as last evaluated (`null` on a fresh generation) once the pin
  becomes the live login, and nothing resets it.

A reader treats `null` as unknown, never as clean and never as foreign. The
verdict is not inherited across a handover: a verdict on the predecessor's
bearer does not vouch for the one the successor serves, so an upgrade through a
handover reads `null` again until the successor's first check. That check runs
within seconds of the successor's warm mint, so a `null` that persists well
past a handover points at the second or third cause, not at "not checked yet".

## Asking for a specific port

```bash
cswap pin --get_port          # what it is serving right now (for scripts)
cswap pin --set_port 41234    # serve there from the next daemon start
cswap pin --set_port 0        # back to dynamic: the kernel picks
```

A port you set outranks the reclaim above — it is a standing instruction,
where the reclaim is only about keeping live sessions attached. It takes
effect on the next daemon start, not immediately: moving the port under a
running session would strand it, since its `HTTPS_PROXY` was fixed at exec.

If the port you asked for is taken, the pin serves on another one rather than
refusing to start, and says so in `pin-proxy/daemon.log`.

**`CSWAP_PIN_PORT` is not a setting.** The pin writes it into `.claude.json`
as its own marker and Claude Code applies that block at boot, so inside a
pinned session it already holds the running daemon's port. Exporting it
changes nothing; use `--set_port`.

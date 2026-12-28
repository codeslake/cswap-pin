# Trust

The proxy generates its own CA to re-sign `api.anthropic.com` (and
`bridge.claudeusercontent.com`, for Claude in Chrome) and names it in
`NODE_EXTRA_CA_CERTS`. Node accepts exactly one file there, so an existing CA
(a corporate MITM, another local proxy) is **merged**, never replaced —
otherwise the session silently loses trust in every host the other proxy
re-signs.

**A remote proxy that intercepts TLS needs its CA.** When the pin chains
through a proxy, `cswap pin N` makes one CONNECT to `api.anthropic.com` through
it with the trust the daemon uses. If that proxy re-signs with a CA the pin was
never given, it prints a line starting `PINNED REQUESTS WILL FAIL` with the fix:
export the proxy's CA in `NODE_EXTRA_CA_CERTS` and re-run `cswap pin N`. The pin
is set either way, and the daemon already serving picks the CA up on its next
connection. A proxy that does not answer is reported, not fatal. A loopback
proxy's certificate is not checked, because the daemon does not verify the
origin through one.

**Replace-class CA variables are handed back.** `SSL_CERT_FILE`,
`REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` each replace a trust store, so the pin
never writes them and removes them from the `env` block of `.claude.json` while
it is wired. The values it removed are kept in the wiring receipt, and
`cswap pin --clear` puts them back.

**The proxy does not authenticate its callers, deliberately.** It listens on
`127.0.0.1` only, so the population it could turn away is other processes
running *as you* — and an earlier version did exactly that, with a secret file
in the cert dir. That defended against nobody: any process able to reach the
port could also read a `0600` file in your own home. What it did cost was real,
because a session's `HTTPS_PROXY` is fixed when it execs and cannot be updated
in place: arming the credential instantly `407`'d every session that had
started before it existed.

So the honest boundary is the loopback interface plus your user account, not a
credential. If you share a machine with logins you do not trust, do not run
this — the pinned account's token is reachable by anything that can reach the
port.

**Every shell a session starts inherits the pin.** Claude Code applies the
`env` block of `.claude.json` to its own process, so every child it starts,
Bash-tool shells included, inherits `HTTPS_PROXY`, `https_proxy`, `ALL_PROXY`,
`all_proxy`, `NODE_EXTRA_CA_CERTS` and `CSWAP_PIN_PORT`. The child's HTTPS then goes through
the proxy, which re-signs only `api.anthropic.com` and tunnels every other host
untouched. The trust it hands the child is wider than that: the CA is a full CA
(`CA:TRUE`) with no name constraints, so a Node child reading
`NODE_EXTRA_CA_CERTS` accepts a certificate that CA signs for any host. A
settings file's `env` is applied after that block and wins over it; see [A
settings `env` overrides the pin](launching.md#a-settings-env-overrides-the-pin).

To take those programs off the pin, see [Keeping the programs Claude Code starts
off the pin](child-programs.md).

**Accept Claude Code's trust dialog in your home directory by hand.** Trust
accepted in your home directory does not persist (Claude Code keeps it per
session by design), so a process started there, such as Claude Code's
background daemon or a background session, evaluates Remote Control as an
anonymous user and `/remote-control` can disappear. Set
`projects["<your home directory>"].hasTrustDialogAccepted` to `true` in
`~/.claude.json` yourself. This is Claude Code's behaviour, not the pin's.

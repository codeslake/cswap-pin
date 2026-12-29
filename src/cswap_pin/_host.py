"""Everything cswap-pin borrows from claude-swap, in one place.

The pin runs INSIDE claude-swap: it is loaded by `claude-swap[pin]`, reads the
account store cswap owns, and rewrites the config file cswap already rewrites.
So it needs part of cswap's internals — but "needs part of" is exactly the
coupling that made splitting the two hard in the first place, and an import
scattered across 2800 lines is a dependency nobody can see the shape of.

This module IS that shape. Listed once:

    paths.get_global_config_path      where the env block lives
    paths.get_default_global_config_path  the default profile's config: the
                                      other one a wiring can be in, and whose
                                      lock a launch also probes
    paths.get_claude_config_home      the config dir root
    paths.get_backup_root             cswap's data dir, which holds pin-proxy/
    settings                          read/write the pin record and the pin's
                                      switches
    exceptions.AccountNotFoundError   pin resolution failures
    exceptions.ConfigError            ...
    switcher.ClaudeAccountSwitcher    the account store
    autoswitch.report_reply           takes a wall, a refusal or an overload
                                      and decides (optional: else the pin
                                      stores the wall or refusal as a reading
                                      for cswap's engine, or, without
                                      `adopt`, switches; no overload is
                                      reported either way)
    usage_store.UsageStore.adopt      stores that reading (optional)
    locking.FileLock                  probes whether a `cswap auto` engine
                                      holds its lock
    autoswitch._message_error_burst   probed only: while cswap has it, the pin
                                      reports no overload
    autoswitch.proactive_switch_bar_pct    the used-% the engine switches at
                                      (optional: an older host has none)
    autoswitch.PRIMARY_WALL_PCT       points short of full the keep bar sits
                                      under `dynamic` (optional: 1 without it)
    autoswitch.cache_aware_active     whether session affinity applies
                                      (optional: the pin has the rule itself
                                      and asks cswap's copy first)
    autoswitch.last_engine_switch     the latest switch on record, with its
                                      trigger (optional: without it the pin
                                      reads the engine's state file and the
                                      roster)
    poll_policy                       reset times of the usage windows
    macos_keychain                    macOS: whether this process is
                                      refused the Keychain
    credentials                       the Keychain service name it asks for
    oauth                             token extraction and refresh
    claude_locks.claude_config_lock   serialize config rewrites
    claude_locks.proper_lockfile      the same lock on each config, for the
                                      clear and heal (with DEFAULT_TIMEOUT_S),
                                      and probed under a launch's own budget
    subscription.identity_key         the plan cache's key for the pinned
                                      account
    pin                               cswap's identity readers over its own
                                      backup store (set, show, re-pin, clear,
                                      heal and the TUI menu), its pin-record
                                      readers, and `run`, for the verbs that
                                      must work without this package; and, for
                                      the live login's tier, `_slot_for` and
                                      `pinned_identity`
    printer                           accent, dimmed, warning, error: the CLI's
                                      styling

Two rules follow from putting it here:

1. **Nothing else in cswap_pin imports claude_swap directly.** A new import
   elsewhere grows the contract silently; a new name in this file is a
   deliberate change to it, visible in one diff.
2. **claude-swap is a PEER, not a dependency.** It is not in our
   ``dependencies``: cswap-pin is loaded by claude-swap, so declaring it here
   would make the pair circular and pull the whole switcher into anyone who
   installs cswap-pin alone. The import therefore has to be able to fail, and
   ``require()`` is where that failure gets a readable message instead of a
   traceback from line 2000 of the proxy.
"""

from __future__ import annotations

from types import ModuleType

_HINT = (
    "cswap-pin runs inside claude-swap and cannot find it. "
    "Install the pair together: pip install 'claude-swap[pin]'"
)


class HostMissing(RuntimeError):
    """claude-swap is not importable, so the pin has nothing to pin."""


def require(name: str) -> ModuleType:
    """Import a claude_swap submodule, or fail with something readable.

    ``name`` is the part after ``claude_swap.`` — ``require("paths")`` gets
    ``claude_swap.paths``.
    """
    import importlib

    try:
        return importlib.import_module(f"claude_swap.{name}")
    except ImportError as exc:  # noqa: TRY003 — the message IS the point
        raise HostMissing(_HINT) from exc


def available() -> bool:
    """Whether the host is importable at all. For callers that want to check
    rather than catch."""
    try:
        require("paths")
    except HostMissing:
        return False
    return True

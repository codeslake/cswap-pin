"""`cswap pin`'s parser and the verbs that live in THIS package.

The half of `cswap pin` that only works WITH cswap-pin (setting a pin, showing
it, re-pinning) is `set_pin`, `repin_current`, `_warn_if_bridges_disagree` and
`pin_run` here; `command_args` and `command` are the parser and the verbs on
top of them. `menu_root`, `menu_rows`, `menu_action` and `view_switches` are
what the TUI's cloud menu and watch view show and do. `--clear`, `--heal`,
`--ensure`, `--state` and `--get_certdir` go to cswap's `pin.run`, because they
must be answered when this package is what is broken. These cases were
written against cswap's own copies and are ported with them: the behaviours
they defend (the rollback verdict is re-read, the pin names its account in the
live config, a note never fails the action) moved with the code.

THE HOST'S `pin` IS FAKED. CI installs the released claude-swap, which has no
`claude_swap.pin`, so the identity readers this code asks the host for
(`identity_for_config`, `_slot_for`, `_live_login_for_config`,
`_pinned_email_now`, `_config_address`, `_safe`) are stand-ins here, each a few
lines of what the host does, and so is the TUI menu's `pinned_identity`.
`settings` is the installed claude-swap's,
over a real settings.json. The host's `printer` is a stand-in too, tagging
each styling call so a case sees WHICH styler an arm used.

Two more are a launch's and the live login's: `launch_env` (the env a child is
routed with, and the dead wiring it removes only under free config locks, the
probe driven against real locks) and `splice_live_tier` (the pin account's
tier in place of a team or enterprise one). `paths`, `claude_locks`,
`subscription` and `oauth` are the installed claude-swap's; both config getters
point at scratch files; the host's tier helpers are stand-ins like the rest.

THE FAKE HOST `pin` CARRIES THE ENTRY POINTS THAT MUST NEVER BE CALLED BACK
(`FORBIDDEN`): once cswap's copies delegate to this package, a call from here
into them is an infinite recursion (`command` hands `run` only the verbs `run`
never sends back, and the case for that replaces it). They record the call
before raising, and the fixture asserts none was recorded at teardown for every
case that uses it, because a raise alone is swallowed by the very
`except Exception` guards these arms are full of.
"""

import contextlib
import itertools
import json
import logging
import re
import socket
import sys
import time
import types

import pytest

import cswap_pin.proxy as pin_proxy

FORBIDDEN = ("set_pin", "run", "repin_current", "_warn_if_bridges_disagree",
             "wire_launch_env", "splice_live_tier")
TIER_KEYS = ("subscriptionType", "rateLimitTier", "subscriptionTypeSource",
             "subscriptionTypeVerifiedAt")


def _record(backup):
    """The pin record as cswap's own settings file has it, or None."""
    try:
        rc = json.loads((backup / "settings.json").read_text()).get("remoteControl")
    except (OSError, ValueError):
        return None
    if not isinstance(rc, dict) or not isinstance(rc.get("pinnedEmail"), str) \
            or not rc["pinnedEmail"]:
        return None
    return rc["pinnedEmail"], rc.get("pinnedOrganizationUuid") or ""


def _write_record(backup, email, org):
    raw = {"remoteControl": {"pinnedEmail": email,
                             "pinnedOrganizationUuid": org or ""}} if email else {}
    (backup / "settings.json").write_text(json.dumps(raw))


@pytest.fixture
def host(monkeypatch):
    """The fake host `pin` and `printer`, and the recursion guard."""
    calls = []

    def _forbidden(name):
        def _call(*a, **k):
            calls.append(name)
            raise RuntimeError(f"cswap_pin called back into the host's pin.{name}")
        return _call

    real = pin_proxy.require

    def _tier_of(credentials):
        login = real("oauth").extract_oauth_data(credentials) or {}
        return {k: login[k] for k in TIER_KEYS if k in login}

    def _with_tier(credentials, tier):
        data = json.loads(credentials)
        login = data["claudeAiOauth"]
        data["claudeAiOauth"] = {
            **{k: v for k, v in login.items() if k not in TIER_KEYS}, **tier}
        return json.dumps(data)

    pin = types.SimpleNamespace(
        calls=calls,
        _SEAT_TIERS=("team", "enterprise"),
        _tier_of=_tier_of,
        _with_tier=_with_tier,
        _pinned_email_now=lambda sw: _record(sw.backup_dir),
        _safe=lambda exc: re.sub(r"(?<=://)[^/\s@]+@", "***@", str(exc)),
        _config_address=lambda oauth: (
            oauth["emailAddress"].casefold()
            if isinstance(oauth.get("emailAddress"), str) else ""),
        identity_for_config=lambda sw, email=None, num=None: None,
        _slot_for=lambda sw, email, org: None,
        _live_login_for_config=lambda sw: None,
        pinned_identity=lambda sw: _record(sw.backup_dir),
        **{name: _forbidden(name) for name in FORBIDDEN},
    )
    printer = types.SimpleNamespace(
        accent=lambda t: f"[accent:{t}]",
        dimmed=lambda t: f"[dim:{t}]",
        warning=lambda msg, *, file=None: print(f"[warn:{msg}]"),
        error=lambda msg: print(f"[error:{msg}]", file=sys.stderr),
    )
    fakes = {"pin": pin, "printer": printer}
    monkeypatch.setattr(pin_proxy, "require",
                        lambda name: fakes.get(name) or real(name))
    yield pin
    assert not calls, f"cswap_pin called back into the host: {calls}"


def _sw(tmp_path, *, account=("2", "user2@example.com", None), kind="oauth"):
    backup = tmp_path / "b"
    backup.mkdir()
    (backup / "settings.json").write_text("{}")
    return types.SimpleNamespace(
        backup_dir=backup,
        resolve_account=lambda a: account,
        _account_kind=lambda n: kind,
    )


def _name_in_config(account):
    """Write the global config (scratch, see conftest) naming ``account``."""
    email, org = account
    pin_proxy.require("paths").get_global_config_path().write_text(json.dumps(
        {"oauthAccount": {"emailAddress": email, "organizationUuid": org}}))


def _apply_recording(sw, *, returns=True, raises=None, seen=None):
    """`apply_pin` as the package has it: the record is written FIRST."""
    def apply_pin(switcher, email=None, org_uuid=None, identity=None,
                  everywhere=False):
        if seen is not None:
            seen.append({"email": email, "org": org_uuid, "identity": identity})
        _write_record(switcher.backup_dir, email, org_uuid)
        if raises:
            raise raises
        return returns
    return apply_pin


class TestNothingCallsBackIntoTheHost:
    def test_every_arm_stays_inside_the_package(self, host, tmp_path, monkeypatch,
                                                capsys):
        sw = _sw(tmp_path)
        _name_in_config(("me@example.com", "org-login"))
        _write_record(sw.backup_dir, "old@example.com", "org-old")
        monkeypatch.setattr(pin_proxy, "load_pin", lambda b: _record(b))
        monkeypatch.setattr(pin_proxy, "observed_bridge_owners",
                            lambda: {"cse_a": "org-stranger"})
        monkeypatch.setattr(pin_proxy, "live_remote_control_sessions", lambda: [])

        assert pin_proxy.pin_run(sw, None) == 0            # show + bridge warning
        assert "do not belong to it" in capsys.readouterr().out
        monkeypatch.setattr(pin_proxy, "apply_pin", _apply_recording(sw))
        assert pin_proxy.pin_run(sw, "2") == 0             # set
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            _apply_recording(sw, returns=False))
        assert pin_proxy.pin_run(sw, "2") == 1             # failed set + rollback
        assert pin_proxy.repin_current(sw) is False        # apply_pin says no

    def test_control_the_guard_would_have_seen_a_callback(self, host):
        """A guard nothing has tripped is not yet a guard."""
        for name in FORBIDDEN:
            with pytest.raises(RuntimeError):
                getattr(host, name)()
        assert host.calls == list(FORBIDDEN)
        host.calls.clear()


def _acc(number, email="one@example.com", *, alias="", org="", kind="oauth"):
    return types.SimpleNamespace(number=number, email=email, alias=alias,
                                 org_uuid=org, kind=kind)


class TestTheCloudMenu:
    def test_the_root_row_names_the_pinned_address(self, host, tmp_path):
        sw = _sw(tmp_path)
        title = "cloud account (slot order: numbers stay put)"
        assert pin_proxy.menu_root(sw) == (
            "Cloud account (RC/artifacts)\u2026 none", title)
        _write_record(sw.backup_dir, "cloud@example.com", "org-1")
        assert pin_proxy.menu_root(sw) == (
            "Cloud account (RC/artifacts)\u2026 cloud@example.com", title)

    def test_one_row_per_account_with_the_badge_and_the_api_key_note(
            self, host, tmp_path):
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "two@example.com", "")
        accounts = [
            _acc("1", "one@example.com", alias="work"),
            _acc("2", "two@example.com", org=None),
            _acc("3", "key@example.com", kind="api_key"),
        ]
        assert pin_proxy.menu_rows(sw, accounts) == [
            ("1  work (one@example.com)", "pin:1"),
            ("2  two@example.com  \u25cb cloud", "pin:2"),
            ("3  key@example.com  \u00b7 api key, cannot pin", ""),
            ("Clear cloud pin", "pin:clear"),
        ]

    def test_two_slots_at_one_address_light_one_badge(self, host, tmp_path):
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "shared@example.com", "org-B")
        rows = pin_proxy.menu_rows(sw, [
            _acc("1", "shared@example.com", org="org-A"),
            _acc("2", "shared@example.com", org="org-B"),
        ])
        assert [label for label, _ in rows[:2]] == [
            "1  shared@example.com", "2  shared@example.com  \u25cb cloud"]

    @pytest.mark.parametrize("wired, recorded", [
        (False, False), (True, False), (False, True), (True, True)])
    def test_the_clear_row_follows_the_record_or_the_wiring(
            self, host, tmp_path, wired, recorded):
        from claude_swap.paths import get_global_config_path

        sw = _sw(tmp_path)
        get_global_config_path().write_text(json.dumps(
            {"_cswapPinWiredKeys": ["HTTPS_PROXY"]} if wired else {}))
        if recorded:
            _write_record(sw.backup_dir, "one@example.com", "")
        ids = [aid for _, aid in pin_proxy.menu_rows(sw, [_acc("1")])]
        assert ids == ["pin:1"] + (["pin:clear"] if wired or recorded else [])


class TestACloudMenuAction:
    NOTE = ("  Reconnect open Remote Control sessions to move them "
            "(/rc \u2192 Disconnect \u2192 /rc).")

    def _wire(self, monkeypatch, *, ok=True, sessions=()):
        seen = []

        def set_pin(sw, email, org, num=None):
            seen.append((email, org, num))
            return ok, "verdict"

        def live():
            if isinstance(sessions, Exception):
                raise sessions
            return list(sessions)

        monkeypatch.setattr(pin_proxy, "set_pin", set_pin)
        monkeypatch.setattr(pin_proxy, "live_remote_control_sessions", live)
        return seen

    @pytest.mark.parametrize("ok, sessions, message", [
        (True, (), "verdict"),
        (True, ("s",), "verdict" + NOTE),
        (True, OSError("unreadable"), "verdict"),
        (False, ("s",), "verdict"),
    ])
    def test_a_pin_row_sets_that_slot_and_notes_open_sessions(
            self, host, tmp_path, monkeypatch, ok, sessions, message):
        seen = self._wire(monkeypatch, ok=ok, sessions=sessions)
        accounts = [_acc("1"), _acc("2", "two@example.com", org="org-2")]
        label, op = pin_proxy.menu_action(_sw(tmp_path), "pin:2", accounts)
        assert label == "pin cloud \u2192 two@example.com"
        assert seen == [], "the pin ran before op() was called"
        assert op() == (ok, message)
        assert seen == [("two@example.com", "org-2", "2")]

    def test_an_account_that_left_the_list_is_a_notice(
            self, host, tmp_path, monkeypatch):
        seen = self._wire(monkeypatch)
        got = pin_proxy.menu_action(_sw(tmp_path), "pin:7", [_acc("1")])
        assert got == ("Account 7 is no longer in the list, "
                       "so nothing was pinned")
        assert seen == []

    def test_clear_reaches_the_pins_clear_only_when_run(
            self, host, tmp_path, monkeypatch):
        sw = _sw(tmp_path)
        cleared = []
        monkeypatch.setattr(pin_proxy, "clear_pin",
                            lambda s: cleared.append(s) or (True, "Unpinned"))
        label, op = pin_proxy.menu_action(sw, "pin:clear", [])
        assert label == "clear cloud pin"
        assert cleared == []
        assert op() == (True, "Unpinned")
        assert cleared == [sw]


class TestTheWatchViewSwitches:
    def _file(self, sw, raw):
        (sw.backup_dir / "settings.json").write_text(json.dumps(raw))

    def test_dynamic_has_three_in_key_order(self, host, tmp_path):
        sw = _sw(tmp_path)
        self._file(sw, {"autoswitch": {"cacheAware": True}})
        rows = pin_proxy.view_switches(sw, "dynamic")
        assert [row[:4] for row in rows] == [
            ("c", "Cache-aware", "strategy", "cache-aware on"),
            ("d", "Desktop follows", "end", "desktop follows off"),
            ("o", "Connectors follow pin", "end", "connectors follow pin off"),
        ]

    @pytest.mark.parametrize("strategy", ["best", "consume-first"])
    def test_cache_aware_is_only_offered_under_dynamic(
            self, host, tmp_path, strategy):
        rows = pin_proxy.view_switches(_sw(tmp_path), strategy)
        assert [row[0] for row in rows] == ["d", "o"]

    @pytest.mark.parametrize("index, section, name, on, off", [
        (0, "autoswitch", "cacheAware",
         "\u2014 cache-aware on \u2014", "\u2014 cache-aware off \u2014"),
        (1, "pin", "desktopFollows",
         "desktop follows on", "desktop follows off"),
        (2, "pin", "connectorsFollowPin",
         "connectors follow pin on", "connectors follow pin off"),
    ])
    def test_flip_turns_over_what_the_file_holds_now(
            self, host, tmp_path, index, section, name, on, off):
        sw = _sw(tmp_path)
        flip = pin_proxy.view_switches(sw, "dynamic")[index][4]
        # changed after the list was built
        self._file(sw, {section: {name: True}})
        assert flip() == off
        path = sw.backup_dir / "settings.json"
        assert json.loads(path.read_text())[section][name] is False
        assert flip() == on
        assert json.loads(path.read_text())[section][name] is True

    def test_a_corrupt_file_raises_the_notice_and_keeps_its_bytes(
            self, host, tmp_path):
        sw = _sw(tmp_path)
        path = sw.backup_dir / "settings.json"
        flips = [row[4] for row in pin_proxy.view_switches(sw, "dynamic")]
        path.write_text("{not json")
        for flip, name in zip(flips, ("cache-aware", "desktop follows",
                                      "connectors follow pin")):
            with pytest.raises(Exception) as caught:
                flip()
            assert str(caught.value) == (
                f"Could not save {name}: {caught.value.__cause__}")
            assert "not valid JSON" in str(caught.value)
        assert path.read_bytes() == b"{not json"


class TestSetPinRefusesWhatItCannotPin:
    """The refusals are IN set_pin, not at its call sites.

    The TUI's row filter is a courtesy: an open submenu is never rebuilt, so a
    row that was OAuth when drawn can pin an API-key account when selected.
    """

    def test_refuses_an_api_key_account(self, host, tmp_path):
        sw = _sw(tmp_path, kind="api_key")
        ok, msg = pin_proxy.set_pin(sw, "key@example.com", "org")
        assert not ok, msg
        assert "API-key account" in msg, msg

    def test_a_duplicate_email_cannot_bypass_the_api_key_refusal(
            self, host, tmp_path, monkeypatch):
        """The slot is PASSED, not re-derived from the email.

        One address in two slots (cswap's own personal+org pattern) makes
        `resolve_account(email)` raise, and swallowing that skipped
        `_account_kind` entirely, accepting the account the refusal rejects.
        """
        applied = []
        sw = _sw(tmp_path, kind="api_key")

        def _resolve(a):
            raise RuntimeError("multiple accounts match dup@example.com")

        sw.resolve_account = _resolve
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            lambda *a, **k: applied.append(a) or True)
        ok, msg = pin_proxy.set_pin(sw, "dup@example.com", "org", num="2")
        assert not ok, "a duplicate email got past the API-key refusal"
        # "API-key account" alone is in BOTH this refusal and the
        # resolve-failure message, so match the refusal's own words.
        assert "which the cloud pin cannot use" in msg, msg
        assert applied == [], "apply_pin ran for an API-key account"

    def test_an_unreadable_kind_refuses_rather_than_proceeding(
            self, host, tmp_path, monkeypatch):
        applied = []
        sw = _sw(tmp_path)

        def _boom(n):
            raise OSError("sequence.json is unreadable")

        sw._account_kind = _boom
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            lambda *a, **k: applied.append(a) or True)
        ok, msg = pin_proxy.set_pin(sw, "who@example.com", "org", num="2")
        assert not ok, "pinned an account whose kind could not be read"
        assert "will not guess" in msg, msg
        assert applied == [], "apply_pin ran without knowing the kind"

    def test_pin_run_goes_through_set_pin_and_never_apply_pin(self):
        """The verdict has ONE implementation: the CLI arm delegates to
        `set_pin`, exactly as the TUI does, and does not re-derive it."""
        import ast
        import inspect
        import textwrap

        run = ast.parse(textwrap.dedent(inspect.getsource(pin_proxy.pin_run)))
        called = {n.func.id for n in ast.walk(run)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        attrs = {n.func.attr for n in ast.walk(run)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        assert "set_pin" in called, sorted(called)
        assert "apply_pin" not in called | attrs, (
            "pin_run calls apply_pin directly: the verdict is back in two places")


class TestTheRollbackVerdictIsNotFooledByShape:
    """The seam's reader and the package's writer must agree on shape.

    The host's reader returned the org uuid raw (None when the key is absent)
    while `save_pin` always writes `org_uuid or ""`, so a SUCCESSFUL rollback
    of a record with no org key compared unequal and reported itself a failure.
    """

    def test_a_record_with_no_org_key_rolls_back_cleanly(self, host, tmp_path,
                                                         monkeypatch):
        sw = _sw(tmp_path)
        # No org key at all: what an older writer or a hand-edit leaves.
        (sw.backup_dir / "settings.json").write_text(
            json.dumps({"remoteControl": {"pinnedEmail": "old@e.com"}}))
        n = [0]

        def apply_pin(switcher, email=None, org_uuid=None, identity=None,
                      everywhere=False):
            n[0] += 1
            _write_record(switcher.backup_dir, email, org_uuid)
            if n[0] == 1:                      # the set writes, then the proxy dies
                raise RuntimeError("pin-proxy")
            return True                        # the rollback lands

        monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)
        ok, msg = pin_proxy.set_pin(sw, "new@e.com", "org", num="2")

        assert not ok
        assert _record(sw.backup_dir)[0] == "old@e.com", "the rollback failed"
        assert "may still name" not in msg, (
            "a successful rollback was reported as a failure: the reader and "
            f"the writer disagree on shape: {msg}")
        assert "the previous pin is unchanged" in msg, msg

    def test_a_rollback_that_does_not_land_says_so(self, host, tmp_path,
                                                   monkeypatch):
        """The verdict comes from re-reading the file, not from having made
        the call: mutating `_restore_pin`'s last line to `return True` claims
        the old pin survived while the record still names the new one."""
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "old@e.com", "org")
        n = [0]

        def apply_pin(switcher, email=None, org_uuid=None, identity=None,
                      everywhere=False):
            n[0] += 1
            if n[0] == 1:
                _write_record(switcher.backup_dir, email, org_uuid)
                raise RuntimeError("proxy exploded")
            raise RuntimeError("rollback could not reach the proxy either")

        monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)
        ok, msg = pin_proxy.set_pin(sw, "new@e.com", "org", num="2")

        assert not ok
        assert _record(sw.backup_dir)[0] == "new@e.com", (
            "fixture invalid: the rollback attempt actually wrote the file")
        assert "the previous pin is unchanged" not in msg, msg
        assert "may still name new@e.com" in msg, msg

    def test_the_failure_message_is_scrubbed_through_the_hosts_safe(
            self, host, tmp_path, monkeypatch):
        """Userinfo in a proxy URL must not reach the screen."""
        sw = _sw(tmp_path)
        monkeypatch.setattr(pin_proxy, "apply_pin", _apply_recording(
            sw, raises=RuntimeError("GET http://svc:s3cr3t@127.0.0.1:9901/x failed")))
        ok, msg = pin_proxy.set_pin(sw, "new@e.com", "org", num="2")
        assert not ok and msg.startswith("Could not pin the cloud account: "), msg
        assert "s3cr3t" not in msg and "***@127.0.0.1" in msg, msg


class TestConfigAlreadyNames:
    """`_config_already_names` reads `emailAddress` with the same casefold.

    It is on the SET path, and its raise is swallowed by `_restore_pin`'s
    blanket `except`, which is the harm: `_restore_pin` returns False and the
    rollback tail sends the user to check a record the code just cleared.
    """

    def _config(self, oauth):
        cfg = pin_proxy.require("paths").get_global_config_path()
        cfg.write_text(json.dumps({"oauthAccount": oauth}))

    def test_neither_side_of_the_compare_raises(self, host):
        for bad in (42, ["a@example.com"], {"x": 1}, True):
            self._config({"emailAddress": bad, "organizationUuid": ""})
            assert pin_proxy._config_already_names(
                {"emailAddress": "me@example.com", "organizationUuid": ""}) is False, (
                f"config emailAddress={bad!r} raised in the rollback verdict")
            self._config({"emailAddress": "me@example.com", "organizationUuid": ""})
            assert pin_proxy._config_already_names(
                {"emailAddress": bad, "organizationUuid": ""}) is False, (
                f"identity emailAddress={bad!r} raised")

    def test_the_accountuuid_decides_before_the_blanked_composite(self, host):
        """`identity_for_config` returns a stored config VERBATIM, so the
        identity can carry a non-string address; the composite then blanks and
        declines about a config carrying that identity byte for byte."""
        self._config({"emailAddress": 42, "accountUuid": "UUID-9",
                      "organizationUuid": "org-A"})
        assert pin_proxy._config_already_names(
            {"emailAddress": 42, "accountUuid": "UUID-9",
             "organizationUuid": "org-A"}) is True

    @pytest.mark.parametrize("oauth", [
        {"emailAddress": "cloud@example.com", "accountUuid": "",
         "organizationUuid": ""},
        {"emailAddress": "cloud@example.com", "organizationUuid": ""},
    ])
    def test_a_config_with_no_accountuuid_falls_back_to_the_composite(
            self, host, oauth):
        """The strong key decides only when the CONFIG has one too: `cswap add
        --token` writes a stored config with a blank `accountUuid`."""
        self._config(oauth)
        assert pin_proxy._config_already_names(
            {"emailAddress": "cloud@example.com", "organizationUuid": "",
             "accountUuid": "acct-U"}) is True

    def test_an_identity_with_no_uuid_lets_the_composite_decide(self, host):
        self._config({"emailAddress": "cloud@example.com",
                      "accountUuid": "UUID-LIVE", "organizationUuid": "org-A"})
        assert pin_proxy._config_already_names(
            {"emailAddress": "cloud@example.com",
             "organizationUuid": "org-A"}) is True

    def test_control_a_different_accountuuid_is_still_refused(self, host):
        """Without this, `return True` whenever a uuid is present kills no test."""
        self._config({"emailAddress": "me@example.com",
                      "accountUuid": "UUID-OTHER"})
        assert pin_proxy._config_already_names(
            {"emailAddress": "me@example.com", "accountUuid": "UUID-9"}) is False

    def test_control_a_matching_pair_still_answers_true(self, host):
        """Without this, a constant False satisfies every case above."""
        self._config({"emailAddress": "Me@Example.com",
                      "organizationUuid": "org-A"})
        assert pin_proxy._config_already_names(
            {"emailAddress": "me@example.com", "organizationUuid": "org-A"}) is True

    def test_a_blank_identity_address_cannot_exempt(self, host):
        """Two unreadable addresses are not a match. A NON-BLANK org on both
        sides, so a guard written on the org cannot satisfy this."""
        self._config({"emailAddress": 42, "organizationUuid": "org-A"})
        assert pin_proxy._config_already_names(
            {"emailAddress": 42, "organizationUuid": "org-A"}) is False


class TestASetThatFailsIsNotReportedAsSuccess:
    """`cswap pin NUM` must not report a pin that is not in effect.

    apply_pin writes the record BEFORE it starts the proxy, so both failures
    leave a pin that `cswap pin` and the TUI badge would report as live while
    nothing serves it.
    """

    def test_a_raising_apply_pin_is_not_a_traceback(self, host, tmp_path,
                                                    monkeypatch, capsys):
        sw = _sw(tmp_path)
        monkeypatch.setattr(pin_proxy, "apply_pin", _apply_recording(
            sw, raises=FileExistsError("pin-proxy")))
        rc = pin_proxy.pin_run(sw, "2")
        out = capsys.readouterr().out
        assert "Pinned" not in out, "reported a pin that did not happen"
        assert "Could not pin" in out, out
        assert rc == 1

    def test_no_proxy_serving_is_not_unqualified_success(self, host, tmp_path,
                                                         monkeypatch, capsys):
        sw = _sw(tmp_path)
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            _apply_recording(sw, returns=False))
        rc = pin_proxy.pin_run(sw, "2")
        out = capsys.readouterr().out
        assert "nothing is pinned yet" in out, out
        assert "the daemon log says why: <backup>/pin-proxy/daemon.log" in out, out
        assert rc == 1, "a pin nothing serves must not exit 0"

    def test_no_proxy_serving_ROLLS_BACK_the_record(self, host, tmp_path,
                                                    monkeypatch):
        """`started == False` must undo the record, like the raise path does.

        Leaving it made `cswap pin 2` say "nothing is pinned yet" and exit 1
        while `cswap pin` then printed the address and exited 0. The stub
        writes the record for real: one that only returns False cannot show it.
        """
        sw = _sw(tmp_path)
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            _apply_recording(sw, returns=False))
        assert pin_proxy.pin_run(sw, "2") == 1
        assert _record(sw.backup_dir) is None, (
            "the failed pin left a record the badge and `cswap pin` both read "
            "as live")


class TestSetPinNamesTheAccountItIsPinning:
    """`set_pin` handed `apply_pin` the identity of the PREVIOUS pin.

    `identity_for_config(switcher)` with no email resolves what the RECORD
    says, and Python evaluates that argument before `apply_pin` writes it:
    first pin ever gave None (no splice at all), a re-pin A -> B gave A's.
    The stand-in answers exactly that way when it is NOT told the email.
    """

    def _wire(self, host, monkeypatch, tmp_path, record):
        sw = _sw(tmp_path)
        seen = []

        def identity_for_config(switcher, email=None, num=None):
            who = email or (host._pinned_email_now(switcher) or (None,))[0]
            return {"emailAddress": who, "accountUuid": f"UUID-{who}"} if who else None

        host.identity_for_config = identity_for_config
        if record:
            _write_record(sw.backup_dir, *record)
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            _apply_recording(sw, seen=seen))
        return sw, seen

    def test_the_first_pin_ever_still_names_itself(self, host, tmp_path,
                                                   monkeypatch):
        sw, seen = self._wire(host, monkeypatch, tmp_path, None)
        ok, _msg = pin_proxy.set_pin(sw, "a@example.com", "org-A", num="1")
        assert ok
        assert seen[0]["identity"] == {"emailAddress": "a@example.com",
                                       "accountUuid": "UUID-a@example.com"}, (
            "the first pin handed identity=None, so nothing spliced")

    def test_a_re_pin_names_the_new_account_not_the_old(self, host, tmp_path,
                                                        monkeypatch):
        sw, seen = self._wire(host, monkeypatch, tmp_path,
                              ("a@example.com", "org-A"))
        ok, _msg = pin_proxy.set_pin(sw, "b@example.com", "org-B", num="2")
        assert ok
        assert seen[-1]["identity"] == {"emailAddress": "b@example.com",
                                        "accountUuid": "UUID-b@example.com"}, (
            "re-pinning to B wrote A into the config")


class TestARolledBackPinDoesNotLeaveItsNameBehind:
    """A FAILED pin had already rewritten the live config.

    `apply_pin` splices `~/.claude.json` and THEN starts the proxy, so by the
    time it returns False the new account is already named there, and
    `_restore_pin` put the RECORD back and left the config alone.
    """

    def _impl(self, monkeypatch, tmp_path, spliced, *, splice_raises=None):
        sw = _sw(tmp_path)

        def apply_pin(switcher, email=None, org_uuid=None, identity=None,
                      everywhere=False):
            _write_record(switcher.backup_dir, email, org_uuid)
            return True

        def splice(identity):
            spliced.append(identity)
            if splice_raises:
                raise splice_raises
            return True

        monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)
        monkeypatch.setattr(pin_proxy, "splice_config_identity", splice)
        return sw

    def test_the_config_goes_back_to_the_pin_that_is_restored(
            self, host, tmp_path, monkeypatch):
        spliced = []
        sw = self._impl(monkeypatch, tmp_path, spliced)
        host.identity_for_config = lambda s, email=None, num=None: {
            "emailAddress": email, "accountUuid": "OLD-UUID"}

        assert pin_proxy._restore_pin(sw, ("old@example.com", "org-OLD"))
        assert spliced == [{"emailAddress": "old@example.com",
                            "accountUuid": "OLD-UUID"}], (
            "the rollback restored the record and left `~/.claude.json` "
            "naming the account whose pin had just failed")

    def test_a_splice_that_fails_does_not_change_the_verdict(
            self, host, tmp_path, monkeypatch):
        """The verdict is the RECORD re-read. Naming the pin in the config is
        best-effort: a config that cannot be written is a worse pin, not a
        failed one."""
        spliced = []
        sw = self._impl(monkeypatch, tmp_path, spliced,
                        splice_raises=OSError("read-only home"))
        host.identity_for_config = lambda s, email=None, num=None: {
            "emailAddress": "x"}

        assert pin_proxy._restore_pin(sw, ("old@example.com", "org-OLD"))
        assert spliced, "the splice was never reached"


class TestARollbackWithNothingToRestoreStillClearsTheName:
    """The FIRST pin on a machine, failing, was the case with no owner.

    `apply_pin(None, None)` CLEARS the record, and a lookup made afterwards has
    nothing to un-splice against, so it answers the account whose pin just
    failed. `_restore_pin` must ask for the live login BEFORE that call. The
    stand-in answers wrongly once the record is gone, as the host's does.
    """

    def _wire(self, host, monkeypatch, tmp_path, *, live):
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "failed@example.com", "org-F")
        spliced = []

        def apply_pin(switcher, email=None, org_uuid=None, identity=None,
                      everywhere=False):
            _write_record(switcher.backup_dir, email, org_uuid)
            return True

        def live_login(switcher):
            if _record(switcher.backup_dir) is None:
                return {"emailAddress": "failed@example.com"}    # the wrong answer
            return live

        host._live_login_for_config = live_login
        monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)
        monkeypatch.setattr(pin_proxy, "splice_config_identity",
                            lambda identity: spliced.append(identity) or True)
        return sw, spliced

    def test_a_failed_first_pin_hands_the_config_to_the_live_login(
            self, host, tmp_path, monkeypatch):
        serving = {"emailAddress": "serving@example.com", "accountUuid": "UUID-3"}
        sw, spliced = self._wire(host, monkeypatch, tmp_path, live=serving)

        assert pin_proxy._restore_pin(sw, None) is True
        assert spliced == [serving], (
            "the rollback left `~/.claude.json` naming the account whose pin "
            f"just failed: {spliced!r}")

    def test_no_live_login_leaves_the_field_alone(self, host, tmp_path,
                                                  monkeypatch):
        """None is not an erasure: with nothing logged in there is no correct
        owner to write, and a blank one is worse than a stale one."""
        sw, spliced = self._wire(host, monkeypatch, tmp_path, live=None)

        assert pin_proxy._restore_pin(sw, None) is True
        assert spliced == [None]


class TestAFailedFirstPinGivesTheConfigItsNameBack:
    """With no live login to name, the rollback restores what the config said
    before the pin spliced over it. Real `set_pin`, `apply_pin` and splice."""

    CLOUD = {"accountUuid": "uuid-cloud", "emailAddress": "user2@example.com"}
    ME = {"accountUuid": "uuid-me", "emailAddress": "me@example.com"}

    def _set(self, host, tmp_path, monkeypatch, cfg, was):
        cfg.write_text(json.dumps({"oauthAccount": was} if was else {}))
        sw = _sw(tmp_path)
        host.identity_for_config = lambda s, email=None, num=None: self.CLOUD
        monkeypatch.setattr(pin_proxy, "ensure_proxy", lambda s: None)
        ok, msg = pin_proxy.set_pin(sw, "user2@example.com", None, num="2")
        assert not ok and _record(sw.backup_dir) is None, msg
        return json.loads(cfg.read_text()).get("oauthAccount"), msg

    def test_the_prior_name_comes_back(self, host, configs, tmp_path,
                                       monkeypatch):
        named, msg = self._set(host, tmp_path, monkeypatch, configs[0], self.ME)

        assert named == self.ME
        assert "check with" not in msg.lower(), msg

    def test_the_live_login_comes_first(self, host, configs, tmp_path,
                                        monkeypatch):
        live = {"accountUuid": "uuid-live", "emailAddress": "live@example.com"}
        host._live_login_for_config = lambda s: live

        named, _msg = self._set(host, tmp_path, monkeypatch, configs[0], self.ME)

        assert named == live

    def test_with_neither_a_left_name_is_not_a_clean_rollback(
            self, host, configs, tmp_path, monkeypatch):
        named, msg = self._set(host, tmp_path, monkeypatch, configs[0], None)

        assert named == self.CLOUD
        assert "check with" in msg.lower(), msg


class TestTheUnspliceDecidesOnTheAccount:
    """`_restore_pin` grades the un-splice on the ACCOUNT in the file, not the bool.

    Ported from cswap's #210, which faked `_impl`; here the seams are `apply_pin`
    and `splice_config_identity`, and `set_pin` shows the verdict through the
    rollback tail it picks.
    """

    _config = TestConfigAlreadyNames._config

    def test_an_already_correct_config_is_not_a_failed_rollback(
            self, host, tmp_path, monkeypatch):
        """`splice_config_identity` returns False for a SKIPPED write and for a
        config that already names the identity. Only the file separates them."""
        sw = _sw(tmp_path)
        named = {"emailAddress": "user2@example.com",
                 "accountUuid": "uuid-personal", "organizationUuid": ""}
        self._config(named)                       # the config ALREADY names it
        host._live_login_for_config = lambda s: named
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            _apply_recording(sw, returns=False))   # no proxy
        monkeypatch.setattr(pin_proxy, "splice_config_identity", lambda i: False)

        ok, msg = pin_proxy.set_pin(sw, "user2@example.com", None, num="2")

        # PREMISES: the pin did not take and the record IS rolled back.
        assert ok is False
        assert _record(sw.backup_dir) is None
        assert "check with" not in msg.lower(), (
            "DEFECT: the rollback was clean and the command sent the user to "
            f"check a state it could already disprove: {msg}")

    def test_a_rollback_that_skipped_the_splice_must_not_report_success(
            self, host, tmp_path, monkeypatch):
        """`splice_config_identity` SKIPS and returns False on a busy lock.

        Reading only the record announces a clean rollback over a config that
        still names the pin that failed.
        """
        sw = _sw(tmp_path)
        live = {"emailAddress": "live@example.com", "accountUuid": "uuid-1"}
        self._config(live)
        host._live_login_for_config = lambda s: live
        record = _apply_recording(sw, returns=False)

        def pin_then_skip(switcher, email=None, org_uuid=None, identity=None,
                          everywhere=False):
            if email:                             # apply_pin splices BEFORE it fails
                self._config({"emailAddress": email, "accountUuid": "uuid-cloud"})
            return record(switcher, email, org_uuid, identity)

        monkeypatch.setattr(pin_proxy, "apply_pin", pin_then_skip)
        monkeypatch.setattr(pin_proxy, "splice_config_identity", lambda i: False)

        ok, msg = pin_proxy.set_pin(sw, "cloud@example.com", None, num="2")

        # PREMISES: the pin did not take and the record was rolled back.
        assert ok is False
        assert _record(sw.backup_dir) is None
        # `set_pin`'s own prefix legitimately says "nothing is pinned yet"; the
        # ROLLBACK TAIL is what must not claim a clean state.
        assert "check with" in msg.lower(), (
            "DEFECT: the rollback verdict reads only the record, so a skipped "
            f"un-splice is announced as a clean rollback: {msg}")


class TestTheRepairPinsTheIDENTITYToo:
    """`repin_current` is the ONLY re-pin that runs without a person, and it
    was the only one that did not name the pin in the live config: without
    `identity=` the splice returns early, so the repair restored a serving
    daemon while `~/.claude.json` named whichever account was active."""

    def _wire(self, monkeypatch, calls, pin=("pinned@example.com", "org-1")):
        monkeypatch.setattr(pin_proxy, "load_pin", lambda backup: pin)
        monkeypatch.setattr(
            pin_proxy, "apply_pin",
            lambda sw, email, org, identity=None: calls.append(
                {"email": email, "org": org, "identity": identity}) or True)

    def test_the_repair_carries_the_identity(self, host, monkeypatch):
        calls = []
        self._wire(monkeypatch, calls)
        ident = {"accountUuid": "PIN-UUID", "emailAddress": "pinned@example.com"}
        host.identity_for_config = lambda s, **_k: ident

        assert pin_proxy.repin_current(types.SimpleNamespace(backup_dir="/x")) is True
        assert calls, "apply_pin was never reached: the test proves nothing"
        assert calls[0]["identity"] == ident, (
            "the unattended repair re-pinned without naming the pin in "
            "`~/.claude.json`")

    def test_an_unresolvable_identity_still_repairs(self, host, monkeypatch):
        """None is not a reason to refuse: a serving daemon beats a stopped
        one, and `set_pin` takes the same direction."""
        calls = []
        self._wire(monkeypatch, calls)
        host.identity_for_config = lambda s, **_k: None

        assert pin_proxy.repin_current(types.SimpleNamespace(backup_dir="/x")) is True
        assert calls[0]["identity"] is None

    def test_a_lookup_that_raises_does_not_take_the_repair_down(
            self, host, monkeypatch):
        """`repin_current` promises False, never an exception: its callers are
        a menu render and a background watcher."""
        calls = []
        self._wire(monkeypatch, calls)

        def _boom(_s, **_k):
            raise RuntimeError("the backup store is unreadable")

        host.identity_for_config = _boom
        assert pin_proxy.repin_current(types.SimpleNamespace(backup_dir="/x")) is False

    def test_nothing_pinned_is_nothing_to_repair(self, host, monkeypatch):
        calls = []
        self._wire(monkeypatch, calls, pin=None)
        assert pin_proxy.repin_current(types.SimpleNamespace(backup_dir="/x")) is False
        assert calls == []

    @pytest.mark.parametrize("org, slot", [("org-A", "1"), ("org-B", "2")])
    def test_the_org_picks_between_two_slots_at_one_address(
            self, host, monkeypatch, org, slot):
        """One address in two slots (personal + org): the repair hands the
        lookup the SLOT for the composite, never the bare address, which the
        host cannot resolve and answers None for -- so the splice silently did
        nothing on exactly the roster the composite exists for."""
        calls = []
        self._wire(monkeypatch, calls, pin=("shared@example.com", org))
        slots = {("shared@example.com", "org-A"): "1",
                 ("shared@example.com", "org-B"): "2"}
        host._slot_for = lambda s, email, o: slots.get((email, o))
        host.identity_for_config = lambda s, email=None, num=None: (
            {"accountUuid": f"UUID-{num}"} if num else None)

        assert pin_proxy.repin_current(types.SimpleNamespace(backup_dir="/x")) is True
        assert calls[0]["identity"] == {"accountUuid": f"UUID-{slot}"}, calls


class TestANoteMustNotFailTheAction:
    """`cswap pin`'s show and set arms end in advice, after the pin was applied
    and "Pinned..." printed. A raise from a peer on its own release schedule
    turned a SUCCEEDED pin into an error telling the user to run `--clear`."""

    def _wire(self, monkeypatch, sw, *, sessions=(), owners=None, load_raises=False):
        def load_pin(backup):
            if load_raises:
                raise ValueError("settings.json is not valid JSON")
            return _record(backup)

        def live_sessions():
            if isinstance(sessions, Exception):
                raise sessions
            return list(sessions)

        monkeypatch.setattr(pin_proxy, "load_pin", load_pin)
        monkeypatch.setattr(pin_proxy, "apply_pin", _apply_recording(sw))
        monkeypatch.setattr(pin_proxy, "live_remote_control_sessions", live_sessions)
        monkeypatch.setattr(pin_proxy, "observed_bridge_owners",
                            owners or (lambda: {}))

    def test_a_note_that_raises_does_not_fail_a_pin_that_worked(
            self, host, tmp_path, monkeypatch, capsys):
        sw = _sw(tmp_path)
        self._wire(monkeypatch, sw, sessions=RuntimeError(
            "GET http://svc:s3cr3t@127.0.0.1:9901/sessions failed"))
        rc = pin_proxy.pin_run(sw, "2")
        out = capsys.readouterr().out
        assert rc == 0, f"a pin that succeeded returned a failure code: {out}"
        assert "[accent:Pinned] the cloud account (RC/artifacts) to " \
               "Account-2 (user2@example.com)" in out, out
        assert _record(sw.backup_dir) == ("user2@example.com", ""), (
            "the pin is on disk: reporting failure invites --clear")

    def test_open_remote_control_sessions_are_named(self, host, tmp_path,
                                                    monkeypatch, capsys):
        sw = _sw(tmp_path)
        self._wire(monkeypatch, sw, sessions=["a", "b", "c", "d", "e"])
        assert pin_proxy.pin_run(sw, "2") == 0
        assert ("[dim:Remote Control is open on: a, b, c, +2 more. Those stay on "
                "the previous account until you reconnect them "
                "(/rc -> Disconnect this session -> /rc).]"
                ) in capsys.readouterr().out

    def test_a_pin_with_no_open_session_says_new_sessions_pick_it_up(
            self, host, tmp_path, monkeypatch, capsys):
        sw = _sw(tmp_path)
        self._wire(monkeypatch, sw)
        assert pin_proxy.pin_run(sw, "2") == 0
        assert "[dim:New sessions pick this up.]" in capsys.readouterr().out

    def test_an_unreadable_pin_file_is_no_pin_not_a_broken_package(
            self, host, tmp_path, monkeypatch, capsys):
        """The read-only arm. The TUI badge answers None in this exact state."""
        sw = _sw(tmp_path)
        self._wire(monkeypatch, sw, load_raises=True)
        rc = pin_proxy.pin_run(sw, None)
        assert rc == 0, "a malformed pin file made a read-only command fail"
        assert "[dim:No cloud account pinned]" in capsys.readouterr().out

    def test_a_reader_that_raises_still_reports(self, host, tmp_path,
                                                monkeypatch, capsys):
        """The exact shape that once turned a working pin into `Error: ... not
        usable`: the bridge reader is a peer feature on its own release
        schedule, and losing its line must not lose the command."""
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "pinned@example.com", "org-1")

        def _boom():
            raise AttributeError("no observed_bridge_owners in this release")

        self._wire(monkeypatch, sw, owners=_boom)
        rc = pin_proxy.pin_run(sw, None)
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "Cloud account (RC/artifacts): pinned@example.com" in out, out


class TestTheStatusLineNamesABridgeThePinDoesNotOwn:
    """REPORTING THE PIN IS NOT REPORTING THE STATE.

    `Cloud account (RC/artifacts): ...` prints what this code WROTE. Measured
    with three accounts at once: 13 live bridges, none on the pinned org, and
    the line said "pinned" throughout, until the server answered
    `API Error: 500` on a reattach. The comparison is against the LITERAL
    config identity, which is what Claude Code compares a recorded owner to.
    `login` is the account the config file names; `live` is what the host
    answers for the live login, the same account unless given.
    """

    def _show(self, tmp_path, monkeypatch, capsys, *, owners, login, roster=None,
              live=None):
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "pinned@example.com", "org-pin")
        _name_in_config(login)
        sw._get_current_account = lambda: live or login
        if roster:
            sw.current_account_number = lambda: "2"
            sw._get_sequence_data_migrated = lambda: {"accounts": {"2": roster}}
        monkeypatch.setattr(pin_proxy, "load_pin", lambda b: _record(b))
        monkeypatch.setattr(pin_proxy, "observed_bridge_owners", lambda: owners)
        assert pin_proxy.pin_run(sw, None) == 0
        return capsys.readouterr().out

    def test_the_status_line_names_a_bridge_the_pin_does_not_own(
            self, host, tmp_path, monkeypatch, capsys):
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-2"},
                         login=("pinned@example.com", "org-pin"))
        assert "Cloud account (RC/artifacts): pinned@example.com" in out, out
        assert "[warn:the live Remote Control bridges do not belong to it: " \
               "1 other organization(s) — org-2." in out, out

    def test_the_status_line_stays_quiet_when_the_bridges_agree(
            self, host, tmp_path, monkeypatch, capsys):
        """THE CONTROL: without it, "warns on a mismatch" also passes on a
        version that warns unconditionally. Asserted on the warning's own
        words, since with nothing to disagree with it would render "0 other
        organization(s)" and carry no org id at all."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-pin"},
                         login=("pinned@example.com", "org-pin"))
        assert "Cloud account (RC/artifacts): pinned@example.com" in out, out
        assert "do not belong to it" not in out, out

    def test_a_carried_pointer_is_not_reported_as_foreign_ownership(
            self, host, tmp_path, monkeypatch, capsys):
        """`bridgeOwnerAccountUuid` HAS TWO WRITERS THAT MEAN OPPOSITE THINGS:
        Claude Code writes the true owner, and the live carry writes the
        account now signed in so CC REATTACHES instead of minting. CC compares
        the pointer to the LOGIN, never to the pin, so a recorded owner that
        agrees with the login while the pin differs is nothing to warn about."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-login"},
                         login=("login@example.com", "org-login"))
        assert "do not belong to it" not in out, out

    def test_a_pointer_that_disagrees_with_the_LOGIN_is_still_reported(
            self, host, tmp_path, monkeypatch, capsys):
        """CONTROL for the case above: a bridge whose owner differs from the
        LOGIN is one CC mints over, and the session loses its history."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-stranger"},
                         login=("login@example.com", "org-login"))
        assert "do not belong to it" in out, out

    ROSTER = {"email": "login@example.com", "organizationUuid": "org-login"}

    def test_the_pin_phase_does_not_manufacture_a_disagreement(
            self, host, tmp_path, monkeypatch, capsys):
        """`oauthAccount` swings between the pin and the active login, so a
        sentence decided by its phase is decided by WHEN the command ran. In
        the PIN phase, bridges owned by the roster's ACTIVE slot (the steady
        state under a working carry) are not a disagreement."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-login"},
                         login=("pinned@example.com", "org-pin"),
                         roster=self.ROSTER)
        assert "do not belong to it" not in out, out

    def test_CONTROL_a_stranger_org_still_warns_in_that_same_phase(
            self, host, tmp_path, monkeypatch, capsys):
        """The measured incident: bridges on an org that is NEITHER the pin nor
        the active login. Widening past this point would make the row unable
        to fail."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-stranger"},
                         login=("pinned@example.com", "org-pin"),
                         roster=self.ROSTER)
        assert "do not belong to it" in out, out

    def test_an_unrecorded_owner_is_unknown_not_a_disagreement(
            self, host, tmp_path, monkeypatch, capsys):
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": None},
                         login=("login@example.com", "org-login"))
        assert "do not belong to it" not in out, out

    def test_a_config_naming_the_pin_is_read_whoever_is_logged_in(
            self, host, tmp_path, monkeypatch, capsys):
        """Under a pin the config names the pinned account while another
        login is live. Claude Code compares the pointer with the config."""
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-pin"},
                         login=("pinned@example.com", "org-pin"),
                         live=("login@example.com", "org-login"))
        assert "do not belong to it" not in out, out

    def test_CONTROL_a_third_organization_still_warns_there(
            self, host, tmp_path, monkeypatch, capsys):
        out = self._show(tmp_path, monkeypatch, capsys,
                         owners={"cse_a": "org-stranger"},
                         login=("pinned@example.com", "org-pin"),
                         live=("login@example.com", "org-login"))
        assert "1 other organization(s) — org-stranger." in out, out

    @pytest.mark.parametrize("named", [
        None, "text", ["list"], {}, {"emailAddress": "a@example.com"},
        {"organizationUuid": ""}, {"organizationUuid": ["org-pin"]}])
    def test_a_config_with_no_organization_is_quiet(
            self, host, tmp_path, monkeypatch, capsys, named):
        sw = _sw(tmp_path)
        _write_record(sw.backup_dir, "pinned@example.com", "org-pin")
        pin_proxy.require("paths").get_global_config_path().write_text(
            json.dumps({"oauthAccount": named}))
        monkeypatch.setattr(pin_proxy, "load_pin", lambda b: _record(b))
        monkeypatch.setattr(pin_proxy, "observed_bridge_owners",
                            lambda: {"cse_a": "org-stranger"})
        assert pin_proxy.pin_run(sw, None) == 0
        out = capsys.readouterr().out
        assert "Cloud account (RC/artifacts): pinned@example.com" in out, out
        assert "do not belong to it" not in out, out


# -- the parser, and the verbs `command` runs ---------------------------------


def _args(*argv):
    return pin_proxy.command_args(list(argv), prog="cswap pin")


def _writable(tmp_path):
    """A switcher with cswap's JSON writer, and the pin's state directory."""
    backup = tmp_path / "backup"
    (backup / "pin-proxy").mkdir(parents=True)
    return types.SimpleNamespace(
        backup_dir=backup,
        _write_json=lambda p, d: p.write_text(json.dumps(d), encoding="utf-8"))


def _switches(sw):
    """The settings.json the two follow switches live in, parsed."""
    return json.loads((sw.backup_dir / "settings.json").read_text())


SWITCH_FLAGS = [
    ("desktop", "pin.desktopFollows", "Desktop follows"),
    ("connectors", "pin.connectorsFollowPin", "Connectors follow pin"),
]

#: argv, and the one field of the Namespace it sets.
ONE_OF = [
    (["2"], "account", "2"),
    (["--clear"], "clear", True),
    (["--heal"], "heal", True),
    (["--get_port"], "get_port", True),
    (["--get_certdir"], "get_certdir", True),
    (["--set_port", "5"], "set_port", 5),
    (["--ensure"], "ensure", True),
    (["--state"], "state", True),
    (["--print-shell-prefix-path"], "print_shell_prefix_path", True),
    (["--desktop", "on"], "desktop", "on"),
    (["--connectors", "on"], "connectors", "on"),
]


class TestCommandArgs:
    def test_every_pair_of_verbs_is_refused(self):
        for (a, *_), (b, *_) in itertools.combinations(ONE_OF, 2):
            with pytest.raises(SystemExit) as exc:
                _args(*a, *b)
            assert exc.value.code == 2, a + b

    @pytest.mark.parametrize("argv, field, value", ONE_OF)
    def test_each_one_alone_parses_with_and_without_debug(
            self, argv, field, value):
        for debug in ([], ["--debug"]):
            args = _args(*argv, *debug)
            assert getattr(args, field) == value
            assert args.debug is bool(debug)

    @pytest.mark.parametrize("flag", [f[0] for f in SWITCH_FLAGS])
    def test_a_switch_takes_on_or_off_and_nothing_else(self, flag):
        for value in ("on", "off"):
            assert getattr(_args(f"--{flag}", value), flag) == value
        with pytest.raises(SystemExit) as exc:
            _args(f"--{flag}", "maybe")
        assert exc.value.code == 2

    @pytest.mark.parametrize("argv", [["--everywhere"],
                                      ["--heal", "--everywhere"]])
    def test_everywhere_without_clear_is_a_usage_error(self, argv, capsys):
        with pytest.raises(SystemExit) as exc:
            _args(*argv)
        assert exc.value.code == 2
        assert "--everywhere only applies to --clear" in capsys.readouterr().err

    def test_an_abbreviated_clear_is_a_clear(self):
        assert _args("--cl").clear is True
        assert _args("--clear", "--everywhere").everywhere is True

    def test_the_help_names_the_given_prog_every_flag_and_the_examples(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        with pytest.raises(SystemExit) as exc:
            pin_proxy.command_args(["-h"], prog="some-host pin")
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert out.startswith("usage: some-host pin ["), out
        for argv, field, _ in ONE_OF[1:]:
            assert argv[0] in out, argv
        for flag in ("--everywhere", "--debug", "NUM|EMAIL"):
            assert flag in out, flag
        assert "\nExamples:\n  cswap pin 2 " in out, out
        assert "script if missing and print its absolute path" in out, out

    def test_the_script_flags_are_the_parsers_and_cover_its_queries(
            self, capsys):
        with pytest.raises(SystemExit):
            _args("-h")
        flags = set(re.findall(r"--[a-z][a-z_-]*", capsys.readouterr().out))
        assert pin_proxy.SCRIPT_FLAGS <= flags
        queries = {f for f in flags if f.startswith(("--get_", "--print-"))}
        assert len(queries) >= 3, queries
        # `--ensure` and `--get_certdir` are on the host's own list.
        assert queries <= pin_proxy.SCRIPT_FLAGS | {"--ensure", "--get_certdir"}


class TestCommandRunsTheVerbs:
    @pytest.mark.parametrize("argv, on", [
        (["--clear"], ["clear"]),
        (["--cl"], ["clear"]),
        (["--clear", "--everywhere"], ["clear", "everywhere"]),
        (["--heal"], ["heal_only"]),
        (["--ensure"], ["ensure"]),
        (["--state"], ["state"]),
        (["--get_certdir"], ["get_certdir"]),
    ])
    def test_a_verb_that_must_work_without_the_package_goes_to_the_host(
            self, host, argv, on):
        seen = []
        host.run = lambda *a, **k: seen.append((a, k)) or 7
        sw = object()
        assert pin_proxy.command(sw, _args(*argv)) == 7
        kw = dict.fromkeys(("clear", "everywhere", "heal_only", "get_certdir",
                            "ensure", "state"), False)
        kw.update(dict.fromkeys(on, True))
        assert seen == [((sw, None), kw)]

    @pytest.mark.parametrize("argv", [
        [], ["2"], ["--get_port"], ["--set_port", "5"], ["--desktop", "on"],
        ["--connectors", "on"], ["--print-shell-prefix-path"]])
    def test_a_moved_verb_never_reaches_the_hosts_run(
            self, host, tmp_path, monkeypatch, argv):
        """The `host` fixture's `run` records a call and fails the case."""
        monkeypatch.setattr(pin_proxy, "pin_run", lambda sw, account: 0)
        monkeypatch.setattr(pin_proxy, "shell_prefix_main", lambda: 0)
        rc = pin_proxy.command(_writable(tmp_path), _args(*argv))
        assert rc == (1 if argv == ["--get_port"] else 0)

    def test_get_port_answers_only_a_serving_pin(self, host, tmp_path, capsys):
        sw = _writable(tmp_path)
        record = sw.backup_dir / "pin-proxy" / "proxy.json"
        with socket.socket() as dead:
            dead.bind(("127.0.0.1", 0))
            dead_port = dead.getsockname()[1]
        record.write_text(json.dumps({"port": dead_port, "pid": 999}))
        assert pin_proxy.command(sw, _args("--get_port")) == 1
        assert capsys.readouterr() == ("", "")
        with socket.socket() as lsn:
            lsn.bind(("127.0.0.1", 0))
            lsn.listen(4)
            port = lsn.getsockname()[1]
            record.write_text(json.dumps({"port": port, "pid": 999}))
            assert pin_proxy.command(sw, _args("--get_port")) == 0
        assert capsys.readouterr().out == f"{port}\n"

    @pytest.mark.parametrize("text", [None, "{not json", "[]", "{}",
                                      '{"port": "x"}', '{"port": 0}',
                                      '{"port": 70000}'])
    def test_no_usable_record_is_no_served_port(
            self, tmp_path, monkeypatch, text):
        monkeypatch.setattr(pin_proxy, "_port_answers", lambda *a: True)
        sw = _writable(tmp_path)
        if text is not None:
            (sw.backup_dir / "pin-proxy" / "proxy.json").write_text(text)
        assert pin_proxy.serving_port(sw) is None

    def test_serving_port_probes_through_port_answers(
            self, tmp_path, monkeypatch):
        """One probe, with the caller's budget: `_port_answers` has a shorter
        default of its own, which a slow but live daemon would miss."""
        sw = _writable(tmp_path)
        (sw.backup_dir / "pin-proxy" / "proxy.json").write_text(
            json.dumps({"port": 41234}))
        seen = []
        monkeypatch.setattr(
            pin_proxy, "_port_answers",
            lambda port, timeout=None: seen.append((port, timeout)) or True)
        assert pin_proxy.serving_port(sw, connect_timeout=0.25) == 41234
        assert pin_proxy.serving_port(sw) == 41234
        assert seen == [(41234, 0.25), (41234, 2.0)]

    def test_set_port_persists_keeps_the_rest_and_zero_clears(
            self, host, tmp_path):
        sw = _writable(tmp_path)
        certdir = sw.backup_dir / "pin-proxy"
        path = certdir / "settings.json"
        path.write_text(json.dumps({"somethingElse": "keep me"}))
        assert pin_proxy.command(sw, _args("--set_port", "43333")) == 0
        assert json.loads(path.read_text()) == {
            "somethingElse": "keep me", "port": 43333}
        assert pin_proxy.configured_port(certdir) == 43333
        assert pin_proxy.command(sw, _args("--set_port", "0")) == 0
        assert json.loads(path.read_text()) == {"somethingElse": "keep me"}
        assert pin_proxy.configured_port(certdir) is None

    @pytest.mark.parametrize("old", ["{not json", "[1]"])
    def test_set_port_starts_clean_over_a_garbage_file(
            self, host, tmp_path, old):
        sw = _writable(tmp_path)
        path = sw.backup_dir / "pin-proxy" / "settings.json"
        path.write_text(old)
        assert pin_proxy.command(sw, _args("--set_port", "5")) == 0
        assert json.loads(path.read_text()) == {"port": 5}

    @pytest.mark.parametrize("bad", ["70000", "-1"])
    def test_set_port_refuses_a_number_that_is_not_a_port(
            self, host, tmp_path, capsys, bad):
        sw = _writable(tmp_path)
        assert pin_proxy.command(sw, _args("--set_port", bad)) == 1
        assert capsys.readouterr().err == f"[error:Not a port: {bad}]\n"
        assert not (sw.backup_dir / "pin-proxy" / "settings.json").exists()

    def test_set_port_reports_a_write_that_failed_scrubbed(
            self, host, tmp_path, capsys):
        sw = _writable(tmp_path)

        def _boom(path, data):
            raise OSError("via http://u:secret@h")

        sw._write_json = _boom
        assert pin_proxy.command(sw, _args("--set_port", "5")) == 1
        assert capsys.readouterr().err == (
            "[error:Could not save the port: via http://***@h]\n")

    @pytest.mark.parametrize("rc, printed", [(0, "/x/shell-prefix\n"), (1, "")])
    def test_print_shell_prefix_path_is_the_packages_entry(
            self, monkeypatch, capsys, rc, printed):
        def entry():
            print(printed, end="")
            return rc

        monkeypatch.setattr(pin_proxy, "shell_prefix_main", entry)
        assert pin_proxy.command(
            object(), _args("--print-shell-prefix-path")) == rc
        assert capsys.readouterr().out == printed

    @pytest.mark.parametrize("flag, key, label", SWITCH_FLAGS)
    def test_a_switch_writes_its_key_and_prints_the_new_state(
            self, host, tmp_path, capsys, flag, key, label):
        sw = _writable(tmp_path)
        section, name = key.split(".")
        for value in ("on", "off"):
            assert pin_proxy.command(sw, _args(f"--{flag}", value)) == 0
            assert capsys.readouterr().out == f"{label}: {value}\n"
            assert _switches(sw) == {
                "schemaVersion": 1, section: {name: value == "on"}}

    @pytest.mark.parametrize("flag, key, label", SWITCH_FLAGS)
    def test_a_switch_reports_an_unwritable_settings_file(
            self, host, tmp_path, monkeypatch, capsys, flag, key, label):
        def _read_only(*a):
            raise OSError("read-only file system")

        monkeypatch.setattr(
            pin_proxy.require("settings"), "atomic_write_json", _read_only)
        assert pin_proxy.command(
            _writable(tmp_path), _args(f"--{flag}", "off")) == 1
        assert capsys.readouterr() == ("", (
            f"[error:Could not save {label.lower()}: read-only file system]\n"))

    @pytest.mark.parametrize("flag, key, label", SWITCH_FLAGS)
    def test_a_switch_leaves_a_corrupt_settings_file_as_it_is(
            self, host, tmp_path, capsys, flag, key, label):
        sw = _writable(tmp_path)
        path = sw.backup_dir / "settings.json"
        path.write_text("{not json")
        assert pin_proxy.command(sw, _args(f"--{flag}", "on")) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith(f"[error:Could not save {label.lower()}: "), err
        assert "not valid JSON" in err
        assert path.read_bytes() == b"{not json"

    def test_the_bare_show_also_says_whether_each_switch_follows(
            self, host, tmp_path, monkeypatch, capsys):
        def _pin_run(sw, account):
            print("Pinned: 1 (a@b.c)")
            return 7

        monkeypatch.setattr(pin_proxy, "pin_run", _pin_run)
        sw = _writable(tmp_path)
        assert pin_proxy.command(sw, _args()) == 7
        assert capsys.readouterr().out.splitlines() == [
            "Pinned: 1 (a@b.c)", "Desktop follows: off",
            "Connectors follow pin: off"]
        (sw.backup_dir / "settings.json").write_text(json.dumps(
            {"pin": dict.fromkeys(
                (key.split(".")[1] for _, key, _ in SWITCH_FLAGS), True)}))
        assert pin_proxy.command(sw, _args()) == 7
        assert capsys.readouterr().out.splitlines() == [
            "Pinned: 1 (a@b.c)", "Desktop follows: on",
            "Connectors follow pin: on"]
        assert pin_proxy.command(sw, _args("2")) == 7
        assert capsys.readouterr().out == "Pinned: 1 (a@b.c)\n"


@pytest.fixture
def configs(tmp_path, monkeypatch):
    """The session and default configs, BOTH getters on scratch paths."""
    paths = pin_proxy.require("paths")
    session = tmp_path / "session" / ".claude.json"
    default = tmp_path / "home" / ".claude.json"
    for cfg in (session, default):
        cfg.parent.mkdir()
        cfg.write_text("{}")
    monkeypatch.setattr(paths, "get_global_config_path", lambda: session)
    monkeypatch.setattr(paths, "get_default_global_config_path", lambda: default)
    return session, default


def _held(cfg):
    return pin_proxy.require("claude_locks").proper_lockfile(
        cfg.parent / (cfg.name + ".lock"), timeout=5)


def _raise(exc):
    def _call(*a, **k):
        raise exc
    return _call


def _routed(env, port, ca_path):
    return {**env, "HTTPS_PROXY": f"http://127.0.0.1:{port}", "CA": str(ca_path)}


@pytest.fixture
def unwired(monkeypatch):
    seen = []
    monkeypatch.setattr(pin_proxy, "unwire_if_dead", seen.append)
    return seen


class TestALaunchIsRoutedThroughThePin:
    def _serving(self, tmp_path, monkeypatch, wire_env=_routed):
        ca = tmp_path / "ca.pem"
        monkeypatch.setattr(pin_proxy, "ensure_proxy", lambda sw: (41234, ca))
        monkeypatch.setattr(pin_proxy, "wire_env", wire_env)
        return ca

    def test_a_serving_pin_gives_back_what_wire_env_made(
            self, host, configs, unwired, tmp_path, monkeypatch):
        ca = self._serving(tmp_path, monkeypatch)
        env = {"A": "1"}
        assert pin_proxy.launch_env(_sw(tmp_path), env) == {
            "A": "1", "HTTPS_PROXY": "http://127.0.0.1:41234", "CA": str(ca)}
        assert env == {"A": "1"}
        assert unwired == []

    def test_a_wire_env_that_writes_its_argument_and_raises_stays_outside(
            self, host, configs, unwired, tmp_path, monkeypatch):
        def half_wired(env, port, ca_path):
            env["HTTPS_PROXY"] = "http://127.0.0.1:1"
            raise RuntimeError("half wired")

        self._serving(tmp_path, monkeypatch, half_wired)
        env = {"A": "1"}
        assert pin_proxy.launch_env(_sw(tmp_path), env) == {"A": "1"}
        assert env == {"A": "1"}

    @pytest.mark.parametrize("held", [False, True])
    @pytest.mark.parametrize("failure", [
        "no pin", "ensure_proxy raises", "wire_env raises"])
    def test_no_proxy_unwires_once_and_only_under_free_locks(
            self, host, configs, unwired, tmp_path, monkeypatch, failure, held):
        monkeypatch.setattr(pin_proxy, "_LAUNCH_LOCK_BUDGET_S", 0.1)
        self._serving(tmp_path, monkeypatch,
                      _raise(RuntimeError("boom"))
                      if failure == "wire_env raises" else _routed)
        if failure == "no pin":
            monkeypatch.setattr(pin_proxy, "ensure_proxy", lambda sw: None)
        elif failure == "ensure_proxy raises":
            monkeypatch.setattr(
                pin_proxy, "ensure_proxy", _raise(RuntimeError("boom")))
        sw = _sw(tmp_path)
        env = {"A": "1"}
        with _held(configs[0]) if held else contextlib.nullcontext():
            assert pin_proxy.launch_env(sw, env) == {"A": "1"}
        assert env == {"A": "1"}
        assert unwired == ([] if held else [sw.backup_dir / "pin-proxy"])

    def test_an_unwire_that_raises_still_returns_the_env(
            self, host, configs, tmp_path, monkeypatch):
        calls = []

        def boom(certdir):
            calls.append(certdir)
            raise RuntimeError("unwire boom")

        monkeypatch.setattr(pin_proxy, "ensure_proxy", lambda sw: None)
        monkeypatch.setattr(pin_proxy, "unwire_if_dead", boom)
        assert pin_proxy.launch_env(_sw(tmp_path), {"A": "1"}) == {"A": "1"}
        assert len(calls) == 1

    def test_a_switcher_without_a_backup_dir_still_returns_the_env(
            self, host, configs, unwired):
        assert pin_proxy.launch_env(object(), {"A": "1"}) == {"A": "1"}
        assert unwired == []

    def test_a_held_lock_costs_a_launch_the_half_second_budget(
            self, host, configs, unwired, tmp_path, monkeypatch):
        # The budget unpatched, and the module's default above the bar: the bar
        # catches a wait past 2 s, the assert below holds the value.
        assert pin_proxy._LAUNCH_LOCK_BUDGET_S == 0.5
        monkeypatch.setattr(
            pin_proxy.require("claude_locks"), "DEFAULT_TIMEOUT_S", 4.0)
        monkeypatch.setattr(pin_proxy, "ensure_proxy", lambda sw: None)
        sw = _sw(tmp_path)
        with _held(configs[0]):
            start = time.monotonic()
            assert pin_proxy.launch_env(sw, {"A": "1"}) == {"A": "1"}
            assert 0.5 <= time.monotonic() - start < 2.0
        assert unwired == []


class TestTheLaunchLockProbe:
    """The real probe against a real lock."""

    def test_a_held_lock_is_false_within_the_budget(self, configs, monkeypatch):
        # Above the bar below, so a probe that drops its budget and waits the
        # module's default fails here.
        monkeypatch.setattr(
            pin_proxy.require("claude_locks"), "DEFAULT_TIMEOUT_S", 4.0)
        with _held(configs[0]):
            start = time.monotonic()
            assert pin_proxy._config_locks_are_free(0.1) is False
            assert 0.1 <= time.monotonic() - start <= 2.0
        assert pin_proxy._config_locks_are_free(1.0) is True

    def test_a_held_default_config_counts_while_the_session_one_is_free(
            self, configs):
        assert pin_proxy._config_locks_are_free(0.1) is True
        with _held(configs[1]):
            assert pin_proxy._config_locks_are_free(0.1) is False

    @pytest.mark.parametrize("broken, other", [
        ("get_global_config_path", 1),
        ("get_default_global_config_path", 0)])
    def test_a_getter_that_raises_leaves_the_other_one_asked(
            self, configs, monkeypatch, caplog, broken, other):
        monkeypatch.setattr(
            pin_proxy.require("paths"), broken, _raise(RuntimeError("no home")))
        with caplog.at_level(logging.DEBUG, logger="claude-swap"):
            assert pin_proxy._config_locks_are_free(0.1) is True
        assert [r.getMessage() for r in caplog.records
                if r.name == "claude-swap"] == [
            "_call could not be resolved: no home"]
        with _held(configs[other]):
            assert pin_proxy._config_locks_are_free(0.1) is False

    def test_one_path_from_both_getters_is_asked_once(self, configs, monkeypatch):
        paths = pin_proxy.require("paths")
        monkeypatch.setattr(
            paths, "get_default_global_config_path", lambda: configs[0])
        taken = []

        @contextlib.contextmanager
        def lockfile(lock_dir, timeout):
            taken.append((lock_dir, timeout))
            yield

        monkeypatch.setattr(
            pin_proxy.require("claude_locks"), "proper_lockfile", lockfile)
        assert pin_proxy._config_locks_are_free(0.3) is True
        assert taken == [(configs[0].parent / ".claude.json.lock", 0.3)]


TOKEN = "fake-access-token"
TIERS = {
    "max": {"subscriptionType": "max",
            "rateLimitTier": "default_claude_max_20x",
            "subscriptionTypeSource": "sign_in"},
    "pro": {"subscriptionType": "pro", "rateLimitTier": "default_claude_ai"},
    "team": {"subscriptionType": "team",
             "rateLimitTier": "default_claude_max_5x"},
    "enterprise": {"subscriptionType": "enterprise",
                   "rateLimitTier": "default_claude_zero",
                   "subscriptionTypeSource": "profile",
                   "subscriptionTypeVerifiedAt": 1700000000000},
}
UNKNOWN_TIER = ("Pin tier unknown (not in its backup or the plan cache); "
                "a team or enterprise tier goes live unchanged")


def _login(tier):
    """A login whose tier keys sit between keys that are not the tier's."""
    return json.dumps({"claudeAiOauth": {
        "accessToken": TOKEN, **TIERS.get(tier, {}), "expiresAt": 1},
        "other": {"a": 1}})


def _relogin(tier):
    """`_login` as a splice writes it: the other keys first, then the tier."""
    return json.dumps({"claudeAiOauth": {
        "accessToken": TOKEN, "expiresAt": 1, **tier}, "other": {"a": 1}})


def _plan(org_type, tier="default_claude_max_20x", email="cloud@example.com"):
    key = pin_proxy.require("subscription").identity_key(email, "org-1")
    return {key: {"plan": {"organizationType": org_type, "tier": tier}}}


def _tier_sw(tmp_path, host, *, backup="", plans=None, slot="2", pinned=True,
             reader=None):
    sw = _sw(tmp_path)
    if pinned:
        _write_record(sw.backup_dir, "cloud@example.com", "org-1")
    stored = {("2", "cloud@example.com"): backup}
    sw._read_account_credentials = reader or (
        lambda num, email: stored.get((num, email), ""))
    sw._subscription_store = lambda: types.SimpleNamespace(
        load=lambda: plans or {})
    host._slot_for = lambda s, email, org: (
        slot if (email, org) == ("cloud@example.com", "org-1") else None)
    return sw


def _spliced(caplog, sw, credentials):
    """The splice's answer and the warnings it left. No record holds a token."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="claude-swap"):
        out = pin_proxy.splice_live_tier(sw, credentials)
    assert not any(TOKEN in r.getMessage() for r in caplog.records)
    return out, [r.getMessage() for r in caplog.records
                 if r.name == "claude-swap" and r.levelno >= logging.WARNING]


class TestTheLiveLoginCarriesThePinsTier:
    @pytest.mark.parametrize("pin_tier", [None, *TIERS])
    @pytest.mark.parametrize("live_tier", [None, *TIERS])
    def test_every_pair_of_live_and_pin_tiers(
            self, host, tmp_path, caplog, live_tier, pin_tier):
        sw = _tier_sw(tmp_path, host, backup=_login(pin_tier))
        seat = live_tier in ("team", "enterprise")
        live = _login(live_tier)
        expected = (_relogin(TIERS[pin_tier])
                    if seat and pin_tier in ("max", "pro") else live)
        warned = [UNKNOWN_TIER] if seat and pin_tier is None else []
        assert _spliced(caplog, sw, live) == (expected, warned)

    @pytest.mark.parametrize("case, expected, warned", [
        pytest.param({"plans": "claude_max"},
                     {"subscriptionType": "max",
                      "rateLimitTier": "default_claude_max_20x"}, [],
                     id="no backup, cache knows"),
        pytest.param({"plans": "claude_pro", "tier": 5},
                     {"subscriptionType": "pro"}, [], id="non-text tier"),
        pytest.param({"plans": "claude_team"}, None, [], id="cache says team"),
        pytest.param({"plans": "claude_free"}, None, [UNKNOWN_TIER],
                     id="no backup, cache does not know"),
        pytest.param({"plans": "claude_max", "email": "else@example.com"},
                     None, [UNKNOWN_TIER], id="cache of another account"),
        pytest.param({}, None, [UNKNOWN_TIER], id="no backup, cache empty"),
        pytest.param({"plans": "claude_max", "slot": None,
                      "backup": "pro"},
                     {"subscriptionType": "max",
                      "rateLimitTier": "default_claude_max_20x"}, [],
                     id="no slot"),
        pytest.param({"pinned": False, "backup": "max"}, None, [], id="no pin"),
    ])
    def test_where_the_pins_tier_comes_from(
            self, host, tmp_path, caplog, case, expected, warned):
        case = dict(case)
        plan_args = {k: case.pop(k) for k in ("tier", "email") if k in case}
        if "plans" in case:
            case["plans"] = _plan(case["plans"], **plan_args)
        if "backup" in case:
            case["backup"] = _login(case["backup"])
        sw = _tier_sw(tmp_path, host, **case)
        live = _login("enterprise")
        assert _spliced(caplog, sw, live) == (
            live if expected is None else _relogin(expected), warned)

    @pytest.mark.parametrize("credentials", [
        "", "not json", "[1]", '{"other": 1}', '{"claudeAiOauth": 1}'])
    def test_malformed_credentials_come_back_as_they_were(
            self, host, tmp_path, caplog, credentials):
        sw = _tier_sw(tmp_path, host, backup=_login("max"))
        assert _spliced(caplog, sw, credentials) == (credentials, [])

    def test_a_reader_that_raises_leaves_the_login_and_says_so(
            self, host, tmp_path, caplog):
        sw = _tier_sw(tmp_path, host,
                      reader=_raise(RuntimeError("store unreadable")))
        live = _login("team")
        assert _spliced(caplog, sw, live) == (
            live, ["Pin tier splice skipped: RuntimeError('store unreadable')"])

"""`clear_pin`, `heal_pin` and the wiring readers and remover under them.

The pin writes its proxy into `.claude.json`'s `env` block, which Claude Code
applies at boot, so a wiring over a dead port breaks every new launch. These
cases were written against cswap's own copy of the undo and are ported with the
behaviours they defend: the wiring can always be removed, a serving pin is
never torn down, the record is dropped only once the wiring is gone, and no
failure is reported as a success.

THE HOST'S `pin` IS FAKED (CI's claude-swap has none): the readers of cswap's
account store and settings this code borrows are a few lines each here. Its
`clear_pin`, `heal`, `run`, `_dead_wired_configs`, `_wiring_present` and
`clear_wiring` record the call and raise, and the fixture fails the case on any
record: cswap's copies become calls into this package. Everything else is real:
`paths` (pointed at scratch files), `claude_locks`, `settings`, `apply_pin` and
the switcher's `_write_json`.
"""

import contextlib
import functools
import json
import logging
import os
import socket
import stat
import subprocess
import sys
import threading
import types

import pytest

import cswap_pin.proxy as pin_proxy

FORBIDDEN = ("clear_pin", "heal", "run", "_dead_wired_configs",
             "_wiring_present", "clear_wiring")
MARK = "_cswapPinWiredKeys"
KEYS = ["HTTPS_PROXY", "CSWAP_PIN_PORT"]
MINE = "http://127.0.0.1:9901"

needs_modes = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permission bits that bind (not root)")


def _record(backup):
    try:
        section = json.loads((backup / "settings.json").read_text())["remoteControl"]
        email = section["pinnedEmail"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(email, str) or not email:
        return None
    return email, section.get("pinnedOrganizationUuid") or ""


def _address(oauth):
    value = oauth.get("emailAddress")
    return value.casefold() if isinstance(value, str) else ""


_held_ports = []  # `_dead_port`'s sockets, closed by `box`


def _dead_port():
    """A port no other xdist worker can be given: bound, never listening, HELD
    until the case ends (`_dead_port` in tests/test_proxy_server.py). Darwin
    times a dial to it out, so a case that probes it keeps the timeout short."""
    sk = socket.socket()
    sk.bind(("127.0.0.1", 0))
    _held_ports.append(sk)
    return sk.getsockname()[1]


def _free_port():
    """A port given back at once, for a case whose `serve` rebinds it."""
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def _dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    return proc.pid


@pytest.fixture
def serve():
    """``serve(health=None, port=0) -> port``: a listener standing in for a
    daemon, answering /health with `health` when it is a dict."""
    servers = []

    def _serve(health=None, port=0):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(16)

        def _loop():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                with conn, contextlib.suppress(OSError):
                    if health is not None:
                        conn.settimeout(1)
                        conn.recv(4096)
                        conn.sendall(b"HTTP/1.0 200 OK\r\n\r\n"
                                     + json.dumps(health).encode())

        threading.Thread(target=_loop, daemon=True).start()
        servers.append(srv)
        return srv.getsockname()[1]

    yield _serve
    for srv in servers:
        # `shutdown` first: closing alone leaves a thread blocked in `accept`.
        with contextlib.suppress(OSError):
            srv.shutdown(socket.SHUT_RDWR)
        srv.close()


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Two scratch configs, a data dir, the switcher and the fake host."""
    import claude_swap.paths as paths
    from claude_swap.switcher import ClaudeAccountSwitcher

    session = tmp_path / "session" / ".claude.json"
    default = tmp_path / "home" / ".claude.json"
    backup = tmp_path / "b"
    for directory in (session.parent, default.parent, backup):
        directory.mkdir()
    (backup / "settings.json").write_text("{}")
    monkeypatch.setenv("HOME", str(default.parent))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(session.parent))
    monkeypatch.setattr(paths, "get_global_config_path", lambda: session)
    monkeypatch.setattr(paths, "get_default_global_config_path", lambda: default)
    monkeypatch.setattr(paths, "get_backup_root", lambda: backup)

    calls = []

    def _forbidden(name):
        def _call(*a, **k):
            calls.append(name)
            raise RuntimeError(f"cswap_pin called back into the host's pin.{name}")
        return _call

    def _now(sw):
        return None if (sw.backup_dir / "pin-cleared").exists() else _record(sw.backup_dir)

    host = types.SimpleNamespace(
        live=None,
        identities={},
        _raw_pin_record=lambda sw: _record(sw.backup_dir),
        _pinned_email_now=_now,
        pinned_identity=_now,
        _live_login_for_config=lambda sw: host.live,
        identity_for_config=lambda sw, email=None, num=None: host.identities.get((email, num)),
        _slot_for=lambda sw, email, org: "1" if email else None,
        _config_address=_address,
        _config_names_the_pin=lambda sw, current, pinned: (
            _address(current) == pinned[0].casefold()),
        _safe=lambda exc: str(exc).replace("secret@", "***@"),
        **{name: _forbidden(name) for name in FORBIDDEN},
    )
    real = pin_proxy.require
    monkeypatch.setattr(pin_proxy, "require",
                        lambda name: host if name == "pin" else real(name))
    # No case may start a daemon: `heal` stands in unless a case replaces it.
    monkeypatch.setattr(pin_proxy, "heal", lambda root, **kw: False)

    # A stub `self`: a newer host's writer reads `self.sequence_file`.
    write = functools.partial(ClaudeAccountSwitcher._write_json,
                              types.SimpleNamespace(sequence_file=backup / "sequence.json"))
    sw = types.SimpleNamespace(backup_dir=backup, _write_json=write)
    yield types.SimpleNamespace(
        sw=sw, host=host, session=session, default=default, backup=backup,
        settings=backup / "settings.json", tmp=tmp_path)
    while _held_ports:
        _held_ports.pop().close()
    assert not calls, f"cswap_pin called back into the host: {calls}"


def _wire(cfg, port=None, *, saved=None, receipt="config", oauth=None):
    """Wire ``cfg`` to ``port`` over ``saved``, the receipt where said."""
    port = _dead_port() if port is None else port
    raw = {"env": {"HTTPS_PROXY": f"http://127.0.0.1:{port}",
                   "CSWAP_PIN_PORT": str(port), "UNRELATED": "keep me"}}
    mark = {MARK: KEYS, f"{MARK}Saved": saved or {}}
    if oauth:
        raw["oauthAccount"] = oauth
    if receipt == "config":
        raw.update(mark)
    else:
        _sidecar(cfg, mark)
    cfg.write_text(json.dumps(raw))
    return port


def _sidecar(cfg, ledger):
    path = pin_proxy._ledger_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger) if isinstance(ledger, dict) else ledger)
    return path


def _read(cfg):
    return json.loads(cfg.read_text())


def _wired(cfg):
    return "CSWAP_PIN_PORT" in (_read(cfg).get("env") or {})


def _pin(box, email="cloud@example.com", **more):
    box.settings.write_text(json.dumps(
        {"remoteControl": {"pinnedEmail": email, **more}}))


def _state(box, port, pid):
    path = box.backup / "pin-proxy" / "proxy.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"port": port, "pid": pid, "fingerprint": "fp"}))


def _raising(*a, **k):
    raise ImportError("cryptography")


@contextlib.contextmanager
def _held(cfg):
    """A live holder of this config's lock."""
    lock = cfg.parent / (cfg.name + ".lock")
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


class TestTheWiringCanAlwaysBeRemoved:
    @pytest.mark.parametrize("receipt", ["config", "sidecar"])
    def test_the_named_keys_go_and_the_displaced_values_come_back(self, box, receipt):
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt=receipt)
        box.session.chmod(0o644)

        assert pin_proxy.clear_wiring(box.sw) is True

        assert _read(box.session) == {
            "env": {"HTTPS_PROXY": MINE, "UNRELATED": "keep me"}}
        assert not stat.S_IMODE(box.session.stat().st_mode) & 0o077
        led = pin_proxy._ledger_path(box.session)
        assert led.read_text() == json.dumps({MARK: []})
        assert stat.S_IMODE(led.stat().st_mode) == 0o600
        assert pin_proxy.wired_config_paths(box.sw) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
    def test_a_symlinked_config_is_written_through(self, box):
        real = box.tmp / "real.json"
        _wire(real)
        box.session.symlink_to(real)

        assert pin_proxy.clear_wiring(box.sw) is True

        assert box.session.is_symlink()
        assert not _wired(real)

    @pytest.mark.parametrize("sidecar", [{MARK: [], f"{MARK}Saved":
                                          {"HTTPS_PROXY": "http://127.0.0.1:1111"}}, None])
    def test_an_emptied_sidecar_does_not_hide_an_older_pins_wiring(self, box, sidecar):
        """It restores that wiring's values, not the sidecar's."""
        if sidecar:
            _sidecar(box.session, sidecar)
        _wire(box.session, saved={"HTTPS_PROXY": MINE})

        assert pin_proxy.clear_wiring(box.sw) is True

        assert _read(box.session)["env"]["HTTPS_PROXY"] == MINE
        assert not _wired(box.session)

    def test_an_emptied_sidecar_restores_what_it_recorded(self, box):
        _sidecar(box.session, {MARK: [], f"{MARK}Saved": {"HTTPS_PROXY": MINE}})

        def saved(cfg):
            return pin_proxy._saved_from(pin_proxy._receipt_of({"env": {}}, cfg))

        assert saved(box.session) == {"HTTPS_PROXY": MINE}
        assert saved(box.default) == {}

    @pytest.mark.parametrize("mark", [None, "NOT-A-LIST", [], {}, 7],
                             ids=["unmarked", "str", "empty", "dict", "int"])
    def test_no_usable_marker_is_wired_to_neither_reader(self, box, mark):
        raw = {"env": {"HTTPS_PROXY": "x"}}
        if mark is not None:
            raw[MARK] = mark
        box.session.write_text(json.dumps(raw))
        before = box.session.read_bytes()

        assert pin_proxy.wired_config_paths(box.sw) == []
        assert pin_proxy.clear_wiring(box.sw) is False
        assert box.session.read_bytes() == before

    @pytest.mark.parametrize("text", ["{not json", "[]"])
    def test_a_config_that_is_not_an_object_is_left_alone(self, box, text):
        box.session.write_text(text)
        _sidecar(box.session, {MARK: KEYS})

        assert pin_proxy.clear_wiring(box.sw) is False
        assert box.session.read_text() == text

    def test_a_present_receipt_that_cannot_be_read_is_said(self, box, caplog):
        _wire(box.session, receipt="sidecar")
        _sidecar(box.session, "{torn")

        with caplog.at_level(logging.WARNING, logger="claude-swap"):
            assert pin_proxy.wired_config_paths(box.sw) == []

        assert any("could not be read" in r.getMessage() for r in caplog.records)

    def test_both_configs_are_cleared_and_only_narrows(self, box):
        _wire(box.session)
        _wire(box.default, receipt="sidecar")

        assert pin_proxy.clear_wiring(box.sw, only=[box.default]) is True
        assert _wired(box.session) and not _wired(box.default)
        _wire(box.default)
        assert pin_proxy.clear_wiring(box.sw) is True
        assert not _wired(box.session) and not _wired(box.default)

    def test_one_config_is_locked_once(self, box, monkeypatch):
        import claude_swap.paths as paths
        from claude_swap import claude_locks

        monkeypatch.setattr(paths, "get_default_global_config_path", lambda: box.session)
        _wire(box.session)
        taken = []
        real = claude_locks.proper_lockfile
        monkeypatch.setattr(claude_locks, "proper_lockfile",
                            lambda d, **kw: taken.append(d) or real(d, **kw))

        assert pin_proxy.clear_wiring(box.sw, timeout=2.0) is True
        assert taken == [box.session.parent / ".claude.json.lock"]

    def test_a_spent_budget_still_takes_every_free_lock(self, box):
        _wire(box.session)
        _wire(box.default)

        assert pin_proxy.clear_wiring(box.sw, timeout=0.0) is True
        assert not _wired(box.session) and not _wired(box.default)

    def test_a_contended_first_config_does_not_starve_the_second(self, box):
        _wire(box.session)
        _wire(box.default)

        with _held(box.session):
            assert pin_proxy.clear_wiring(box.sw, timeout=0.1) is True

        assert _wired(box.session) and not _wired(box.default)

    def test_the_untimed_budget_is_a_total_not_one_per_config(self, box, monkeypatch):
        from claude_swap import claude_locks

        monkeypatch.setattr(claude_locks, "DEFAULT_TIMEOUT_S", 0.4)
        shares = []

        @contextlib.contextmanager
        def _lockfile(lock_dir, **kwargs):
            shares.append(kwargs["timeout"])
            yield

        monkeypatch.setattr(claude_locks, "proper_lockfile", _lockfile)
        _wire(box.session)
        _wire(box.default)

        pin_proxy.clear_wiring(box.sw)

        assert len(shares) == 2 and shares[0] <= 0.2

    def test_a_config_that_cannot_be_located_is_said_and_skipped(
            self, box, monkeypatch, caplog):
        import claude_swap.paths as paths

        def get_default_global_config_path():
            raise RuntimeError("no home")

        monkeypatch.setattr(paths, "get_default_global_config_path",
                            get_default_global_config_path)
        _wire(box.session)

        with caplog.at_level(logging.WARNING, logger="claude-swap"):
            assert pin_proxy.clear_wiring(box.sw) is True

        assert ("get_default_global_config_path could not be resolved: no home"
                in [r.getMessage() for r in caplog.records])

    @pytest.mark.parametrize("how", [
        "held", pytest.param("unwritable", marks=needs_modes)])
    def test_the_lock_failure_that_strands_a_wiring_is_named(
            self, box, caplog, how):
        _wire(box.session)
        box.session.parent.chmod(0o500 if how == "unwritable" else 0o700)
        holder = _held(box.session) if how == "held" else contextlib.nullcontext()
        try:
            with holder, caplog.at_level(logging.DEBUG, logger="claude-swap"):
                changed, msg = pin_proxy.heal_pin(
                    box.sw, connect_timeout=0.2, lock_timeout=0.05)
        finally:
            box.session.parent.chmod(0o700)

        assert not changed
        assert msg == (
            "A cloud pin wiring points at a proxy that is gone, and it could not "
            "be removed; re-run `cswap pin --heal`, or `cswap pin --heal --debug` "
            "for the reason (a held config lock and a config directory you cannot "
            "write both land here)")
        said = [r.getMessage() for r in caplog.records
                if r.levelno >= logging.WARNING]
        cause = "Could not acquire" if how == "held" else "Permission denied"
        assert any(m.startswith(f"{box.session} could not be unwired: ")
                   and cause in m for m in said), said


class TestDeadWiredConfigs:
    """A wired config is condemned on its own port, and the daemon's record
    corroborates a missed connect."""

    def test_only_the_dead_config_is_named(self, box, serve):
        _wire(box.session, serve())
        _wire(box.default)

        assert pin_proxy._dead_wired_configs(box.sw, 0.2) == [box.default]

    @pytest.mark.parametrize("env", [
        {}, {"CSWAP_PIN_PORT": "abc"}, {"CSWAP_PIN_PORT": "0"},
        {"CSWAP_PIN_PORT": "99999"}, {"CSWAP_PIN_PORT": "-1"}])
    def test_a_port_that_cannot_be_read_is_not_a_dead_one(self, box, env):
        box.session.write_text(json.dumps({"env": env, MARK: ["HTTPS_PROXY"]}))

        assert pin_proxy.wired_config_paths(box.sw) == [box.session]
        assert pin_proxy._dead_wired_configs(box.sw, 0.2) == []

    @pytest.mark.parametrize("record, spared", [
        (None, []), ("{torn", ["session", "default"]), ("[]", ["session", "default"]),
        ({"pid": "x"}, ["session", "default"]), ({"pid": "live"}, ["session"]),
        ({"pid": "live", "port": "x"}, ["session", "default"]),
        ({"pid": 0}, ["session"]), ({"pid": 2 ** 40}, ["session"]),
        ({"pid": "dead"}, []),
    ], ids=["absent", "corrupt", "not-a-dict", "no-pid", "live", "live-no-port",
            "pid-zero", "pid-out-of-range", "dead"])
    def test_what_the_daemon_record_spares(self, box, record, spared):
        session_port = _wire(box.session)
        _wire(box.default)
        if isinstance(record, dict):
            pid = {"live": os.getpid(), "dead": _dead_pid()}.get(record["pid"], record["pid"])
            _state(box, record.get("port", session_port), pid)
        elif record:
            _state(box, 1, 1)
            (box.backup / "pin-proxy" / "proxy.json").write_text(record)

        dead = pin_proxy._dead_wired_configs(box.sw, 0.2)

        assert dead == [c for n, c in (("session", box.session), ("default", box.default))
                        if n not in spared]

    def test_a_pid_we_may_not_signal_is_alive(self, box, monkeypatch):
        port = _wire(box.session)
        _state(box, port, 4242)

        def _refuse(pid, sig):
            raise PermissionError(pid)

        monkeypatch.setattr(os, "kill", _refuse)

        assert pin_proxy._dead_wired_configs(box.sw, 0.2) == []

    @pytest.mark.parametrize("health, spared", [
        ({"pin_proxy": True, "pid": "pid"}, True),
        ({"pid": "pid"}, False),
        ({"pin_proxy": 1, "pid": "pid"}, False),
        ({"pin_proxy": True, "pid": "other"}, False),
        ({"pin_proxy": True}, False),
        ({"pin_proxy": True, "pid": True}, False),
    ], ids=["the-pin", "unmarked", "truthy-mark", "another-pid", "no-pid", "bool-pid"])
    def test_a_dead_pid_is_vouched_for_only_by_the_pins_own_health(
            self, box, serve, monkeypatch, health, spared):
        """A daemon in another pid namespace reads as dead. One missed connect
        is simulated."""
        pid = 1 if health.get("pid") is True else _dead_pid()
        body = dict(health)
        if body.get("pid") in ("pid", "other"):
            body["pid"] = pid if body["pid"] == "pid" else pid + 1
        port = _wire(box.session, serve(body))
        _state(box, port, pid)
        monkeypatch.setattr(pin_proxy, "_port_answers", lambda *a, **k: False)
        monkeypatch.setattr(os, "kill",
                            lambda *a: (_ for _ in ()).throw(ProcessLookupError()))
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{_dead_port()}")

        assert pin_proxy._dead_wired_configs(box.sw, 0.5) == (
            [] if spared else [box.session])


class TestEnvKeys:
    def test_the_receipt_names_what_a_clear_puts_back(self, box):
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt="sidecar")

        before = pin_proxy.wired_env_keys(box.sw)

        assert before == {box.session: {"HTTPS_PROXY": MINE, "CSWAP_PIN_PORT": None}}
        assert list(pin_proxy.env_keys_survive(before)[box.session]) == KEYS
        pin_proxy.clear_wiring(box.sw)
        assert pin_proxy.env_keys_survive(before) == {}
        box.session.write_text("{torn")
        assert pin_proxy.env_keys_survive(before) == {box.session: KEYS}


class TestClearPin:
    @pytest.mark.parametrize("apply", ["real", "raising", "does-nothing",
                                       "clears-one-config"])
    def test_the_record_and_both_wirings_go_whatever_apply_pin_does(
            self, box, monkeypatch, apply):
        _pin(box)
        _wire(box.session, receipt="sidecar")
        _wire(box.default)
        if apply == "raising":
            monkeypatch.setattr(pin_proxy, "apply_pin", _raising)
        elif apply == "does-nothing":
            monkeypatch.setattr(pin_proxy, "apply_pin", lambda *a, **k: False)
        elif apply == "clears-one-config":
            def apply_pin(sw, email, org, identity=None, everywhere=False):
                box.session.write_text(json.dumps({"env": {}}))
                box.settings.write_text("{}")
            monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)

        assert pin_proxy.clear_pin(box.sw) == (True, "Unpinned the cloud account")

        assert _record(box.backup) is None
        assert not _wired(box.session) and not _wired(box.default)

    def test_nothing_pinned_and_nothing_wired_says_so(self, box):
        box.session.write_text("{}")

        assert pin_proxy.clear_pin(box.sw) == (True, "No cloud account pinned")

    @pytest.mark.parametrize("breaks, what", [
        ("record", "the pin"), ("wiring", "the pin and the wiring")])
    def test_a_clear_that_failed_is_not_reported_as_one(
            self, box, monkeypatch, breaks, what):
        _pin(box)
        _wire(box.session)
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        name, answer = (("_clear_pin_record", None) if breaks == "record"
                        else ("clear_wiring", False))
        monkeypatch.setattr(pin_proxy, name, lambda *a, **k: answer)

        ok, msg = pin_proxy.clear_pin(box.sw)

        assert (ok, msg) == (False, f"Could not remove {what}; re-run once it frees up")
        assert _record(box.backup) is not None

    def test_a_clear_wiring_that_raises_leaves_the_record(self, box, monkeypatch):
        _pin(box)
        _wire(box.session)
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        def clear_wiring(*a, **k):
            raise RuntimeError("locked")

        monkeypatch.setattr(pin_proxy, "clear_wiring", clear_wiring)

        with pytest.raises(RuntimeError):
            pin_proxy.clear_pin(box.sw)

        assert _record(box.backup) is not None

    def test_the_keys_are_captured_before_apply_pin_runs(self, box, monkeypatch):
        """An `apply_pin` that drops the receipt and leaves the env keys would
        otherwise leave nothing to check them against."""
        _pin(box)
        _wire(box.session, receipt="sidecar")

        def apply_pin(*a, **k):
            _sidecar(box.session, {MARK: []})

        monkeypatch.setattr(pin_proxy, "apply_pin", apply_pin)

        ok, msg = pin_proxy.clear_pin(box.sw)

        assert not ok and "the wiring" in msg

    @pytest.mark.parametrize("apply", ["real", "raising"])
    def test_a_clear_that_gave_the_users_proxy_back_is_a_clear(
            self, box, monkeypatch, apply):
        _pin(box)
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt="sidecar")
        if apply == "raising":
            monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        assert pin_proxy.clear_pin(box.sw) == (True, "Unpinned the cloud account")
        assert _read(box.session)["env"] == {"HTTPS_PROXY": MINE, "UNRELATED": "keep me"}

    def test_a_surviving_wiring_keeps_the_record(self, box, monkeypatch):
        _pin(box)
        _wire(box.session, receipt="sidecar")
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)
        box.sw._write_json = lambda *a: (_ for _ in ()).throw(OSError("ro"))

        ok, msg = pin_proxy.clear_pin(box.sw)

        assert not ok, msg
        assert _record(box.backup) is not None

    @needs_modes
    def test_a_stale_receipt_is_named_not_retried(self, box):
        led = _sidecar(box.session, {MARK: KEYS})
        box.session.write_text(json.dumps({"env": {"CSWAP_PIN_PORT": "1"}}))
        led.parent.chmod(0o500)
        try:
            ok, msg = pin_proxy.clear_pin(box.sw)
        finally:
            led.parent.chmod(0o700)

        assert (ok, msg) == (True, (
            "Removed the cloud pin wiring. A stale receipt could not be "
            f"deleted; remove {led} by hand, or cswap will keep reporting a "
            "wiring that is gone"))
        assert not _wired(box.session)


class _Killed(BaseException):
    """A process that dies: no `except Exception` on the way out sees it."""


class TestAClearStoppedBetweenItsTwoWritesIsFinishedByTheNext:
    """An unwire writes `.claude.json` and its receipt. Whatever stops it in
    between, the next clear leaves what one unbroken clear leaves."""

    def _files(self, box):
        return [p.read_text() for p in (
            box.session, pin_proxy._ledger_path(box.session), box.settings)]

    @pytest.fixture
    def unbroken(self, box):
        """The three files after one clear; the start state is put back."""
        port = _dead_port()

        def start():
            _pin(box)
            _wire(box.session, port, saved={"HTTPS_PROXY": MINE},
                  receipt="sidecar")

        start()
        assert pin_proxy.clear_pin(box.sw)[0]
        done = self._files(box)
        start()
        return done

    def test_killed_between_the_two_writes(self, box, unbroken, monkeypatch):
        pair = {str(box.session), str(pin_proxy._ledger_path(box.session))}
        replace = os.replace

        def killed_after(src, dst):
            replace(src, dst)
            if str(dst) in pair:
                raise _Killed

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", killed_after)
            with pytest.raises(_Killed):
                pin_proxy.clear_pin(box.sw)

        assert pin_proxy.clear_pin(box.sw)[0]
        assert self._files(box) == unbroken

    def _clear_refusing(self, box, monkeypatch, target):
        replace = os.replace

        def refusing(src, dst):
            if str(dst) == str(target):
                raise OSError("read-only")
            replace(src, dst)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", refusing)
            return pin_proxy.clear_pin(box.sw)

    def test_a_config_that_cannot_be_written(self, box, unbroken, monkeypatch):
        start = self._files(box)

        ok, msg = self._clear_refusing(box, monkeypatch, box.session)

        assert not ok, msg
        assert self._files(box) == start
        assert pin_proxy.clear_pin(box.sw)[0]
        assert self._files(box) == unbroken

    def test_a_receipt_that_cannot_be_emptied(self, box, unbroken, monkeypatch):
        said = []
        monkeypatch.setattr(pin_proxy, "_log_lifecycle", said.append)
        (box.backup / "pin-proxy").mkdir()  # where daemon.log goes

        _ok, msg = self._clear_refusing(
            box, monkeypatch, pin_proxy._ledger_path(box.session))

        assert _read(box.session)["env"] == {
            "HTTPS_PROXY": MINE, "UNRELATED": "keep me"}
        assert [line for line in said if "could not empty" in line]
        said += [msg, (box.backup / "pin-proxy" / "daemon.log").read_text()]
        for claim in ("left as they were", "untouched", "config still carries"):
            assert not [line for line in said if claim in line]
        assert pin_proxy.clear_pin(box.sw)[0]
        assert self._files(box) == unbroken


class TestAnUnwireStoppedBeforeItEmptiedTheReceiptIsNotAWiring:
    """It leaves the user's displaced proxy under keys the receipt still names.
    With the record gone and the identity memo present, that is not a pin."""

    MEMO = {"accountUuid": "u2", "organizationUuid": "org",
            "emailAddress": "two@example.com"}

    @pytest.fixture
    def certdir(self, box):
        certdir = box.backup / "pin-proxy"
        certdir.mkdir()
        pin_proxy.remember_pin_identity(certdir, self.MEMO)
        return certdir

    def _stopped(self, box, monkeypatch):
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt="sidecar")
        replace = os.replace

        def killed_after(src, dst):
            replace(src, dst)
            if str(dst) == str(box.session):
                raise _Killed

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", killed_after)
            with pytest.raises(_Killed):
                pin_proxy.wire_global_config(None, None)
        assert _read(box.session)["env"] == {
            "HTTPS_PROXY": MINE, "UNRELATED": "keep me"}
        assert pin_proxy._read_ledger(box.session, {})[MARK] == KEYS

    def _target(self, box):
        return pin_proxy.make_pin_token_provider(
            box.sw, "1", "one@example.com").current_target()

    def test_heal_does_not_restore_the_record(self, box, certdir, monkeypatch):
        self._stopped(box, monkeypatch)

        assert pin_proxy._restore_record_from_wiring(box.backup, certdir) is None
        assert _record(box.backup) is None

    def test_the_daemon_pins_nobody(self, box, certdir, monkeypatch):
        self._stopped(box, monkeypatch)

        assert self._target(box) is None

    def test_heal_names_the_receipt_as_a_leftover(self, box, certdir,
                                                  monkeypatch):
        self._stopped(box, monkeypatch)

        assert pin_proxy._nothing_to_heal(box.sw)[1].startswith(
            "A leftover cloud pin receipt names ")

    def test_a_wiring_over_a_users_proxy_still_is_one(self, box, certdir):
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt="sidecar")

        assert self._target(box) is not None
        assert pin_proxy._restore_record_from_wiring(box.backup, certdir) == (
            "two@example.com", "org")

    def test_a_wiring_that_displaced_its_own_values_still_is_one(
            self, box, certdir):
        """A lost receipt, then a re-wire of the same port over a block that
        also holds an older pin's CA variable: every displaced value equals the
        one written."""
        port, ca = _dead_port(), certdir / "ca.pem"
        box.session.write_text("{}")
        assert pin_proxy.wire_global_config(port, ca)
        pin_proxy._ledger_path(box.session).unlink()
        raw = _read(box.session)
        raw["env"]["SSL_CERT_FILE"] = str(certdir / "bundle.pem")
        box.session.write_text(json.dumps(raw))
        assert pin_proxy.wire_global_config(port, ca)
        env = _read(box.session)["env"]
        receipt = pin_proxy._read_ledger(box.session, {})
        assert all(receipt[f"{MARK}Saved"][k] == env[k] for k in receipt[MARK])

        assert self._target(box) is not None
        assert pin_proxy._restore_record_from_wiring(box.backup, certdir) == (
            "two@example.com", "org")


class TestAnUnwireWithNothingToChangeInTheConfig:
    """Only the receipt is left to do, so the config is not rewritten."""

    def _start(self, box):
        box.session.write_text(json.dumps({"env": {"HTTPS_PROXY": MINE}}))
        led = _sidecar(box.session,
                       {MARK: KEYS, f"{MARK}Saved": {"HTTPS_PROXY": MINE}})
        return led, self._seen(box)

    def _seen(self, box):
        st = box.session.stat()
        return st.st_ino, st.st_mtime_ns, box.session.read_text()

    def test_the_receipt_is_emptied(self, box):
        led, before = self._start(box)

        assert pin_proxy.wire_global_config(None, None) is True
        assert self._seen(box) == before
        assert _read(led)[MARK] == []

    def test_a_receipt_that_cannot_be_emptied(self, box, monkeypatch):
        led, before = self._start(box)
        replace = os.replace

        def refusing(src, dst):
            if str(dst) == str(led):
                raise OSError("read-only")
            replace(src, dst)

        monkeypatch.setattr(os, "replace", refusing)

        assert pin_proxy.wire_global_config(None, None) is False
        assert self._seen(box) == before
        assert _read(led)[MARK] == KEYS


class TestClearPinAndTheLiveAccount:
    PIN = {"emailAddress": "cloud@example.com", "accountUuid": "uuid-cloud"}
    LIVE = {"emailAddress": "live@example.com", "accountUuid": "uuid-1"}

    def _spliced(self, box, oauth=None, live=None):
        _pin(box)
        box.host.live = self.LIVE if live is None else live
        _wire(box.session, oauth=oauth or self.PIN)

    @pytest.mark.parametrize("how", ["handed", "none", "raises"])
    def test_apply_pin_is_handed_the_live_identity(self, box, monkeypatch, how):
        _pin(box)
        seen = []
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            lambda *a, **k: seen.append((a[1:], k)))
        box.host.live = self.LIVE if how == "handed" else None
        if how == "raises":
            box.host._live_login_for_config = _raising

        pin_proxy.clear_pin(box.sw)

        assert seen == [((None, None), {
            "identity": self.LIVE if how == "handed" else None, "everywhere": False})]

    def test_a_raising_apply_pin_still_unsplices_the_config(self, box, monkeypatch):
        self._spliced(box)
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        assert pin_proxy.clear_pin(box.sw) == (True, "Unpinned the cloud account")
        assert _read(box.session)["oauthAccount"] == self.LIVE

    def test_a_splice_with_no_wiring_is_still_undone(self, box, monkeypatch):
        _pin(box)
        box.host.live = self.LIVE
        box.session.write_text(json.dumps({"oauthAccount": self.PIN}))
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        pin_proxy.clear_pin(box.sw)

        assert _read(box.session)["oauthAccount"] == self.LIVE

    def test_a_splice_left_behind_is_said(self, box, monkeypatch):
        self._spliced(box)
        box.host.live = None
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        assert pin_proxy.clear_pin(box.sw) == (True, (
            "Unpinned the cloud account, but a config still names it as the "
            "logged-in account. Switch to the account you want, so new "
            "sessions stop being owned by the old one"))

    @needs_modes
    def test_a_stale_receipt_does_not_swallow_the_splice(self, box, monkeypatch):
        _pin(box)
        _wire(box.session, receipt="sidecar", oauth=self.PIN)
        monkeypatch.setattr(pin_proxy, "apply_pin", _raising)
        pin_wiring = pin_proxy._ledger_path(box.session).parent
        pin_wiring.chmod(0o500)
        try:
            ok, msg = pin_proxy.clear_pin(box.sw)
        finally:
            pin_wiring.chmod(0o700)

        assert ok and msg.endswith(
            "keep reporting a wiring that is gone. A config also still names the "
            "ex-pin as the logged-in account; switch to the account you want."), msg

    def test_pinning_the_account_you_use_clears_plainly(self, box):
        self._spliced(box, live=self.PIN)

        assert pin_proxy.clear_pin(box.sw) == (True, "Unpinned the cloud account")

    @pytest.mark.parametrize("config", [
        "absent", "not-json", "absent-then-named",
        pytest.param("no-permission", marks=needs_modes)])
    def test_an_unreadable_config_counts_as_naming_and_an_absent_one_does_not(
            self, box, monkeypatch, config):
        _pin(box)
        monkeypatch.setattr(pin_proxy, "apply_pin",
                            lambda *a, **k: box.settings.write_text("{}"))
        if config == "not-json":
            box.session.write_text("{torn")
        elif config == "absent-then-named":
            box.default.write_text(json.dumps({"oauthAccount": self.PIN}))
        elif config == "no-permission":
            box.session.write_text("{}")
            box.session.chmod(0o000)

        try:
            ok, msg = pin_proxy.clear_pin(box.sw)
        finally:
            # Sibling cases read every file under the run's temp root.
            if config == "no-permission":
                box.session.chmod(0o600)

        assert ok
        assert ("still names it" in msg) is (config != "absent"), msg


class TestAClearOnASharedSettingsFileIsLocal:
    """A settings.json linked from a shared repository is one record for every
    host, so a one-host clear marks this host and leaves the record."""

    def _share(self, box, record, monkeypatch=None, apply=None):
        shared = box.tmp / "shared.json"
        shared.write_text(json.dumps(record, indent=2))
        box.settings.unlink()
        box.settings.symlink_to(shared)
        box.session.write_text("{}")
        if apply:
            monkeypatch.setattr(pin_proxy, "apply_pin", apply)
        return shared, box.backup / "pin-cleared"

    RECORD = {"remoteControl": {"pinnedEmail": "a@b.c", "debugSlowMs": 5},
              "theme": "dark"}

    @pytest.mark.parametrize("apply", [None, _raising], ids=["real", "raising"])
    def test_one_host_then_everywhere(self, box, monkeypatch, apply):
        shared, marker = self._share(box, self.RECORD, monkeypatch, apply)
        _wire(box.session)
        before = shared.read_bytes()

        assert pin_proxy.clear_pin(box.sw)[0]
        assert shared.read_bytes() == before and marker.exists()
        assert not _wired(box.session)

        assert pin_proxy.clear_pin(box.sw, everywhere=True)[0]
        after = _read(shared)
        assert after == {"remoteControl": {"debugSlowMs": 5}, "theme": "dark"}
        assert list(after) == ["remoteControl", "theme"]
        assert not marker.exists()

    def test_everywhere_lifts_a_marker_apply_pin_left(self, box, monkeypatch):
        shared, marker = self._share(
            box, self.RECORD, monkeypatch,
            lambda sw, *a, **k: box.settings.write_text("{}"))
        marker.touch()

        assert pin_proxy.clear_pin(box.sw, everywhere=True)[0]
        assert not marker.exists()

    def test_everywhere_keeps_the_marker_while_the_record_stands(self, box, monkeypatch):
        import claude_swap.settings as settings

        shared, marker = self._share(box, self.RECORD, monkeypatch, _raising)
        marker.touch()
        monkeypatch.setattr(settings, "atomic_write_json",
                            lambda *a: (_ for _ in ()).throw(OSError("read-only")))

        ok, _msg = pin_proxy.clear_pin(box.sw, everywhere=True)

        assert not ok and marker.exists()

    def test_a_refused_marker_unlink_is_logged(self, box, monkeypatch, caplog):
        from pathlib import Path

        shared, marker = self._share(
            box, self.RECORD, monkeypatch,
            lambda sw, *a, **k: box.settings.write_text("{}"))
        marker.touch()
        real = Path.unlink

        def refuse(self, *a, **kw):
            if self == marker:
                raise PermissionError("held")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", refuse)

        with caplog.at_level(logging.WARNING, logger="claude-swap"):
            assert pin_proxy.clear_pin(box.sw, everywhere=True)[0]

        assert any(r.getMessage().startswith("could not remove the clear marker (held)")
                   for r in caplog.records)

    @pytest.mark.parametrize("record", [
        {"remoteControl": {"pinnedEmail": "", "debugSlowMs": 5}},
        {"remoteControl": {"pinnedEmail": 7}}, {"remoteControl": "junk"}])
    def test_nothing_is_written_through_the_link_for_a_non_pair(
            self, box, monkeypatch, record):
        shared, marker = self._share(box, record, monkeypatch, _raising)
        before = shared.read_bytes()

        pin_proxy.clear_pin(box.sw)

        assert shared.read_bytes() == before and not marker.exists()


class TestHealPin:
    def test_a_restart_that_serves_restores_the_pin(self, box, serve, monkeypatch):
        _pin(box, pinnedOrganizationUuid="org")
        port = _wire(box.session, _free_port())
        box.host.identities[("cloud@example.com", "1")] = {"accountUuid": "u"}
        seen = []

        def heal(root, **kw):
            seen.append((root, kw))
            serve(port=port)
            return True

        monkeypatch.setattr(pin_proxy, "heal", heal)

        assert pin_proxy.heal_pin(box.sw) == (True, "Restored the cloud pin")
        assert seen == [(box.backup, {"identity": {"accountUuid": "u"}})]
        assert _wired(box.session)

    def test_the_lock_budget_is_handed_on_only_when_given(self, box, monkeypatch):
        seen = []
        monkeypatch.setattr(pin_proxy, "heal", lambda root, **kw: seen.append(kw))

        pin_proxy.heal_pin(box.sw, lock_timeout=0.5)
        pin_proxy.heal_pin(box.sw)

        assert seen == [{"identity": None, "lock_timeout": 0.5}, {"identity": None}]

    @pytest.mark.parametrize("answer", [False, True, "raises"])
    def test_a_wiring_no_restart_brought_back_is_removed(self, box, monkeypatch, answer):
        """A True over a dead port is not trusted."""
        _wire(box.session, saved={"HTTPS_PROXY": MINE}, receipt="sidecar")

        def heal(root, **kw):
            if answer == "raises":
                raise RuntimeError("broken")
            return answer

        monkeypatch.setattr(pin_proxy, "heal", heal)

        assert pin_proxy.heal_pin(box.sw, connect_timeout=0.2) == (True, (
            "Removed a cloud pin wiring whose proxy was gone. "
            "sessions fall back to the proxy they had before the pin"))
        assert _read(box.session)["env"] == {"HTTPS_PROXY": MINE, "UNRELATED": "keep me"}

    @pytest.mark.parametrize("answer", [False, True])
    def test_a_serving_pin_is_never_torn_down(self, box, serve, monkeypatch, answer):
        _wire(box.session, serve())
        before = box.session.read_bytes()
        monkeypatch.setattr(pin_proxy, "heal", lambda root, **kw: answer)

        changed, msg = pin_proxy.heal_pin(box.sw, connect_timeout=0.2)

        assert (changed, msg) == ((True, "Restored the cloud pin") if answer
                                  else (False, "Nothing to heal"))
        assert box.session.read_bytes() == before

    def test_a_restart_that_answered_false_is_not_then_unwired(
            self, box, serve, monkeypatch):
        port = _wire(box.session, _free_port())
        monkeypatch.setattr(pin_proxy, "heal",
                            lambda root, **kw: serve(port=port) and False)

        assert pin_proxy.heal_pin(box.sw) == (False, "Nothing to heal")
        assert _wired(box.session)

    def test_a_dead_config_does_not_take_the_live_one_with_it(self, box, serve):
        _wire(box.session, serve())
        _wire(box.default)

        assert pin_proxy.heal_pin(box.sw, connect_timeout=0.2)[0]
        assert _wired(box.session) and not _wired(box.default)

    def test_nothing_wired_is_nothing_to_heal(self, box):
        box.session.write_text("{}")

        assert pin_proxy.heal_pin(box.sw) == (False, "Nothing to heal")

    def test_a_partial_unwire_is_not_a_success(self, box):
        _wire(box.session)
        _wire(box.default)

        with _held(box.session):
            changed, msg = pin_proxy.heal_pin(
                box.sw, connect_timeout=0.2, lock_timeout=0.1)

        assert not changed and "could not be removed" in msg
        assert _wired(box.session) and not _wired(box.default)

    @needs_modes
    def test_a_stuck_receipt_does_not_make_heal_report_a_failure(self, box):
        led = _sidecar(box.session, {MARK: KEYS})
        box.session.write_text(json.dumps(
            {"env": {"CSWAP_PIN_PORT": str(_dead_port())}}))
        led.parent.chmod(0o500)
        try:
            changed, _msg = pin_proxy.heal_pin(box.sw, connect_timeout=0.2)
        finally:
            led.parent.chmod(0o700)

        assert changed and not _wired(box.session)

    def test_an_error_in_the_unwire_names_its_cause_scrubbed(self, box, monkeypatch):
        def dead(*a, **k):
            raise RuntimeError("secret@disk gone")

        monkeypatch.setattr(pin_proxy, "_dead_wired_configs", dead)

        assert pin_proxy.heal_pin(box.sw) == (
            False, "Could not heal the cloud pin (***@disk gone)")

    @pytest.mark.parametrize("sibling", ["none", "live"])
    def test_a_wiring_with_no_readable_port_is_left_and_named(
            self, box, serve, sibling):
        box.session.write_text(json.dumps(
            {"env": {"CSWAP_PIN_PORT": "99999"}, MARK: ["CSWAP_PIN_PORT"]}))
        if sibling == "live":
            _wire(box.default, serve())

        changed, msg = pin_proxy.heal_pin(box.sw, connect_timeout=0.2)

        assert (changed, msg) == (False, (
            "A cloud pin wiring names no readable CSWAP_PIN_PORT in "
            f"{box.session}: it is left alone (it may still be serving) and "
            "cannot be checked. Fix that value, or run `cswap pin --clear` to "
            "remove the wiring"))
        assert pin_proxy.wired_config_paths(box.sw)[0] == box.session

    def test_a_leftover_receipt_is_not_reported_as_a_broken_port(self, box):
        box.session.write_text(json.dumps({"env": {"UNRELATED": "keep me"}}))
        _sidecar(box.session, {MARK: KEYS})

        assert pin_proxy.heal_pin(box.sw) == (False, (
            f"A leftover cloud pin receipt names {box.session}, whose env block "
            "no longer carries the wiring, so nothing is misrouted. Run "
            "`cswap pin --clear` to drop the receipt"))


#: A proxy the user set after the pin was wired.
THEIRS = "http://proxy.corp.example:3128"


def _wire_then_change(box):
    """Wired over `MINE` and its CA, then the user points both somewhere else."""
    port = _dead_port()
    box.session.write_text(json.dumps({"env": {
        "HTTPS_PROXY": THEIRS, "NODE_EXTRA_CA_CERTS": str(box.tmp / "theirs.pem"),
        "CSWAP_PIN_PORT": str(port), "UNRELATED": "keep me"}}))
    _sidecar(box.session, {
        MARK: ["HTTPS_PROXY", "NODE_EXTRA_CA_CERTS", "CSWAP_PIN_PORT"],
        f"{MARK}Saved": {"HTTPS_PROXY": MINE,
                         "NODE_EXTRA_CA_CERTS": "/etc/before.pem"}})


class TestAProxyTheUserSetAfterTheWiringStays:
    """The pin takes back only what it wrote."""

    @staticmethod
    def _kept(box):
        return {"HTTPS_PROXY": THEIRS, "UNRELATED": "keep me",
                "NODE_EXTRA_CA_CERTS": str(box.tmp / "theirs.pem")}

    @pytest.mark.parametrize("apply", ["real", "raising"])
    def test_through_a_clear(self, box, monkeypatch, apply):
        _pin(box)
        _wire_then_change(box)
        if apply == "raising":
            monkeypatch.setattr(pin_proxy, "apply_pin", _raising)

        assert pin_proxy.clear_pin(box.sw) == (True, "Unpinned the cloud account")

        assert _record(box.backup) is None
        assert _read(box.session)["env"] == self._kept(box)

    def test_through_a_heal_of_a_dead_port(self, box):
        _wire_then_change(box)

        assert pin_proxy.heal_pin(box.sw, connect_timeout=0.2)[0]

        assert _read(box.session)["env"] == self._kept(box)

    def test_through_a_re_wire_and_the_clear_after_it(self, box):
        _wire_then_change(box)
        certdir = box.backup / "pin-proxy"
        ca = pin_proxy.ensure_ca(certdir, "api.anthropic.com").ca_path
        theirs = box.tmp / "theirs.pem"
        theirs.write_bytes(pin_proxy.ensure_ca(
            box.tmp / "corp", "api.anthropic.com").ca_path.read_bytes())

        assert pin_proxy.wire_global_config(_dead_port(), ca)
        saved = pin_proxy._read_ledger(box.session, {})[f"{MARK}Saved"]
        assert saved["HTTPS_PROXY"] == THEIRS
        assert saved["NODE_EXTRA_CA_CERTS"] == str(theirs)
        bundle = certdir / "ca-bundle.pem"
        assert _read(box.session)["env"]["NODE_EXTRA_CA_CERTS"] == str(bundle)
        assert pin_proxy._carries(bundle.read_bytes(), theirs)
        pin_proxy.wire_global_config(None, None)

        assert _read(box.session)["env"] == self._kept(box)

    @pytest.mark.parametrize("also_a", [False, True], ids=["one-cert", "two-certs"])
    def test_a_re_wire_adds_a_ca_older_than_the_bundle(self, box, also_a):
        """A CA installed long ago: its age says nothing changed, only the
        bundle's content says it is missing."""
        certdir = box.backup / "pin-proxy"
        ca = pin_proxy.ensure_ca(certdir, "api.anthropic.com").ca_path
        # "corp": conftest's `_shared_ca` hands other dirs one and the same CA.
        a, b = (pin_proxy.ensure_ca(box.tmp / n, "api.anthropic.com").ca_path
                for n in ("corp-a", "corp-b"))
        theirs = box.tmp / "theirs.pem"
        theirs.write_bytes((a.read_bytes() if also_a else b"") + b.read_bytes())
        os.utime(theirs, (0, 0))
        box.session.write_text(json.dumps({"env": {
            "HTTPS_PROXY": MINE, "NODE_EXTRA_CA_CERTS": str(a)}}))
        assert pin_proxy.wire_global_config(_dead_port(), ca)
        bundle = certdir / "ca-bundle.pem"
        assert pin_proxy._carries(bundle.read_bytes(), a)
        assert not pin_proxy._carries(bundle.read_bytes(), b)
        raw = _read(box.session)
        raw["env"].update(HTTPS_PROXY=THEIRS, NODE_EXTRA_CA_CERTS=str(theirs))
        box.session.write_text(json.dumps(raw))

        assert pin_proxy.wire_global_config(_dead_port(), ca)

        assert pin_proxy._carries(bundle.read_bytes(), ca)
        assert pin_proxy._carries(bundle.read_bytes(), b)
        # Another config, or `_trust_file`, put it there: not ours to drop.
        assert pin_proxy._carries(bundle.read_bytes(), a)

    def test_two_cas_used_in_turn_settle_on_one_bundle(self, box):
        certdir = box.backup / "pin-proxy"
        ca = pin_proxy.ensure_ca(certdir, "api.anthropic.com").ca_path
        a, b = (pin_proxy.ensure_ca(box.tmp / n, "api.anthropic.com").ca_path
                for n in ("corp-a", "corp-b"))
        for theirs in (a, b):
            os.utime(theirs, (0, 0))

        def wire(theirs):
            box.session.write_text(json.dumps(
                {"env": {"NODE_EXTRA_CA_CERTS": str(theirs)}}))
            assert pin_proxy.wire_global_config(_dead_port(), ca)

        wire(a)
        wire(b)
        bundle = certdir / "ca-bundle.pem"
        before = bundle.stat()

        wire(a)
        wire(b)

        # The second of two rewrites can get back the inode the first one freed.
        after = bundle.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    @pytest.mark.parametrize("tail", [
        b"", b"-----BEGIN CERTIFICATE-----\nQUFB\n", None,
    ], ids=["whole", "a-torn-block", "no-certificate"])
    def test_a_re_wire_with_nothing_changed_keeps_the_bundle(self, box, tail):
        certdir = box.backup / "pin-proxy"
        ca = pin_proxy.ensure_ca(certdir, "api.anthropic.com").ca_path
        theirs = box.tmp / "theirs.pem"
        theirs.write_bytes(b"not a certificate\n" if tail is None else
                           pin_proxy.ensure_ca(box.tmp / "corp", "api.anthropic.com")
                           .ca_path.read_bytes() + tail)
        box.session.write_text(json.dumps(
            {"env": {"NODE_EXTRA_CA_CERTS": str(theirs)}}))
        assert pin_proxy.wire_global_config(_dead_port(), ca)
        bundle = certdir / "ca-bundle.pem"
        before = bundle.stat()

        assert pin_proxy.wire_global_config(_dead_port(), ca)

        assert _read(box.session)["env"]["NODE_EXTRA_CA_CERTS"] == str(bundle)
        # A rewrite renames a new file over it.
        assert bundle.stat().st_ino == before.st_ino

    @pytest.mark.parametrize("undo", ["clear_pin", "wire_global_config"])
    def test_a_stale_receipt_leaves_it(self, box, undo):
        """No CSWAP_PIN_PORT, so no wiring: only the receipt is left to drop."""
        env = {"HTTPS_PROXY": THEIRS, "SSL_CERT_FILE": "/etc/corp.pem"}
        box.session.write_text(json.dumps({"env": env}))
        led = _sidecar(box.session, {
            MARK: KEYS, f"{MARK}Saved": {"HTTPS_PROXY": MINE}})

        if undo == "clear_pin":
            assert pin_proxy.clear_pin(box.sw)[0]
        else:
            assert pin_proxy.wire_global_config(None, None)

        assert _read(box.session)["env"] == env
        assert _read(led)[MARK] == []

    @pytest.mark.parametrize("ca, theirs", [
        ("/old/pin-proxy/ca.pem", {}),
        ("/etc/corp-ca.pem", {"NODE_EXTRA_CA_CERTS": "/etc/corp-ca.pem"}),
    ], ids=["the-pins-ca", "the-users-ca"])
    @pytest.mark.parametrize("undo", ["clear_wiring", "wire_global_config"])
    def test_a_displaced_pin_block_is_not_put_back(self, box, undo, ca, theirs):
        """An older pin's wiring: of it, only the CA variables and a proxy that
        were not its own are the user's."""
        saved = {"HTTPS_PROXY": "http://127.0.0.1:1", "https_proxy": THEIRS,
                 "CSWAP_PIN_PORT": "1", "NODE_EXTRA_CA_CERTS": ca,
                 "SSL_CERT_FILE": "/etc/corp.pem"}
        port = _dead_port()
        mine = f"http://127.0.0.1:{port}"
        box.session.write_text(json.dumps({"env": {
            "HTTPS_PROXY": mine, "https_proxy": mine,
            "NODE_EXTRA_CA_CERTS": "/new/pin-proxy/ca.pem",
            "CSWAP_PIN_PORT": str(port)}}))
        _sidecar(box.session, {
            MARK: ["HTTPS_PROXY", "https_proxy", "NODE_EXTRA_CA_CERTS",
                   "CSWAP_PIN_PORT"],
            f"{MARK}Saved": saved})
        before = pin_proxy.wired_env_keys(box.sw)

        if undo == "clear_wiring":
            assert pin_proxy.clear_wiring(box.sw)
        else:
            assert pin_proxy.wire_global_config(None, None)

        assert _read(box.session)["env"] == {
            "https_proxy": THEIRS, "SSL_CERT_FILE": "/etc/corp.pem", **theirs}
        assert pin_proxy.env_keys_survive(before) == {}

    def test_a_broken_port_value_still_loses_its_loopback_proxy(self, box):
        _wire(box.session, saved={"HTTPS_PROXY": THEIRS})
        raw = _read(box.session)
        raw["env"]["CSWAP_PIN_PORT"] = "abc"
        box.session.write_text(json.dumps(raw))

        assert pin_proxy.clear_wiring(box.sw)

        assert _read(box.session)["env"] == {
            "HTTPS_PROXY": THEIRS, "UNRELATED": "keep me"}

    @pytest.mark.parametrize("value, env_port, receipt_port, pins", [
        ("http://127.0.0.1:9901", "9901", None, True),
        ("http://cswap:secret@127.0.0.1:9901", "9901", None, True),
        ("http://127.0.0.1:99010", "9901", None, False),
        ("http://127.0.0.1:8118", "9901", None, False),
        ("http://127.0.0.1:8118", "abc", None, True),
        ("http://127.0.0.1:8118", "9901", 8118, True),
        ("http://127.0.0.1:8118", "abc", 9901, False),
        ("http://proxy.corp.example:9901", "9901", None, False),
        ("http://proxy.corp.example:9901", "abc", None, False),
    ])
    def test_which_values_are_the_pins(self, value, env_port, receipt_port, pins):
        remove, put_back = pin_proxy._pin_share(
            ["ALL_PROXY"], {"ALL_PROXY": MINE},
            {"ALL_PROXY": value, "CSWAP_PIN_PORT": env_port}, receipt_port)

        assert (remove, put_back) == (
            (["ALL_PROXY"], {"ALL_PROXY": MINE}) if pins else ([], {}))

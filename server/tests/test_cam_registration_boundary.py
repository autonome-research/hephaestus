"""Deterministic cancel/registration ordering; no native computation is substituted."""
import threading
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from hephaestus.agent_bridge.app import BridgeRuntime, _Run
from opstore.types import AdmissionState


class Admission:
    def __init__(self):
        self.state = AdmissionState.ADMITTED
        self.entered = threading.Event()
        self.release = threading.Event()

    def request_cancel(self, run_id):
        assert run_id == "run"
        self.entered.set()
        assert self.release.wait(5)
        self.state = AdmissionState.CANCEL_REQUESTED
        return True

    def get(self, run_id):
        assert run_id == "run"
        return SimpleNamespace(state=self.state)


class Pump:
    def on_notification(self, method, params):
        pass


class Dispatcher:
    def __init__(self):
        self.registered = threading.Event()
        self.cancelled_at_dispatch = None

    def dispatch(self, principal, params):
        self.registered.set()
        self.cancelled_at_dispatch = principal._cam_tokens["run"].cancelled
        return self.cancelled_at_dispatch


def test_bound_stop_serializes_admission_and_token_registration():
    runtime = object.__new__(BridgeRuntime)
    runtime._lock = threading.RLock()
    runtime._sequential_lock = threading.Lock()
    runtime._pump = Pump()
    runtime._admission = Admission()
    runtime._cam_tokens = {}
    runtime._cam_committed = OrderedDict()
    runtime._run_sessions = {"run": "session"}
    runtime._runs = {"run": _Run("run", "session")}
    runtime._closing = False
    runtime._principals = {"session": runtime}
    runtime._dispatcher = Dispatcher()
    errors = []
    attempted = threading.Event()
    lock_acquired = []

    def stop():
        try:
            runtime._on_notification("py.tool_cancel", {"run_id": "run", "session_id": "session"})
        except BaseException as exc:
            errors.append(exc)

    def register():
        try:
            acquired = runtime._lock.acquire(blocking=False)
            if acquired:
                runtime._lock.release()
            lock_acquired.append(acquired)
            attempted.set()
            runtime._handle_tool_dispatch(
                {"tool": "check_program", "run_id": "run", "session_id": "session"}
            )
        except BaseException as exc:
            errors.append(exc)

    stopper = threading.Thread(target=stop)
    handler = threading.Thread(target=register)
    stopper.start()
    assert runtime._admission.entered.wait(5)
    handler.start()
    try:
        assert attempted.wait(5), "handler never attempted the actual lock"
        assert lock_acquired == [False], "registration overtook pending bound stop"
        assert not runtime._dispatcher.registered.is_set()
    finally:
        runtime._admission.release.set()
        stopper.join(5)
        handler.join(5)
    assert not stopper.is_alive() and not handler.is_alive() and not errors, errors
    assert runtime._dispatcher.registered.is_set()
    assert runtime._dispatcher.cancelled_at_dispatch is True


class Ledger:
    def __init__(self, failure=None):
        self.failure = failure
        self.states = {}
        self.terminals = {}

    def fail(self, stage):
        if stage == self.failure:
            raise OSError("injected " + stage)

    def get(self, rid):
        self.fail("get")
        return SimpleNamespace(state=self.states.get(rid, AdmissionState.ADMITTED))

    def request_cancel(self, rid):
        self.fail("cancel")
        self.states[rid] = AdmissionState.CANCEL_REQUESTED
        return True

    def get_terminal(self, rid):
        self.fail("read")
        return self.terminals.get(rid)

    def ingest_terminal(self, rid, tid, state, data):
        self.fail("terminal")
        self.terminals[rid] = SimpleNamespace(terminal_id=tid, state=state, data=data)
        self.states[rid] = AdmissionState.TERMINAL

    def acknowledge(self, rid, tid):
        self.fail("acknowledge")


def runtime_fixture(failure=None):
    r = object.__new__(BridgeRuntime)
    r._lock = threading.RLock()
    r._teardown_lock = threading.Lock()
    r._sequential_lock = threading.Lock()
    r._closed = r._closing = False
    r._owns_store = False
    r._cam_tokens = {}
    r._cam_committed = OrderedDict()
    r._runs = {"run": _Run("run", "session"), "other": _Run("other", "other-session")}
    r._run_sessions = {"run": "session", "other": "other-session"}
    r._principals = {"session": r, "other-session": r}
    r._detached_runs = set()
    r._admission = Ledger(failure)
    r._pump = Pump()
    r.faults = []
    r._sup = SimpleNamespace(notify=lambda *a: None, close=lambda: None,
                             untrack_run=lambda *a: None,
                             record_recovery_fault=lambda **kw: r.faults.append(kw))
    r._dispatcher = SimpleNamespace(
        dispatch=lambda p, args: r._cam_tokens[args["run_id"]].cancelled
    )
    return r


def dispatch(r, rid="run", sid="session"):
    return r._handle_tool_dispatch({"tool": "check_program", "run_id": rid, "session_id": sid})


def loss(r):
    r._on_process_loss(SimpleNamespace(tracked_run_ids=("run", "other"), reason="test",
                                     returncode=-9, restart_generation=1))


@pytest.mark.parametrize("stage", [None, "read", "terminal", "acknowledge"])
def test_loss_irrevocably_fences_all_runs_even_on_persistence_failure(stage):
    r = runtime_fixture(stage)
    loss(r)
    assert dispatch(r) is True
    assert dispatch(r, "other", "other-session") is True
    assert not r._cam_tokens
    if stage:
        assert len(r.faults) == 2
        assert all(stage in f["detail"] for f in r.faults)
    if stage in ("read", "terminal"):
        assert not r._admission.terminals  # never pretend terminal/cleanup


@pytest.mark.parametrize("route", ["notification", "backend", "backpressure"])
def test_stop_fences_registration_despite_failed_durable_write(route):
    r = runtime_fixture("cancel")
    if route == "backpressure":
        r._backpressure_cancel("run")
    else:
        with pytest.raises(OSError, match="injected cancel"):
            if route == "backend":
                r.cancel("run")
            else:
                r._on_notification("py.tool_cancel", {"run_id": "run", "session_id": "session"})
    assert dispatch(r) is True
    assert dispatch(r, "other", "other-session") is False


@pytest.mark.parametrize("state", ["completed", "cancelled", "failed", "timed_out", "interrupted"])
def test_terminal_fences_before_pump_persistence_or_ack_failure(state):
    r = runtime_fixture()
    def broken_pump(*args):
        raise OSError("terminal persistence or acknowledgement failure")
    r._pump.on_notification = broken_pump
    with pytest.raises(OSError):
        r._on_notification("terminal", {"run_id": "run", "state": state})
    assert dispatch(r) is True
    assert not r._admission.terminals


def test_close_latches_before_snapshot_and_queued_registration():
    r = runtime_fixture()
    entered, release = threading.Event(), threading.Event()
    errors = []
    def notify(*args):
        entered.set()
        assert release.wait(5)
    r._sup.notify = notify
    def close():
        try:
            r.close()
        except BaseException as exc:
            errors.append(exc)
    t = threading.Thread(target=close)
    t.start()
    try:
        assert entered.wait(5)
        with pytest.raises(Exception, match="closing"):
            dispatch(r)
        assert not r._cam_tokens
    finally:
        release.set()
        t.join(5)
    assert not t.is_alive() and not errors
    with pytest.raises(Exception, match="closing"):
        dispatch(r)


def test_admission_read_failure_leaks_no_registration():
    r = runtime_fixture("get")
    with pytest.raises(OSError, match="injected get"):
        dispatch(r)
    assert not r._cam_tokens


def test_loss_serializes_waiting_registration_without_forcing_product_lock():
    r = runtime_fixture()
    entered, release, attempted = threading.Event(), threading.Event(), threading.Event()
    errors, results = [], []
    original = r._admission.get_terminal
    def get(rid):
        if rid == "run":
            entered.set()
            assert release.wait(5)
        return original(rid)
    r._admission.get_terminal = get
    def recover():
        try:
            loss(r)
        except BaseException as exc:
            errors.append(exc)
    def register():
        try:
            held = r._lock.acquire(blocking=False)
            if held:
                r._lock.release()
            results.append(held)
            attempted.set()
            results.append(dispatch(r))
        except BaseException as exc:
            errors.append(exc)
    a, b = threading.Thread(target=recover), threading.Thread(target=register)
    a.start()
    try:
        assert entered.wait(5)
        b.start()
        assert attempted.wait(5)
        assert results[0] is False, "registration lock was not held by recovery"
    finally:
        release.set()
        a.join(5)
        if b.ident is not None:
            b.join(5)
    assert not a.is_alive() and not b.is_alive() and not errors, errors
    assert results == [False, True]


@pytest.mark.parametrize("stage", ["get_terminal", "ingest_terminal", "acknowledge"])
def test_one_failed_recovery_does_not_abandon_other_run(stage):
    r = runtime_fixture()
    original = getattr(r._admission, stage)
    def fail_one(rid, *args):
        if rid == "run":
            raise OSError("first run only")
        return original(rid, *args)
    setattr(r._admission, stage, fail_one)
    loss(r)
    assert "other" in r._admission.terminals
    assert dispatch(r) is True and dispatch(r, "other", "other-session") is True
    assert len(r.faults) == 1 and r.faults[0]["run_id"] == "run"


@pytest.mark.parametrize("route", ["notification", "backend", "terminal", "loss", "backpressure"])
def test_registered_owner_is_cancelled_before_fallible_recording(route):
    from hephaestus.core.native_cam_cancel import CamCancellation
    r = runtime_fixture("cancel")
    token = CamCancellation()
    r._cam_tokens["run"] = token
    if route in ("notification", "backend"):
        with pytest.raises(OSError):
            if route == "backend":
                r.cancel("run")
            else:
                r._on_notification("py.tool_cancel", {"run_id": "run", "session_id": "session"})
    elif route == "terminal":
        r._on_notification("terminal", {"run_id": "run", "state": "failed"})
    elif route == "loss":
        loss(r)
    else:
        r._backpressure_cancel("run")
    assert token.cancelled and r._runs["run"].cam_revoked


def test_revocation_lifetime_and_committed_owner():
    from hephaestus.core.native_cam_cancel import CamCancellation
    r = runtime_fixture()
    token = CamCancellation()
    token.committed = True
    r._cam_tokens["run"] = token
    assert r.cancel("run") == "already_committed"
    assert token.committed and not token.cancelled
    del r._cam_tokens["run"]
    del r._runs["run"]
    with pytest.raises(Exception, match="not active"):
        dispatch(r)
    assert dispatch(r, "other", "other-session") is False

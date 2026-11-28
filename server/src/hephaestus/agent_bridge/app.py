"""``BridgeRuntime``: the composed Stage 2A runtime loop (Python side).

Wires the supervised Node sidecar (:mod:`supervisor`) to the Python halves of
the bridge so a caller — ``heph agent`` or an end-to-end test — can drive a real
Pi session over the frozen wire protocol:

* **runtime.configure** is built once from a provider list (the fake
  OpenAI-compatible server in tests, real providers in production) and replayed
  onto *every* sidecar process via the supervisor's spawn hook — the first one
  and every respawn, since a fresh child has no configuration at all;
* **session.create / session.prompt / session.cancel** are issued as ordinary
  supervisor requests; every prompt gets a durably-admitted, tracked run id;
* the sidecar's **py.tool_dispatch** requests are authorized against the bound
  session **principal** (profile + part, recorded when this runtime originated
  ``session.create``) and routed through :class:`dispatch.ToolDispatcher` into
  the real core (create/edit/read + build/inspect via :class:`cad_ops.CadOps`);
* **py.ask_user** blocks on an injected *answerer* (interactive stdin in the CLI,
  a scripted callback in tests) and returns the human selection to the model;
* the sidecar's **event** / **terminal** notifications are normalized into a
  per-run buffer and streamed to an optional ``on_event`` callback; each terminal
  is durably ingested and acknowledged (``terminal.ack`` names the terminal id)
  before its admission slot is released.

The bridge itself is never surfaced to the client — callers see only normalized
Hephaestus events, never raw frames.
"""

from __future__ import annotations

import asyncio
import contextlib
import stat
import tempfile
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from hephaestus.contract.tools_decl import TOOLS_BY_NAME
from hephaestus.core.executor.sandbox.base import ExecBackend
from hephaestus.core.project_store.layout import ProjectLayout, load_project
from hephaestus.core.project_store.retention import DefaultProtectedRoots
from hephaestus.core.project_store.store import ProjectStore
from opstore.errors import NotFoundError, TerminalConflictError
from opstore.types import JSONValue, TerminalState

from opstore import OpStore

from . import turn_control
from .admission import BridgeAdmission, bridge_store_config
from .cad_ops import (
    CadOps,
    bind_run_request_text,
    question_refusal,
    record_answers,
    release_run_request_text,
    run_request_text,
)
from .delegation import (
    DEADLINE_DEFAULT_S,
    DelegationPhase,
    DelegationRow,
    DelegationService,
)
from .dispatch import DispatchError, Invocation, Principal, ToolDispatcher
from .events import (
    BUFFERED_EVENTS_MAX,
    EventPump,
    HephaestusEvent,
    ObserverClient,
    PerClientQueue,
)
from .limits import TURN_SECONDS
from .model_selection import (
    MODEL_STATUSES,
    ExecutionSnapshot,
    ModelRef,
    ModelRevision,
    ModelsDocument,
    ModelSelectionError,
    SessionModelDocument,
    SessionModelState,
    model_ref,
    model_state,
    models_document,
    require_ready,
    revision,
)
from .protocol import ErrorCode, ProtocolError
from .query_snapshot import (
    QuerySnapshotError,
    SnapshotRequest,
    SnapshotResult,
    SnapshotUsage,
)
from .sessions import RunInFlightError
from .sidecar import SidecarResolution, node_executable, resolve_sidecar
from .supervisor import ProcessLossEvent, Supervisor, SupervisorConfig, SupervisorError
from .wiring import build_dispatcher
from .workflows import PartPrompter, PartPromptOutcome, PromptRegistry

__all__ = [
    "AgentUnavailableError",
    "AskUserAnswerer",
    "AuthLinkError",
    "BridgeRuntime",
    "EventCallback",
    "PromptResult",
    "ProviderSpec",
    "SessionRouteError",
    "UnknownSessionError",
    "default_dist_main",
    "link_auth_source",
    "native_provider_catalog",
    "repo_root",
]

_STATE_DB_NAME = "state.db"

#: ``<project>/.heph/agent`` — the app-owned credential directory (§23.2).
#: ``0700``, so the ``0600`` credential file inside it is not merely unreadable
#: but unreachable by another local user.
AGENT_DIR_MODE: int = 0o700

#: How many run→session bindings a long-lived serving process keeps (§2.7).
#: Chosen to match the pump's own 1024-slot per-client bound: a client that
#: cannot be more than 1024 events behind cannot need a binding older than that
#: many runs, and an evicted binding degrades to a *named* absence rather than a
#: wrong session id.
_RUN_SESSION_BINDINGS_MAX = 1024


def native_provider_catalog(
    project_root: Path, *, agent_dir: Path | None = None, dist_main: Path | None = None
) -> dict[str, Any]:
    """Read the pinned Pi catalog without attaching sessions or using credentials.

    The short-lived sidecar is configured with zero declarations and an empty
    credential allowlist. Its ``providers.list`` projection comes directly from
    Pi's live provider objects, including provider-owned auth metadata. This is
    the zero-config bootstrap path; it neither creates a session nor selects a
    model, and the supervisor is always closed before returning.
    """
    temporary: tempfile.TemporaryDirectory[str] | None = None
    if agent_dir is None:
        temporary = tempfile.TemporaryDirectory(prefix="heph-provider-catalog-")
        owned_agent_dir = Path(temporary.name)
    else:
        owned_agent_dir = agent_dir
    owned_agent_dir.mkdir(parents=True, exist_ok=True, mode=AGENT_DIR_MODE)
    with contextlib.suppress(OSError):
        if stat.S_IMODE(owned_agent_dir.stat().st_mode) != AGENT_DIR_MODE:
            owned_agent_dir.chmod(AGENT_DIR_MODE)
    entry = resolve_sidecar().main if dist_main is None else dist_main
    supervisor = Supervisor(
        SupervisorConfig(
            argv=[node_executable(), str(entry)],
            credential_allowlist=frozenset(),
            extra_env={"HEPHAESTUS_AGENT_DIR": str(owned_agent_dir)},
            cwd=str(project_root),
        ),
        spawn_hook=lambda sup: sup.call("runtime.configure", {"providers": [], "credentials": {}}),
    )
    try:
        supervisor.start()
        return _as_dict(supervisor.call("providers.list", {}))
    finally:
        supervisor.close()
        if temporary is not None:
            temporary.cleanup()


#: ``(question_params) -> selection`` — resolves a ``py.ask_user`` request.
AskUserAnswerer = Callable[[dict[str, Any]], Any]

#: ``(event_dict) -> None`` — receives each normalized event as it streams.
EventCallback = Callable[[dict[str, Any]], None]

#: A provider spec understood by the sidecar's ``runtime.configure`` handler.
ProviderSpec = dict[str, Any]


def repo_root() -> Path:
    """The repository root (…/hephaestus), four levels above this file.

    Only meaningful inside a source checkout, and retained only for the test
    helpers that legitimately need the tree. Sidecar resolution must NOT use it:
    in an installed wheel this arithmetic lands somewhere above
    ``site-packages``. See :mod:`hephaestus.agent_bridge.sidecar`.
    """
    return Path(__file__).resolve().parents[4]


def default_dist_main() -> Path:
    """The verified sidecar entry the supervisor spawns.

    Delegates to the single resolver so the wheel, the override, and the source
    checkout all answer through one ordered, fail-closed policy.
    """
    return resolve_sidecar().main


@dataclass
class _Run:
    """Per-run event buffer + terminal record, filled by the notification sink.

    **The buffer is bounded** (audit-2026-09-04 J-http-limits-4). It used to be a
    plain list, so one long tool-heavy run accumulated every event it ever
    emitted in the serving process — for the whole turn, and then again in the
    prompt response — while the *live* path through
    :class:`~.events.PerClientQueue` had a bound, coalescing and a documented
    backpressure cancel. Two halves of one event stream with two memory
    disciplines. This is the same bound, from the same key
    (:data:`~.events.BUFFERED_EVENTS_MAX`), so neither half can grow without
    limit and neither can be raised alone.

    **Which end survives: the tail.** ``deque(maxlen=…)`` drops from the *left*,
    so the events kept are the newest. That is right for this buffer's one
    consumer — a synchronous prompt caller reading the transcript of a turn that
    has just ended, whose interesting part is how it finished — and it is
    **wrong** for anyone who needs the run's opening; that reader wants the
    durable history, which the pump made durable and this buffer never was.
    Drops are counted rather than silent: :attr:`events_dropped` is what lets the
    response say ``events_truncated`` by name instead of shipping a short list
    that reads like a complete one.

    Nothing here touches the WebSocket path. ``_on_notification`` hands every
    event to the pump *before* this buffer sees it, so a socket client still
    receives the events this deque drops.
    """

    run_id: str
    session_id: str
    events: deque[dict[str, Any]] = field(
        default_factory=lambda: deque[dict[str, Any]](maxlen=BUFFERED_EVENTS_MAX)
    )
    #: How many events the bound discarded from the front of :attr:`events`.
    events_dropped: int = 0
    terminal: dict[str, Any] | None = None
    on_event: EventCallback | None = None
    # Irrevocable CAM non-admission, even if recording a stop/terminal fails.
    # Guarded by BridgeRuntime._lock; lifetime is exactly this existing run.
    cam_revoked: bool = False

    def record(self, event: dict[str, Any]) -> None:
        """Append one event, counting what the bound pushes out."""
        if self.events.maxlen is not None and len(self.events) == self.events.maxlen:
            self.events_dropped += 1
        self.events.append(event)


@dataclass(frozen=True)
class PromptResult:
    """The outcome of one ``session.prompt`` run.

    ``events`` is the run's **bounded tail** (see :class:`_Run`): at most
    :data:`~.events.BUFFERED_EVENTS_MAX` events, newest kept, with
    ``events_dropped`` counting what the bound discarded so a caller can report
    the truncation by name rather than pass off a cut list as a whole one. A
    turn shorter than the bound — which is every turn in the test tree — carries
    ``events_dropped == 0`` and is byte-identical to what this returned before.
    """

    run_id: str
    status: str
    events: list[dict[str, Any]]
    terminal: dict[str, Any] | None
    #: Events the run's bounded buffer dropped before ``events`` was taken.
    events_dropped: int = 0
    effective_thinking_level: turn_control.EffectiveThinkingLevel | None = None

    def kinds(self) -> list[str]:
        """The ordered event kinds (handy for shape assertions)."""
        return [str(ev.get("kind")) for ev in self.events]


def _open_project_store(layout: ProjectLayout) -> OpStore:
    """Create-or-open the project's opstore with the 16-slot bridge config."""
    layout.store_root.mkdir(parents=True, exist_ok=True)
    layout.journal_dir.mkdir(parents=True, exist_ok=True)
    roots = DefaultProtectedRoots(layout)
    if (layout.store_root / _STATE_DB_NAME).exists():
        store = OpStore.open(layout.store_root, protected_roots=roots)
    else:
        store = OpStore.create(layout.store_root, bridge_store_config(), protected_roots=roots)
    roots.bind(store)
    return store


class AuthLinkError(Exception):
    """``auth_source`` could not be exposed to the app-owned agent dir."""


class SessionRouteError(SupervisorError):
    """A session route refused **by name** (``INTERFACE.md`` §2.4, 2026-09-03).

    Raised in place of a bare :class:`SupervisorError` so the HTTP layer can map
    a failed session read or prompt onto a *named* reason. Today an unmapped
    ``SupervisorError`` is re-raised by ``http/errors.py`` and reaches the client
    as an unnamed 500 — over a transcript that is sitting intact on disk — so the
    panel can only say "the recorded transcript could not be read", forever, with
    no remedy attached.

    ``reason`` is both the token the route refuses with (§2.4) and the token
    :meth:`BridgeRuntime.sessions` reports as ``unreadable_reason`` (§2.3), so a
    panel renders the same word whichever way it learns the fact.

    A **subclass of** :class:`SupervisorError` on purpose: every existing
    ``except SupervisorError`` handler (the CLI, ``http/agent_attach``,
    ``workflows``) keeps exactly the behaviour it has today, and only a caller
    that asks for ``reason`` sees the new fact.
    """

    #: The wire token. Overridden per subclass and never composed at a call site,
    #: so the two vocabularies (§2.3's mark and §2.4's refusal) cannot drift.
    reason: str = "agent_unavailable"

    def __init__(
        self,
        message: str,
        *,
        session_id: str,
        error: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, error=error)
        self.session_id = session_id


class UnknownSessionError(SessionRouteError):
    """The sidecar does not know this session, after one re-adoption attempt.

    §2.4: **404** ``unknown_session`` + ``{session_id}``. An addressing miss and
    nothing more — the Pi JSONL may be perfectly intact on disk, which is why
    §2.3 keeps the row *listed* and merely marks it. Delisting would erase from
    the UI a transcript that still exists.
    """

    reason: str = "unknown_session"


class AgentUnavailableError(SessionRouteError):
    """No sidecar can serve this route — none attached, or none that will start.

    §2.4: **503** ``agent_unavailable`` carrying §7A.8's ``cause``. The cause is
    ``sidecar_failed``, which is already in §7A.8's closed cause set, so naming
    this path does not widen the vocabulary.

    **Never collapsed into** :class:`UnknownSessionError`: one says *this
    session*, the other says *this runtime*. The remedies differ — open another
    session versus repair the runtime — and a client that could not tell them
    apart would offer the wrong one.
    """

    reason: str = "agent_unavailable"
    #: §7A.8's closed ``cause`` set; named here so the HTTP layer copies a token
    #: rather than inventing one.
    cause: str = "sidecar_failed"


def _names_unknown_session(exc: SupervisorError) -> bool:
    """Does this failure carry the sidecar's *unknown session* refusal?

    The sidecar answers ``INVALID_PARAMS`` with ``unknown session '<id>'`` for
    every session route it cannot address (``agent/src/main.ts:505`` prompt,
    ``:668`` compact, ``:680`` history). Read off the **structured envelope** the
    supervisor already retains (:attr:`SupervisorError.error`) rather than the
    formatted message: the envelope is the frame's own fact and the message is
    only a rendering of it.

    Deliberately narrow. Every other failure — a timeout, a provider error, a
    refused tool — is *not* an addressing miss, and re-adopting on one would
    retry work the model may already have done.
    """
    error = exc.error
    code = error.get("code")
    if not isinstance(code, int) or code != ErrorCode.INVALID_PARAMS:
        return False
    return "unknown session" in str(error.get("message", "")).casefold()


#: Content of a Pi ``auth.json`` that carries nothing worth protecting; the
#: sidecar writes this placeholder on first run, so an ``auth_source`` declared
#: after a plain run must be allowed to replace it.
_EMPTY_AUTH = ("", "{}")


def link_auth_source(agent_dir: Path, auth_source: Path) -> Path:
    """Symlink ``<agent_dir>/auth.json`` at an existing Pi ``auth.json``.

    This is the *only* way a credential the app did not mint reaches the sidecar,
    and it is opt-in: nothing happens unless the provider config named an
    ``auth_source``. Two properties are load-bearing.

    **A symlink, never a copy.** OAuth records rotate: Pi refreshes the access
    token and rewrites the file, invalidating the refresh token it replaced. A
    copy would therefore either go stale or — worse — refresh independently and
    revoke the user's own Codex/Pi login out from under them. A symlink keeps a
    single file with a single rotation, shared by both readers.

    **Never clobber a real credential.** An existing symlink is ours to re-point;
    an existing *file* is replaced only when it is Pi's empty placeholder.
    Anything else raises rather than destroying a login.
    """
    target = auth_source.expanduser()
    if not target.is_file():
        raise AuthLinkError(
            f"auth_source {target} does not exist (or is not a file); "
            "point it at an existing Pi auth.json, or drop the setting"
        )
    link = agent_dir / "auth.json"
    if link.is_symlink():
        link.unlink()
    elif link.exists():
        try:
            existing = link.read_text(encoding="utf-8").strip()
        except OSError as exc:  # pragma: no cover - unreadable file
            raise AuthLinkError(f"cannot inspect existing {link}: {exc}") from exc
        if existing not in _EMPTY_AUTH:
            raise AuthLinkError(
                f"{link} already exists and holds credentials; refusing to replace it "
                f"with a link to {target}. Move or delete it first if that is intended."
            )
        link.unlink()
    link.symlink_to(target)
    return link


def _node_executable() -> str:
    """Node, after the explicit ≥22.19 compatibility check (`repo_conventions`)."""
    return node_executable()


def _as_dict(value: Any) -> dict[str, Any]:
    """Narrow a bridge result to an object; anything else is an empty one.

    The bridge's results are ``Any`` by construction (they crossed a JSON-RPC
    frame). Narrowing here once keeps every credential relay below free of a
    cast, and a non-object result reads as "the sidecar said nothing" rather
    than as a type error at a call site three layers up.
    """
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _provider_status_of(result: Any) -> list[dict[str, Any]]:
    """``configure``'s per-provider verification list (§23.7), defensively read.

    An older sidecar answers ``{ok, providers: <count>}`` — an integer where
    this expects a list. That is not an error: it is a runtime built before
    verification became per-provider, and it reports *no* per-provider facts
    rather than inventing optimistic ones.
    """
    rows = _as_dict(result).get("providers")
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in cast("list[Any]", rows):
        if isinstance(row, dict):
            out.append(cast("dict[str, Any]", row))
    return out


#: The ``py.*`` handler that a sidecar request runs on, for the sequential-tool
#: lock below. There is no longer a "do not call the sidecar from here" flag:
#: ``Supervisor._dispatch_py_request`` submits every ``py.*`` request to a
#: bounded worker pool instead of running it inline on the single reader thread
#: (audit-2026-09-04 J-agent-wiring-13), so a handler that issues
#: ``Supervisor.call`` is waiting on a thread that is free to read the answer.
#: What that removes is the deadlock; what it *introduces* is genuine
#: concurrency between two ``py.tool_dispatch`` handlers from one sidecar, which
#: is what :data:`BridgeRuntime._sequential_lock` is for.


class _BridgeSnapshotCaller:
    """``query.snapshot`` over the live sidecar: the ephemeral vision child.

    Both callers can now reach the child *thread-wise*. An HTTP tool route runs
    on a worker thread (``http/app.py`` hands every dispatch to
    ``asyncio.to_thread``); a model turn arrives inside ``py.tool_dispatch``,
    which since audit-2026-09-04 J-agent-wiring-13 runs on the supervisor's
    **handler pool** rather than inline on its single reader thread. That was
    the one blocker named in audit-2026-09-04-broken.md B-2 ("Dependencies
    outside this document"): the vision child is reached over the same pipe the
    request came in on, and a handler occupying the only reader could never have
    been answered. Nothing occupies the reader now.

    Reaching the child is not the same as delivering images. The sidecar still
    drops the prepared renders, so :meth:`unavailable` refuses before rendering.
    Provider config is not a resolved model catalog: native specs may contain
    only IDs, so omitted input metadata cannot establish absence of vision.
    """

    def __init__(self, sup: Supervisor, providers: Sequence[ProviderSpec] = ()) -> None:
        self._sup = sup
        self._providers = list(providers)

    def unavailable(self) -> str | None:
        """:class:`~.dispatch.SnapshotAvailability`: why this runtime cannot look.

        Answered BEFORE the dispatcher prepares a render bundle, so a refusal
        names the runtime rather than borrowing the render's own complaint about
        an unbuilt part — which is exactly what went wrong when this method was
        reduced to ``return None``: ``query_snapshot`` on a runtime that cannot
        show a model an image stopped saying so, rendered anyway, and handed the
        model ``addressing_error: part 'widget' has no current successful build``
        as if the part were the problem.

        ``agent/src/main.ts``'s ``query.snapshot`` handler prompts the ephemeral
        session with the question alone, dropping ``image_refs``. That blocker
        holds regardless of model capability. Do not infer catalog availability
        from provider-config fields, switch models, or claim a visual review.
        This must remain a refusal until image delivery and authoritative child
        capability admission are implemented separately.
        """
        return (
            "this runtime has no vision child wired: the sidecar's query.snapshot "
            "prompts an ephemeral single-turn session with the question alone and "
            "delivers none of the prepared renders to it"
        )

    async def call(self, request: SnapshotRequest) -> SnapshotResult:
        # Second enforcement of the same rule: the dispatcher asks
        # :meth:`unavailable` first, and this is what makes the invariant hold
        # for any other caller of this object.
        blocked = self.unavailable()
        if blocked is not None:
            raise QuerySnapshotError("capability_not_available", blocked)
        # Off the event loop: the supervisor call is blocking, and leaving it on
        # the loop would also disarm ``QuerySnapshotService``'s own
        # ``asyncio.wait_for`` timeout — the outer bound of the two the service
        # enforces.
        return await asyncio.to_thread(self._call, request)

    def _call(self, request: SnapshotRequest) -> SnapshotResult:
        try:
            raw = self._sup.call(
                "query.snapshot",
                {
                    "run_id": request.run_id,
                    "question": request.question,
                    "image_refs": list(request.image_refs),
                    "max_output_tokens": request.max_output_tokens,
                    "max_turns": request.max_turns,
                    "timeout_s": request.timeout_s,
                },
                timeout=request.timeout_s,
            )
        except SupervisorError as exc:
            raise QuerySnapshotError("snapshot_failed", str(exc)) from exc
        answer = _as_dict(raw).get("answer")
        return SnapshotResult(
            text=answer if isinstance(answer, str) else "",
            # The child returns text; the images it looked at are the ones this
            # side prepared, and they stay on disk (digest §2: refs only).
            refs=request.image_refs,
            # The sidecar reports no usage for this method, so none is invented.
            # The turn count is a profile invariant, not a measurement: the
            # ``query_snapshot`` profile is single-turn by construction
            # (``agent/src/session/profiles.ts``).
            usage=SnapshotUsage(output_tokens=0, input_tokens=0, turns=1, cost=0.0),
        )


def _part_session_id(part: str) -> str:
    """The conventional per-part session id.

    Mirrors ``dispatch._part_session_id``, which mints the same string into the
    delegation result's ``part_session_id``. The two must agree — this is the
    session the runner actually prompts — and the convention has no public home
    yet; promoting it to one shared helper is recorded for the tool-results lane
    that owns ``dispatch.py``.
    """
    return f"part:{part}"


class _BridgeDelegationRunner:
    """Executes an admitted child delegation on the live sidecar (J-agent-wiring-6).

    Satisfies :class:`~.dispatch.DelegationRunner`. Structurally the same shape
    as :class:`~.workflows.SessionDelegationRunner` — CAS ``ADMITTED →
    DISPATCHED``, prompt the child, write exactly one terminal — with one
    difference that only exists on this runtime: **the child's terminal is
    already durable by the time the prompt returns.** The child ran as an
    ordinary bridge run, so the sidecar's ``terminal`` notification went through
    the event pump, which inserted and acknowledged it. Inserting a second,
    differently-named terminal for the same run is a ``terminal_conflict``, so
    this runner *projects* the authoritative one onto the delegation row
    (:meth:`~.delegation.DelegationService.recover`, whose first precedence rule
    is exactly "an existing child terminal wins") and only mints one itself when
    the child produced none — which is the interrupted case.
    """

    def __init__(self, prompter: PartPrompter, prompts: PromptRegistry) -> None:
        self._prompter = prompter
        self._prompts = prompts

    def run(self, service: DelegationService, row: DelegationRow) -> None:
        service.dispatch(row.delegation_ref)
        prompt = self._prompts.get(row.invocation_key)
        if prompt is None:
            service.ingest_terminal(
                row.delegation_ref,
                TerminalState.INTERRUPTED,
                error="delegation prompt was not registered",
            )
            return
        try:
            outcome = self._prompter(row.part, prompt, row.child_run_id)
        except Exception as exc:  # a prompter fault is a child failure, not a hang
            self._finalize(service, row, TerminalState.FAILED, error=f"{type(exc).__name__}: {exc}")
            return
        finally:
            self._prompts.forget(row.invocation_key)
        self._finalize(
            service,
            row,
            outcome.state,
            result_artifact_ref=outcome.result_artifact_ref,
            error=outcome.error,
        )

    def _finalize(
        self,
        service: DelegationService,
        row: DelegationRow,
        state: TerminalState,
        *,
        result_artifact_ref: str | None = None,
        error: str | None = None,
    ) -> None:
        """Exactly one terminal: project the child's own if it wrote one."""
        current = service.recover(row.delegation_ref)
        if current.phase is DelegationPhase.TERMINAL:
            return  # a terminal already won (the pump's, a cancellation, a deadline)
        service.ingest_terminal(
            row.delegation_ref,
            state,
            result_artifact_ref=result_artifact_ref,
            error=error,
        )


class BridgeRuntime:
    """Composed runtime: supervised sidecar + Python dispatch/admission/events."""

    def __init__(
        self,
        *,
        project_root: Path,
        providers: Sequence[ProviderSpec],
        credentials: dict[str, str] | None = None,
        credential_allowlist: Sequence[str] = (),
        dist_main: Path | None = None,
        agent_dir: Path | None = None,
        answerer: AskUserAnswerer | None = None,
        auth_source: Path | None = None,
        store: OpStore | None = None,
        project_store: ProjectStore | None = None,
        cad: CadOps | None = None,
        dispatcher: ToolDispatcher | None = None,
        backend: ExecBackend | None = None,
    ) -> None:
        self._layout = load_project(project_root)
        # ONE store, ONE ``ProjectStore``, ONE dispatcher per process. The four
        # optional injections exist for exactly one caller — ``heph serve --web``,
        # which has already opened this project (``http/runtime.py``) — and they
        # are what keeps that process from holding *two* ``LockManager`` owners
        # over one project's ``.heph/locks/``. §2.1's "one process owns the
        # leases" is not a slogan: two owners in one process is two writers, the
        # very thing it exists to prevent. An injected store is not ours to
        # close (see :meth:`close`).
        self._owns_store = store is None
        self._store = _open_project_store(self._layout) if store is None else store
        self._project = (
            ProjectStore(self._layout, self._store) if project_store is None else project_store
        )
        # ``backend`` is now the executor posture for BOTH halves of this
        # runtime: the CAD ops' own builds and the registry generators
        # ``wiring.resolve_registry`` gates below. Ledger J-agent-wiring-4: the
        # CAD ops used to be built here with no backend at all, so they fell to
        # ``CadOpsState``'s "for fast tests" unsafe default and every
        # model-authored part script under ``heph agent`` ran with no OS
        # sandbox. That default is gone; the parameter is required, and each
        # entry point decides. ``heph agent`` injects what
        # ``core.cli.make_backend`` returns (a probed bwrap backend, or the
        # warned unsafe one behind ``--unsafe-local-executor``); ``heph serve
        # --web`` injects nothing here because it passes its already-probed
        # ``cad``. A caller that injects neither has not decided the posture,
        # and this constructor will not decide it for them: the bench, a test
        # or a library embedding names its backend in one word here, or gets a
        # ``TypeError`` at construction rather than an unsandboxed build later.
        if cad is not None:
            self._cad = cad
        elif backend is None:
            raise TypeError(
                "BridgeRuntime() needs backend=... (an ExecBackend: a probed "
                "`secure_backend`, `core.cli.make_backend`'s result, or an explicit "
                "UnsafeLocalBackend()) when no `cad` is injected; there is no default "
                "executor posture (ledger J-agent-wiring-4)"
            )
        else:
            self._cad = CadOps(self._layout, self._store, backend=backend)
        # B-2: the capability set is resolved by ``wiring.build_dispatcher`` and
        # nowhere else, so this runtime, ``heph serve --web`` and ``heph mcp``
        # cannot disagree about which of the 57 tools actually work. Before
        # this, every shipped runtime built ``ToolDispatcher(project, cad=cad)``
        # and nine model-visible tools refused in all three.
        #
        # ``backend`` is also the SECURE backend registry generators may run
        # under. ``wiring.resolve_registry`` DROPS an unsafe backend rather than
        # running registry code under it, so ``instance_store_part`` reports
        # ``capability_not_available`` exactly when the posture is unsafe —
        # under ``--unsafe-local-executor``, or in a test that injected nothing
        # — and works when ``heph agent`` probed a real sandbox. That is the
        # contract ``core/registry/_ops.py`` already states, and it is now
        # decided by one value instead of by the absence of one.
        self._dispatcher = (
            build_dispatcher(
                self._layout,
                self._store,
                self._project,
                self._cad,
                backend=backend,
                # This runtime IS the live-run view the delegation gate reads
                # (`session_for_run` / `live_sessions`). Passing `self` mid-
                # construction is safe because the gate only ever calls it from
                # a later `delegate_part_agent`, long after `__init__` returns.
                live_runs=self,
            )
            if dispatcher is None
            else dispatcher
        )
        self._admission = BridgeAdmission(self._store.admission)
        # Bounded per-client fan-out + the durable terminal channel (digest §6):
        # the pump coalesces progress, never drops audit/tool/question/terminal
        # events, and acks each terminal by id only once it is durable.
        self._pump = EventPump(
            self._store.admission,
            ack_terminal=self._ack_terminal,
            cancel_run=self._backpressure_cancel,
        )
        self._providers = list(providers)
        self._credentials = dict(credentials or {})
        #: §23.2's ``serve`` scope: keys pasted into this serve, held in this
        #: process's heap and nowhere else. Never written, never projected, and
        #: gone when the process ends.
        self._runtime_keys: dict[str, str] = {}
        #: The last ``runtime.configure`` result's per-provider verification
        #: (§23.7). Empty until a child has been configured.
        self._provider_status: list[dict[str, Any]] = []
        self._default_answerer = answerer

        self._principals: dict[str, Principal] = {}
        # INTERFACE.md §2.3 (amended 2026-09-03): why a session this runtime
        # LISTS could not be read, keyed by session id and holding §2.4's reason
        # token. IN MEMORY, and that is correct rather than a shortcut: the flag
        # is a cache of a *failure*, not a fact about the transcript, so a
        # process that restarts has not tried yet and every row starts readable.
        # Worst case of forgetting is one honest attempt; worst case of
        # persisting is a session marked dead by a process that is gone.
        #
        # Beside the principal map rather than a field ON ``Principal``:
        # ``Principal`` is the *authz* identity ``py.tool_dispatch`` is resolved
        # against (``dispatch.py``), and a read-failure cache is not an authz
        # fact. Same lifetime, same lock, no widening of what authorizes a tool.
        self._unreadable: dict[str, str] = {}
        # §2.8(6)'s "resume ONCE": the child generation (``Supervisor``'s
        # ``spawn_count``) a session was last re-adopted against, plus a
        # per-session lock so two concurrent readers of the same session share
        # one attempt instead of each spawning their own. The clause exists to
        # prevent a spawn storm, and "once per failure" alone does not: N
        # concurrent history reads of a dead session are N failures.
        self._readopted: dict[str, int] = {}
        self._readopt_locks: dict[str, threading.Lock] = {}
        self._runs: dict[str, _Run] = {}
        self._detached_runs: set[str] = set()
        self._latest_runs: dict[str, str] = {}
        self._execution_epoch = str(uuid.uuid4())
        self._execution_version = 0
        # INTERFACE.md §2.7: the live wire frame carries exactly one envelope
        # field beyond the Python-side shape — ``session_id`` — so a
        # multi-session panel can route without inspecting payloads. The pump's
        # events are keyed by run, so the run→session binding has to live
        # somewhere that OUTLIVES the run: ``_runs`` is popped when ``prompt``
        # returns, and a terminal or a late event arriving after that would be
        # unroutable. Bounded because a long-lived serving process runs
        # unboundedly many runs; the oldest binding is evicted, and an event for
        # an evicted run is served with a null session id rather than a guess.
        self._run_sessions: OrderedDict[str, str] = OrderedDict()
        self._answerers: dict[str, AskUserAnswerer] = {}
        self._lock = threading.RLock()
        self._model_operations: dict[str, str] = {}
        self._model_states: dict[str, SessionModelState] = {}
        # Serializes cancel() against close(): cancels arrive on daemon
        # threads (bench budget ceilings, timeouts) and write through the
        # opstore, so a cancel in flight while close() tears the store down
        # was a native use-after-free (the long-sweep SIGSEGV). After close,
        # cancel is a quiet no-op — the runtime it would cancel is gone.
        self._teardown_lock = threading.Lock()
        self._closed = False
        self._closing = False

        agent_dir = agent_dir or (self._layout.store_root / "agent")
        # 0700, created private and tightened if it already exists looser.
        # INTERFACE.md §23.2 closes the list of places a provider secret may
        # live and names the mode of each: ``<project>/.heph/agent/auth.json``
        # at ``0600``, **parent ``0700``**. Pi writes the file privately; the
        # directory was ours and was being created with the process umask
        # (0755 on a default install), which leaves another local user able to
        # stat the credential file and watch it appear. §23.13's second threat
        # class is exactly "another local user", and this is the half of that
        # defence the app owns.
        #
        # Tightened rather than only created: an agent dir made by an earlier
        # version is still a directory THIS code created, so §23.2's "a file the
        # operator hand-authored is not chmod'ed by the workspace" does not
        # reach it — that rule is about the operator's own files.
        agent_dir.mkdir(parents=True, exist_ok=True, mode=AGENT_DIR_MODE)
        with contextlib.suppress(OSError):
            if stat.S_IMODE(agent_dir.stat().st_mode) != AGENT_DIR_MODE:
                agent_dir.chmod(AGENT_DIR_MODE)
        # Opt-in credential linking: with no auth_source the agent dir keeps only
        # what the sidecar itself writes, so a `pi_native` provider has nothing to
        # authenticate with and fails loudly instead of borrowing an ambient login.
        if auth_source is not None:
            link_auth_source(agent_dir, auth_source)
        # Resolution and integrity verification happen HERE, before any child is
        # spawned — a tampered or missing packaged sidecar raises a named
        # SidecarError rather than degrading to a global pi/thread-phase binary.
        # An explicit `dist_main` names one exact entry file (the harness escape
        # hatch); everything else goes through the ordered policy and is verified.
        self._sidecar: SidecarResolution | None
        if dist_main is None:
            self._sidecar = resolve_sidecar()
            entry = self._sidecar.main
        else:
            self._sidecar = None
            entry = dist_main
        argv = [_node_executable(), str(entry)]
        # HEPHAESTUS_AGENT_DIR is app-owned configuration, not a credential: it is
        # injected explicitly (never sourced from the ambient environment) so the
        # sidecar's auth.json / models-store.json live under the project's
        # .heph/agent instead of whatever directory the supervisor happened to
        # run from.
        config = SupervisorConfig(
            argv=argv,
            credential_allowlist=frozenset(credential_allowlist),
            extra_env={"HEPHAESTUS_AGENT_DIR": str(agent_dir)},
            cwd=str(self._layout.root),
        )
        self._sup = Supervisor(
            config,
            py_handler=self._on_py_request,
            notification_sink=self._on_notification,
            recovery_hook=self._on_process_loss,
            # Every child — the first one, an explicit restart(), and the
            # watchdog's own respawn — gets the configure payload replayed
            # before anyone can use it. A respawned sidecar is a blank runtime,
            # and without this it answers every later session.create /
            # session.prompt with "runtime.configure has not run yet".
            spawn_hook=self._configure_runtime,
        )
        # INTERFACE.md §23.6/§23.14 item 10: the allowlisted credentials this
        # process is about to forward are exactly the values a provider's error
        # text could quote back onto the sidecar's stderr, which the supervisor
        # drains into a tail the bench harness archives. Registered before the
        # first child exists, so there is no window in which a leak could be
        # retained un-redacted.
        for secret in self._credentials.values():
            self._sup.add_redaction(secret)
        # -- delegation (J-agent-wiring-6) ----------------------------------
        #: Serializes the tools the contract declares ``sequential`` — see
        #: :meth:`_handle_tool_dispatch`.
        self._sequential_lock = threading.Lock()
        # In-flight CAM tokens belong to the existing admitted run, not a second
        # worker owner. Guard registration/cancel under the run binding lock.
        self._cam_tokens: dict[str, Any] = {}
        self._cam_committed: OrderedDict[str, bool] = OrderedDict()
        #: Invocation key → the prompt a delegation carried. The durable
        #: delegation row stores the prompt's *hash* only (payload bytes are
        #: never duplicated into the WAL), so the runner is handed the text
        #: through this registry; ``_handle_delegate`` writes it, the runner
        #: reads it and forgets it.
        self._delegation_prompts = PromptRegistry()

    # -- lifecycle ---------------------------------------------------------

    @property
    def sidecar(self) -> SidecarResolution | None:
        """The verified sidecar this runtime spawns, or ``None`` under an
        explicit ``dist_main`` override.

        Exposed so G7H's packaged-sidecar test can assert on the *resolution the
        runtime actually used* — its source branch and root path — instead of
        re-deriving one and hoping the two agree.
        """
        return self._sidecar

    @property
    def configure_payload(self) -> dict[str, Any]:
        """The one ``runtime.configure`` payload, replayed onto every child.

        Built here and nowhere else: two call sites that each assemble their own
        dict are two payloads that can drift, and the drift would only show up
        after a respawn nobody asked for.

        ``runtime_keys`` is §23.2's ``serve`` scope on the wire: keys pasted
        into this serve and held **only** in this process's heap. Omitted
        entirely when empty, so the ordinary payload is byte-identical to what
        it has always been and the respawn-replay goldens do not move.
        """
        payload: dict[str, Any] = {
            "providers": self._providers,
            "credentials": self._credentials,
        }
        if self._runtime_keys:
            payload["runtime_keys"] = dict(self._runtime_keys)
        return payload

    def _configure_runtime(self, sup: Supervisor) -> None:
        """Supervisor spawn hook: push ``runtime.configure`` onto a fresh child.

        The result is retained because §23.7 makes provider verification
        **fail-closed per provider** rather than per runtime: ``configure``
        answers ``providers: [{id, available, unavailable_reason?}]``, and that
        list is what ``GET /providers`` renders and what a ``session.create``
        against an unavailable provider is refused by. Retained here rather than
        re-asked because it is replayed onto every child, so the freshest answer
        is always the one the current child gave.

        **Why the hook does not also re-open this runtime's sessions.** A fresh
        child has an empty session map while ``_principals`` still lists every
        session this process opened, which is the whole of §2.8(6)'s bug.
        Replaying them here — one ``session.create resume=true`` per retained
        principal — was considered and rejected on two grounds, both about
        failure rather than cost:

        * *A hook that raises kills the runtime.* ``Supervisor._respawn_loop``
          treats a spawn-hook exception exactly like a failed spawn: it discards
          the child and burns a respawn attempt, and once the budget is gone the
          supervisor is durably dead until an explicit ``restart()``. One session
          whose JSONL cannot be re-opened would take down every other session,
          the provider config, and the login path that might repair it. Wrapping
          each resume in a ``try`` only converts that into the second objection.
        * *It re-opens sessions nobody asked about.* Re-adoption is per read
          (:meth:`_call_for_session`): it costs one extra round trip on the first
          call after a respawn, is scoped to the session actually addressed, and
          its failure is answerable to the caller that provoked it — which is
          what lets §2.4 name a reason instead of logging one into the void.
          Eager replay pays for every session on every respawn to save that trip.

        The lazy path is also the one §2.8(6) specifies ("the server resumes the
        session once and retries"), so this is not a deviation, only its reason.
        """
        result = sup.call("runtime.configure", self.configure_payload)
        self._provider_status = _provider_status_of(result)

    def provider_status(self) -> list[dict[str, Any]]:
        """Per-provider verification from the last ``runtime.configure`` (§23.7).

        **This looks like a weakening and is not.** The property the old
        fail-per-runtime behaviour carried is about *substitution*: an
        unauthenticated provider can never fall back to an ambient login. That
        is unchanged and asserted — an unavailable provider is never silently
        replaced and cannot serve a turn. What changes is that its failure no
        longer takes its neighbours, and the login path that would fix it, down
        with it. `createModelRuntime` used to throw on the first provider that
        failed verification, so a declared-but-unauthenticated provider meant no
        sidecar, therefore no bridge, therefore no way to perform the login.
        """
        return [dict(row) for row in self._provider_status]

    def start(self) -> None:
        """Spawn the sidecar (the spawn hook pushes ``runtime.configure``)."""
        self._sup.start()
        self._bind_runtime_capabilities()

    def _bind_runtime_capabilities(self) -> None:
        """Hand the dispatcher the capabilities that need a live child (B-2).

        Separate from construction because the ``query_snapshot`` vision child
        and the delegated part agent are *sessions*, and there is no session
        until a sidecar exists. Called again from :meth:`rebind_project`,
        because a manifest reload builds a fresh dispatcher and a capability
        silently lost across a settings toggle is exactly the kind of drift §6.4
        splits that surface to avoid.

        The delegation runner is bound here for the first time
        (audit-2026-09-04 J-agent-wiring-6, unblocked by J-agent-wiring-13).
        Executing a child part agent means prompting it over the sidecar from
        inside the ``py.delegate`` handler; that used to be a deadlock, because
        the handler ran on the supervisor's single reader thread and would have
        been waiting for a frame only it could read. ``py.*`` dispatch now runs
        on a bounded worker pool, so the handler blocks a worker and the reader
        keeps reading — the child's own events, its tool calls and its terminal
        all arrive while the parent turn is held open.
        """
        self._dispatcher.bind_runtime(
            snapshot_caller=_BridgeSnapshotCaller(self._sup, self._providers),
            delegation_runner=_BridgeDelegationRunner(
                self._prompt_part_session, self._delegation_prompts
            ),
        )

    def _prompt_part_session(self, part: str, prompt: str, child_run_id: str) -> PartPromptOutcome:
        """Run one delegated child part agent to its outcome (``PartPrompter``).

        The child is a real part session on the live sidecar: opened on first
        use under the conventional per-part id, then prompted under the
        delegation's own **child run id**, so its events, its admission row and
        its terminal all carry the id the durable delegation row persisted.

        The bridge waits exactly the child's own deadline, and on expiry
        cancels the child and reports ``timed_out`` itself (``INTERFACE.md``
        §2.6: the delegation's own ``timed_out`` terminal wins over a transport
        timeout rather than racing it). The grace lives on the SIDECAR side
        only — ``py.delegate`` is armed at deadline + ``GRACE_S`` there — so
        this side always answers first, with the delegation's vocabulary; a
        transport failure before the deadline is the child's ``failed``.
        """
        session_id = _part_session_id(part)
        with self._lock:
            known = session_id in self._principals
        if not known:
            # `resume=False`: a part session id the sidecar already holds is
            # returned as-is by `session.create`, and one it does not is created.
            self.create_session("part", part=part, session_id=session_id)
        deadline_s = self._deadline_of(child_run_id)
        started = time.monotonic()
        try:
            result = self.prompt(session_id, prompt, run_id=child_run_id, timeout=deadline_s)
        except SupervisorError as exc:
            if time.monotonic() - started >= deadline_s:
                # The child's deadline elapsed: that is the delegation's own
                # ``timed_out``, not a transport fault. Cancel the child so it
                # does not keep running against a run this side has closed,
                # then let the runner finalize by the delegation's precedence
                # (an elapsed deadline projects as ``timed_out`` either way).
                with contextlib.suppress(Exception):
                    self.cancel(child_run_id)
                return PartPromptOutcome(state=TerminalState.TIMED_OUT, error="timed_out")
            # A transport failure is the CHILD's failure, not the parent's: the
            # runner turns it into one durable `failed` terminal.
            return PartPromptOutcome(state=TerminalState.FAILED, error=str(exc))
        if result.status == "completed":
            return PartPromptOutcome(state=TerminalState.COMPLETED)
        if result.status == "cancelled":
            return PartPromptOutcome(state=TerminalState.CANCELLED, error="cancelled")
        error = None
        if isinstance(result.terminal, dict):
            payload = result.terminal.get("payload")
            if isinstance(payload, dict):
                raw = cast("dict[str, Any]", payload).get("error")
                error = str(raw) if raw is not None else None
        return PartPromptOutcome(state=TerminalState.FAILED, error=error or result.status)

    def _deadline_of(self, child_run_id: str) -> float:
        """Seconds the child was admitted for, from its own durable row.

        Read rather than assumed: a delegation may name any deadline in the
        1-1200 s window, and a bridge call bounded by the *default* would cut a
        legitimately long child short.
        """
        try:
            row = self._admission.get(child_run_id)
        except Exception:
            return float(DEADLINE_DEFAULT_S)
        deadline_at = getattr(row, "deadline_at", None)
        if deadline_at is None:
            return float(DEADLINE_DEFAULT_S)
        return max(1.0, float(deadline_at) - time.time())

    def restart(self, *, reason: str = "manual") -> None:
        """Kill the whole sidecar and respawn it; the spawn hook re-configures.

        Generic in-flight runs are marked interrupted by the supervisor's
        recovery hook before this returns; persisted Pi sessions are re-openable
        via :meth:`resume_session`.

        ``reason`` reaches the archived restart record. §23.7 applies a
        credential change by restarting with ``reason="credentials"`` — a
        credential change is not a hot swap and the record says which restarts
        were one.
        """
        self._sup.restart(reason=reason)

    # -- credentials (§23.14 item 3) ---------------------------------------
    #
    # Eight thin relays and nothing more. **Pi remains the single authority**:
    # nothing below stores a credential, mints a PKCE verifier, exchanges a
    # token, or refreshes one — mission rule 6 forbids a second implementation
    # of what the pinned dependency owns, and §23.2 states the cost of that
    # decision plainly (every credential write needs a live sidecar, which is
    # why §23.0's attach capability is item 1 and not a footnote).
    #
    # The Python side sees four non-secret values on the way out of a login
    # (`user_code`, `verification_uri`, `interval_seconds`, `expires_at`) and
    # `{state, type, expires_at}` on the way back. It never sees an
    # authorization code, an access token, or a refresh token at all.

    def register_provider(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Add one server-validated Pi-native declaration without replacing sessions."""
        provider_id = str(spec.get("id", ""))
        with self._lock:
            existing = next(
                (row for row in self._providers if str(row.get("id", "")) == provider_id),
                None,
            )
            if existing is not None:
                return {"provider": dict(existing), "registered": False}
            result = _as_dict(self._sup.call("providers.register", {"provider": spec}))
            projected = result.get("provider")
            if not isinstance(projected, dict):
                raise SupervisorError("providers.register returned no provider declaration")
            declaration = {str(key): value for key, value in _as_dict(projected).items()}
            self._providers.append(declaration)
            verified = result.get("verified")
            if isinstance(verified, dict):
                self._provider_status = [
                    row for row in self._provider_status if str(row.get("id", "")) != provider_id
                ] + [{str(key): value for key, value in _as_dict(verified).items()}]
            return {"provider": declaration, "registered": True}

    def provider_catalog(self) -> dict[str, Any]:
        """Pi's built-in catalog plus this runtime's registered providers (§23.1).

        Read live over the bridge. §23.1 rejects a Hephaestus-defined provider
        catalog outright: a second catalog beside Pi's would drift the moment Pi
        ships a provider, which mission rule 6 forbids.
        """
        return _as_dict(self._sup.call("providers.list", {}))

    def provider_models(self) -> ModelsDocument:
        return models_document(self._sup.call("providers.models", {}))

    def _execution_snapshot(self, session_id: str) -> ExecutionSnapshot:
        with self._lock:
            self._execution_version += 1
            rid = self._latest_runs.get(session_id)
            holding = next(
                (r.run_id for r in self._runs.values() if r.session_id == session_id), None
            )
            terminal = self._admission.get_terminal(rid) if rid else None
            state = self._model_states.get(session_id)
            return {
                "epoch": self._execution_epoch,
                "version": self._execution_version,
                "run_id": rid,
                "active_run_id": holding if terminal is None else None,
                "admission_available": holding is None
                and self._admission.capacity() > 0
                and session_id not in self._model_operations
                and state is not None
                and state["state"] == "ready",
                "terminal": None
                if terminal is None
                else {
                    "run_id": terminal.run_id,
                    "terminal_id": terminal.terminal_id,
                    "state": str(terminal.state),
                    "payload": terminal.data,
                },
            }

    def question_state(
        self, session_id: str, visit: Callable[[ExecutionSnapshot, str | None], Any]
    ) -> Any:
        """Compose/accept live question state at one runtime-owned read point.

        Lock order: runtime → database → caller's question registry. The visitor
        must only copy/reserve registry state: no RPC, pump calls or user waits.
        The DB lock orders reservation against ALL in-process durable terminal
        and cancel writers, not just HTTP Stop. Those writers release the DB
        before event taps acquire runtime ownership. No session edge confers
        authority: principal, actual holder, latest run and binding must agree.
        """
        with self._lock, self._store.db.reading():
            if self._closed or session_id not in self._principals:
                raise UnknownSessionError("session authority unavailable", session_id=session_id)
            execution = self._execution_snapshot(session_id)
            holders = [r for r in self._runs.values() if r.session_id == session_id]
            eligible = None
            rid = execution["active_run_id"]
            if (
                rid
                and len(holders) == 1
                and holders[0].run_id == rid == execution["run_id"]
                and self._run_sessions.get(rid) == session_id
                and rid in self._answerers
            ):
                try:
                    admission = self._admission.get(rid)
                except NotFoundError:
                    pass
                else:
                    if str(admission.state) in ("ADMITTED", "DISPATCHED"):
                        eligible = rid
            return visit(execution, eligible)

    def _model_refusal(self, session_id: str, reason: str) -> ModelSelectionError:
        data: dict[str, Any] = {
            "session_id": session_id,
            "execution": self._execution_snapshot(session_id),
        }
        state = self._model_states.get(session_id)
        if state is not None:
            data["model_state"] = state
        return ModelSelectionError(reason, data=data)

    def _reserve_model_operation(self, session_id: str, operation: str) -> None:
        # Caller holds _lock. No RPC or waiting under this lock.
        if session_id in self._model_operations:
            raise self._model_refusal(session_id, "model_change_in_progress")
        for run in self._runs.values():
            if run.session_id == session_id:
                raise RunInFlightError(session_id, run.run_id, scope="session")
        self._model_operations[session_id] = operation

    def session_model(self, session_id: str) -> SessionModelDocument:
        generation = self._sup.spawn_count
        with self._lock:
            operation_at_start = self._model_operations.get(session_id)
        raw = self._call_for_session(
            "session.model.get", {"session_id": session_id}, session_id=session_id
        )
        state = model_state(raw["model_state"])
        with self._lock:
            previous = self._model_states.get(session_id)
            if generation == self._sup.spawn_count and (
                previous is None
                or previous["revision"]["epoch"] != state["revision"]["epoch"]
                or previous["revision"]["version"] <= state["revision"]["version"]
            ):
                self._model_states[session_id] = state
            state = self._model_states.get(session_id, state)
            # A timed-out write is never replayed. Only an actual settled read
            # releases its reservation; Pi owns the uncancellable await.
            if (
                operation_at_start == "lost"
                and generation == self._sup.spawn_count
                and self._model_operations.get(session_id) == "lost"
                and state["state"] != "changing"
            ):
                self._model_operations.pop(session_id, None)
            return {
                "status": "ok",
                "session_id": session_id,
                "model_state": state,
                "execution": self._execution_snapshot(session_id),
            }

    def select_session_model(
        self, session_id: str, model: ModelRef, expected: ModelRevision
    ) -> SessionModelDocument:
        ref, expected = model_ref(model), revision(expected)
        with self._lock:
            self._reserve_model_operation(session_id, "select")
        lost = False
        try:
            with self._lock:
                known = self._model_states.get(session_id)
                if known is not None:
                    if known["state"] == "changing":
                        raise self._model_refusal(session_id, "model_change_in_progress")
                    if known["revision"] != expected:
                        raise self._model_refusal(session_id, "model_changed")
            # No _call_for_session here: a model write must NEVER be replayed.
            raw = self._sup.call(
                "session.model.set",
                {"session_id": session_id, "model": ref, "expected_model_revision": expected},
            )
            state = model_state(raw["model_state"])
            with self._lock:
                self._model_states[session_id] = state
        except SupervisorError as exc:
            data = exc.error.get("data", {})
            lost = not exc.error or exc.error.get("code") in (
                ErrorCode.TIMEOUT,
                ErrorCode.PROCESS_DOWN,
            )
            if isinstance(data, dict):
                if "model_state" in data:
                    with self._lock:
                        self._model_states[session_id] = model_state(data["model_state"])
                data["execution"] = self._execution_snapshot(session_id)
            raise
        finally:
            with self._lock:
                if lost:
                    self._model_operations[session_id] = "lost"
                else:
                    self._model_operations.pop(session_id, None)
        return {
            "status": "ok",
            "session_id": session_id,
            "model_state": state,
            "execution": self._execution_snapshot(session_id),
        }

    def credential_status(self, provider_id: str) -> dict[str, Any]:
        """``{state, type?, expires_at?, health, last_observed_at, flow?}`` — metadata only."""
        return _as_dict(self._sup.call("credentials.status", {"provider_id": provider_id}))

    def set_api_key(self, provider_id: str, key: str, *, scope: str) -> dict[str, Any]:
        """Hand Pi an API key. The key crosses this boundary once and is never held.

        ``scope="project"`` persists it through Pi's ``AuthStorage`` (``0600``
        under a cross-process lock); ``scope="serve"`` keeps it in the configure
        map for this serve only. The value is registered with the supervisor's
        redaction pass **before** it is sent, so a provider that quotes it back
        on stderr cannot leave it in the retained tail (§23.6).
        """
        self._sup.add_redaction(key)
        if scope == "serve":
            # The serving process's heap, en route to `runtime.configure` — one
            # of §23.2's three permitted places, and the only one this process
            # is on. Carried on the configure payload so a respawn replays it
            # (a `serve`-scoped key that vanished on the watchdog's own respawn
            # would be a credential the operator set and the product silently
            # forgot); gone when the process ends, which is what `serve` means.
            self._runtime_keys[provider_id] = key
        result = _as_dict(
            self._sup.call(
                "credentials.set_key",
                {"provider_id": provider_id, "key": key, "scope": scope},
            )
        )
        return result

    def sign_out(self, provider_id: str) -> dict[str, Any]:
        """Remove the credential under Pi's lock and drop any serve-scoped key.

        §23.9's three properties: the provider **spec** is not deleted (the row
        stays, in state ``none``), and the write cannot fail halfway because
        Pi's ``modify`` is a serialized read-modify-write whose throwing
        operation propagates without writing.
        """
        self._runtime_keys.pop(provider_id, None)
        return _as_dict(self._sup.call("credentials.signout", {"provider_id": provider_id}))

    def login_begin(self, provider_id: str, flow_type: str) -> dict[str, Any]:
        """Start a subscription flow. Returns non-secret values only (§23.4)."""
        return _as_dict(
            self._sup.call("login.begin", {"provider_id": provider_id, "type": flow_type})
        )

    def login_status(self, provider_id: str) -> dict[str, Any]:
        """Poll the flow. The **sidecar** polls the provider; the browser never does."""
        return _as_dict(self._sup.call("login.status", {"provider_id": provider_id}))

    def login_complete(self, provider_id: str, text: str) -> dict[str, Any]:
        """Hand Pi the operator's pasted redirect URL / ``code#state`` / bare code.

        Pi's own ``parseAuthorizationInput`` accepts all three and **verifies
        ``state``**; a mismatch is refused and the credential is unchanged. This
        server is not an OAuth client and applies to become one for nobody.
        """
        return _as_dict(
            self._sup.call("login.complete", {"provider_id": provider_id, "input": text})
        )

    def login_cancel(self, provider_id: str) -> dict[str, Any]:
        """Abandon a pending flow. Idempotent by construction."""
        return _as_dict(self._sup.call("login.cancel", {"provider_id": provider_id}))

    def live_run_ids(self) -> list[str]:
        """Run ids with a turn in flight right now (§23.7's ``runs_in_flight``).

        A credential change restarts the sidecar and **a restart kills every
        in-flight run in every session**. That cost is surfaced rather than
        swallowed: the refusal lists these ids and the dialog names the count.
        """
        with self._lock:
            return sorted(self._runs)

    def live_sessions(self) -> frozenset[str]:
        """Session ids with a turn in flight right now (``wiring.LiveRunView``).

        Read by the delegation gate before a child run is minted, so delegating
        to a part that is already thinking is refused ``part_busy`` rather than
        admitted and then refused ``run_in_flight`` one layer down, after a
        durable row and an admission slot already exist.
        """
        with self._lock:
            return frozenset(run.session_id for run in self._runs.values())

    def close(self) -> None:
        """Graceful shutdown: close the sidecar (no orphan) and the opstore."""
        with self._teardown_lock, self._lock:
            # Latch before the snapshot: handlers queued in the supervisor may
            # still enter after close() returns and the store has been closed.
            self._closing = True
            for run_id in self._runs.keys() | self._cam_tokens.keys():
                self._revoke_cam_locked(run_id)
        try:
            self._sup.notify("cancel", {"run_id": "*"})
        finally:
            self._sup.close()
            with self._teardown_lock:
                self._closed = True
                # An injected store belongs to the caller that opened it; closing
                # it here would tear the workspace's own project out from under
                # the HTTP routes that share it.
                if self._owns_store:
                    self._store.close()

    def __enter__(self) -> BridgeRuntime:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def child_pid(self) -> int:
        return self._sup.child_pid

    def sidecar_evidence(self) -> dict[str, Any]:
        """The supervisor's own record of this runtime's sidecar lifecycle.

        ``EXTERNAL_EVAL.md`` §5: every restart with its reason plus a bounded
        stderr tail, read for the bench archive (``restarts.json`` /
        ``sidecar.log``). The state lives on the supervisor object, so it is
        still readable after :meth:`close` — which is when the harness asks.
        """
        return {
            "restarts": [dict(event) for event in self._sup.restart_events],
            "stderr_tail": list(self._sup.stderr_tail),
            "auto_respawns": self._sup.auto_respawns,
            "spawn_count": self._sup.spawn_count,
            "spawn_errors": list(self._sup.spawn_errors),
        }

    @property
    def admission(self) -> BridgeAdmission:
        return self._admission

    @property
    def store(self) -> OpStore:
        """The project's opstore — the same handle when one was injected."""
        return self._store

    def rebind_project(
        self,
        *,
        layout: ProjectLayout,
        project_store: ProjectStore,
        cad: CadOps,
        dispatcher: ToolDispatcher,
    ) -> None:
        """Re-point this runtime at a re-read manifest (``INTERFACE.md`` §6.4).

        ``POST /project/config/dfm`` rewrites ``[dfm] auto_run`` in the human's
        manifest and the workspace rebinds; a sidecar still holding the *old*
        ``CadOps`` would keep building with the old flag, so the agent and the
        panel would disagree about a project setting. Called only by the process
        that injected these objects in the first place.
        """
        self._layout = layout
        self._project = project_store
        self._cad = cad
        self._dispatcher = dispatcher
        self._bind_runtime_capabilities()

    @property
    def cad(self) -> CadOps:
        """The runtime's own CAD/ledger handle.

        Exposed because the ``VALIDATION.md`` §5/§6 ladder must read *this*
        ledger — the one the run actually wrote through the dispatcher — rather
        than a second handle opened over the same store.
        """
        return self._cad

    # -- sessions ----------------------------------------------------------

    def create_session(
        self,
        profile: str,
        *,
        part: str | None = None,
        session_id: str | None = None,
        resume: bool = False,
        model: ModelRef | None = None,
        bounded_thinking_level: str | None = None,
    ) -> str:
        """Create (or resume) a sidecar session; record its principal for authz."""
        params: dict[str, Any] = {
            "profile": profile,
            "project_root": str(self._layout.root),
        }
        if session_id is not None:
            params["session_id"] = session_id
        if part is not None:
            params["part"] = part
        if resume:
            params["resume"] = True
        if resume and model is not None:
            raise ModelSelectionError("invalid_params")
        if model is not None:
            params["model"] = model_ref(model)
        if bounded_thinking_level is not None:
            if resume or bounded_thinking_level not in ("low", "medium", "high"):
                raise ModelSelectionError("invalid_params")
            params["bounded_task"] = True
            params["bounded_thinking_level"] = bounded_thinking_level
        # Named creation/re-adoption reserves the same boundary as selection.
        if session_id is not None:
            with self._lock:
                self._reserve_model_operation(session_id, "adopt")
        try:
            result = self._sup.call("session.create", params)
        finally:
            if session_id is not None:
                with self._lock:
                    self._model_operations.pop(session_id, None)
        sid = str(result["session_id"])
        with self._lock:
            self._principals[sid] = Principal(session_id=sid, profile=profile, part=part)
            if "model_state" in result:
                self._model_states[sid] = model_state(result["model_state"])
            # §2.3: the mark is cleared the moment a call for that session
            # succeeds. Opening it IS such a call, so a hand-written
            # ``resume_session`` (the CLI, the stage-2 workflow tests) heals the
            # listing exactly like the automatic re-adoption below does.
            self._unreadable.pop(sid, None)
        return sid

    def resume_session(self, profile: str, session_id: str, *, part: str | None = None) -> str:
        """Resume a persisted session by id after a restart."""
        return self.create_session(profile, part=part, session_id=session_id, resume=True)

    # -- readability: re-adopt once, then refuse by name (§2.3/§2.4/§2.8(6)) --

    def _principal_of(self, session_id: str) -> Principal | None:
        with self._lock:
            return self._principals.get(session_id)

    def _mark_readable(self, session_id: str) -> None:
        """Forget a recorded failure the moment a call for it succeeds (§2.3)."""
        with self._lock:
            self._unreadable.pop(session_id, None)

    def _mark_unreadable(self, session_id: str, reason: str) -> None:
        """Record *why* this session's last call failed, for ``GET /sessions``.

        Only for a session this runtime retains a principal for: the listing is
        built from the principal map, so a mark for anything else is an entry
        nothing can render and nothing can ever clear.
        """
        with self._lock:
            if session_id in self._principals:
                self._unreadable[session_id] = reason

    def _readopt_lock(self, session_id: str) -> threading.Lock:
        """The per-session re-adoption lock (created on first use).

        Never acquired while holding it: :meth:`_readopt_once` takes ``_lock``
        here, releases it, and only then takes the session lock, so the one lock
        order in this file is *session lock → ``_lock``*.
        """
        with self._lock:
            lock = self._readopt_locks.get(session_id)
            if lock is None:
                lock = threading.Lock()
                self._readopt_locks[session_id] = lock
            return lock

    def _readopt_once(self, session_id: str, principal: Principal) -> None:
        """Re-open a retained session on the current child. **Once per child.**

        §2.8(6) says "resumes the session once and retries", and leaves open what
        a *second concurrent* reader should do during that resume. Decided here,
        in the bridge that owns the locking: the attempt is keyed by
        ``(session, child generation)``, so concurrent readers share one attempt
        and a session is re-adopted at most once per sidecar process. Reading
        ``once`` as once-per-failure would let N concurrent history reads of a
        genuinely dead session become N spawns — exactly the storm the clause
        exists to prevent.

        Keyed by generation rather than by a boolean because a *later* child is a
        genuinely new fact: the next respawn empties the session map again, and
        the first read after it must be allowed its one honest attempt.

        What is recorded is the ATTEMPT, not its success, and it is recorded
        BEFORE the resume runs. A resume that fails still consumes the attempt:
        otherwise eight concurrent readers of a genuinely dead session would
        queue on this lock and take eight turns at spawning it, which is the
        storm read the other way round.
        """
        generation = self._sup.spawn_count
        readopt_lock = self._readopt_lock(session_id)
        if not readopt_lock.acquire(blocking=False):
            raise self._model_refusal(session_id, "model_change_in_progress")
        try:
            with self._lock:
                if self._readopted.get(session_id) == generation:
                    # Another reader already spent this child's attempt; the
                    # caller retries the call rather than resuming a second time.
                    return
                # Definitive unknown-session from the child means no old SDK
                # mutation can still touch this child's session. Clear only a
                # lost transport reservation, never an active operation.
                if self._model_operations.get(session_id) == "lost":
                    self._model_operations.pop(session_id, None)
                self._readopted[session_id] = generation
            try:
                self.resume_session(principal.profile, session_id, part=principal.part)
            except (ModelSelectionError, RunInFlightError):
                # A local admission conflict made no recovery attempt at all.
                with self._lock:
                    self._readopted.pop(session_id, None)
                raise
        finally:
            readopt_lock.release()

    def _refuse_by_name(
        self,
        session_id: str,
        exc: SupervisorError,
        *,
        readopted: bool,
        fallback: str | None = None,
    ) -> SupervisorError:
        """Classify a failed session call onto §2.4's two named refusals.

        Returns the exception the caller should raise: a named one — with the
        listing marked to match — or ``exc`` **unchanged** when the failure is
        neither of §2.4's two conditions. A timeout is not an addressing miss and
        not a dead runtime; renaming it would put a wrong remedy in front of the
        operator, and §2.4's two rows are two conditions, not a catch-all.

        ``fallback`` is the reason to use when a *retry* failed for some third
        cause: the first failure already established that the sidecar does not
        know this session, and a resume that failed for its own reasons does not
        unsay that.

        ``readopted`` says whether §2.8(6)'s single re-adoption attempt actually
        ran, and it changes only the sentence — never the reason token, never the
        status, never the ``{session_id}`` body §2.4 specifies. The two paths
        into ``unknown_session`` are genuinely different events: one runtime
        *tried* to re-open a retained principal and failed, the other holds no
        principal for the id and so could not try. A refusal's words are the
        operator's only account of what this server did, so a fixed sentence
        claiming an attempt that never happened is a small lie told on the path
        where the operator most needs the truth — a mistyped or foreign id looks
        exactly like a transcript this runtime broke.
        """
        if (
            isinstance(exc.error.get("data"), dict)
            and exc.error["data"].get("reason") in MODEL_STATUSES
        ):
            return exc
        if _names_unknown_session(exc):
            reason = UnknownSessionError.reason
        elif not exc.error and not self._sup.is_running():
            # No JSON-RPC envelope AND no child: the call never reached a
            # sidecar. §7A.8's ``sidecar_failed`` cause, reached by one more path.
            reason = AgentUnavailableError.reason
        elif fallback is not None:
            reason = fallback
        else:
            return exc
        refusal: SessionRouteError
        if reason == UnknownSessionError.reason:
            recovery = (
                "and one re-adoption attempt did not recover it"
                if readopted
                else "and this runtime holds no session with that id to re-adopt"
            )
            refusal = UnknownSessionError(
                f"unknown session {session_id!r}: the sidecar does not know it, {recovery}",
                session_id=session_id,
                error=exc.error,
            )
        else:
            refusal = AgentUnavailableError(
                f"no sidecar can serve session {session_id!r}: {exc}",
                session_id=session_id,
                error=exc.error,
            )
        self._mark_unreadable(session_id, refusal.reason)
        return refusal

    def _call_for_session(
        self,
        method: str,
        params: dict[str, Any],
        *,
        session_id: str,
        timeout: float | None = None,
    ) -> Any:
        """One supervisor call for a session, made self-healing (§2.8(6)).

        Argument order mirrors :meth:`Supervisor.call` — ``(method, params,
        timeout=)`` — because this *is* that call plus a re-adoption; the
        session is the healing context and rides as a keyword. The mirroring is
        also what keeps ``tests/stage2/test_workflow_history.py``'s "Python
        reaches a transcript only through an RPC" guard able to see which method
        each literal names: that check reads the FIRST positional argument of
        every call, so a method name demoted to second position would leave it
        asserting an empty list — a guard that passes by seeing nothing.

        **The gap this closes.** The spawn hook replays ``runtime.configure`` and
        nothing else (:meth:`_configure_runtime`), so a respawned child's session
        map is empty while ``_principals`` — written by :meth:`create_session`,
        never pruned — still lists every session this process opened. Every route
        for such a session then failed ``INVALID_PARAMS: unknown session``, which
        ``http/errors.py`` re-raised as an unnamed 500 over a transcript that
        exists intact on disk.

        On exactly that failure, and on no other, the retained principal is
        re-opened once (:meth:`_readopt_once`) and the call is retried once. **A
        success is silent** — the client never learns anything happened, which is
        the point. A second failure is refused BY NAME and the principal is
        marked, so the route and ``GET /sessions`` say the same word.

        Retrying is safe here *because* the refusal is an addressing miss: the
        sidecar rejected the frame before running anything, so no model work is
        repeated and §2.3's at-least-once prompt rule is not stretched. Nothing
        else is retried — a timeout may well have started a turn.
        """
        try:
            result = self._sup.call(method, params, timeout=timeout)
        except SupervisorError as exc:
            principal = self._principal_of(session_id)
            if (
                principal is None
                or not _names_unknown_session(exc)
                or (method == "session.prompt" and session_id in self._model_states)
            ):
                # No attempt is made here and none was possible: either the
                # failure is not an addressing miss, or this runtime retains no
                # principal to re-open. The sentence must not claim one ran.
                refusal = self._refuse_by_name(session_id, exc, readopted=False)
                if refusal is exc:
                    raise
                raise refusal from exc
            try:
                self._readopt_once(session_id, principal)
                result = self._sup.call(method, params, timeout=timeout)
            except SupervisorError as retry_exc:
                raise self._refuse_by_name(
                    session_id,
                    retry_exc,
                    readopted=True,
                    fallback=UnknownSessionError.reason,
                ) from retry_exc
        self._mark_readable(session_id)
        return result

    # -- prompting ---------------------------------------------------------

    def new_run_id(self) -> str:
        """Mint a stable run id (allocate it *before* prompting to cancel a run)."""
        return f"run-{uuid.uuid4().hex[:12]}"

    def client_queue(self, client_id: str) -> PerClientQueue:
        """Register a **durable** client and get its bounded, coalescing queue."""
        return self._pump.add_client(client_id)

    def add_observer(
        self, client_id: str, *, notify: Callable[[], None] | None = None
    ) -> ObserverClient:
        """Register a §2.7 **non-durable observer** (a browser tab, or the
        ``heph agent`` client attached to a running server).

        The distinction is the whole of §2.7's second trap: an observer's
        overflow drops the observer, never the run.
        """
        return self._pump.add_observer(client_id, notify=notify)

    def drop_client(self, client_id: str) -> None:
        self._pump.remove_client(client_id)

    def add_event_tap(self, tap: Callable[[HephaestusEvent], None]) -> None:
        """Register a process-owned synchronous hook on the event fan-out.

        The serving process's bounded live buffer (§2.7) rides this, not a client
        queue: see :meth:`EventPump.add_tap`.
        """
        self._pump.add_tap(tap)

    # -- what a client needs to route an event -----------------------------

    def session_for_run(self, run_id: str) -> str | None:
        """The session a run belongs to, or ``None`` once the binding is evicted.

        The one authority for §2.7's ``session_id`` envelope field. ``None`` is a
        named absence, not a default: a client routing on it must show the event
        unrouted rather than attribute it to whichever session it happens to be
        rendering.
        """
        with self._lock:
            return self._run_sessions.get(run_id)

    def sessions(self) -> list[dict[str, Any]]:
        """The sessions **this runtime owns**, for ``GET /sessions`` (§2.3).

        Bounded by honesty: these are the sessions this process created or
        resumed, which is the same thing as the sessions whose ``.heph/locks/``
        leases it holds (§2.1 — one process owns the leases). A persisted Pi
        JSONL on disk that nobody has opened is *not* listed, because finding one
        would mean parsing Pi's session format outside the sidecar, which
        ``STAGE2_DIGEST`` §2 forbids: nothing outside the sidecar ever parses Pi
        JSONL. The workspace's "attach" affordance therefore lists live sessions,
        exactly as §7.1 describes it.
        """
        with self._lock:
            principals = list(self._principals.values())
            unreadable = dict(self._unreadable)
            self._execution_version += 1
            execution = {}
            capacity = self._admission.capacity()
            for p in principals:
                run_id = self._latest_runs.get(p.session_id)
                terminal = self._admission.get_terminal(run_id) if run_id else None
                holding = next(
                    (r.run_id for r in self._runs.values() if r.session_id == p.session_id), None
                )
                execution[p.session_id] = {
                    "epoch": self._execution_epoch,
                    "version": self._execution_version,
                    "run_id": run_id,
                    "active_run_id": holding if terminal is None else None,
                    "admission_available": holding is None
                    and capacity > 0
                    and p.session_id not in self._model_operations
                    and (
                        p.session_id not in self._model_states
                        or self._model_states[p.session_id]["state"] == "ready"
                    ),
                    "terminal": None
                    if terminal is None
                    else {
                        "run_id": terminal.run_id,
                        "terminal_id": terminal.terminal_id,
                        "state": str(terminal.state),
                        "payload": terminal.data,
                    },
                }
        # §2.3 (amended 2026-09-03): each row says whether it is known to be
        # unreadable. ``readable: true`` means NOT KNOWN TO BE UNREADABLE —
        # stated that way because it is what the field can support. THE LISTING
        # NEVER PROBES: fanning one ``GET /sessions`` into one bridge call per
        # session is a list route nobody would call. The mark is written only
        # where a real call for that session failed after re-adoption
        # (:meth:`_refuse_by_name`) and cleared where one succeeded.
        return [
            {
                "session_id": p.session_id,
                "profile": p.profile,
                "part": p.part,
                "readable": p.session_id not in unreadable,
                "unreadable_reason": unreadable.get(p.session_id),
                "execution": execution[p.session_id],
            }
            for p in principals
        ]

    def prompt(
        self,
        session_id: str,
        text: str,
        *,
        run_id: str | None = None,
        context: str | None = None,
        answerer: AskUserAnswerer | None = None,
        on_event: EventCallback | None = None,
        timeout: float | None = None,
        expected_model_revision: ModelRevision | None = None,
        interaction_mode: turn_control.InteractionMode = turn_control.DEFAULT_INTERACTION_MODE,
        dfm_mode: turn_control.DfmMode = turn_control.DEFAULT_DFM_MODE,
        thinking_level: turn_control.ThinkingLevel = turn_control.DEFAULT_THINKING_LEVEL,
    ) -> PromptResult:
        """Run one prompt turn; stream normalized events; return its outcome.

        Pass ``run_id`` (from :meth:`new_run_id`) when the caller needs the id
        before the call blocks — that is what makes mid-run cancellation possible.

        Refuses :class:`~.sessions.RunInFlightError` when a turn is already live
        where this one would have to run (``INTERFACE.md`` §7A.5) — see
        :meth:`_admit_turn` for which two conditions that is and why the reason
        is not ``session_busy``.

        ``context`` is the workspace's composed context block (``INTERFACE.md``
        §7A.3/§7A.4, §19.22). It is **forwarded to the sidecar and never bound**:
        :func:`bind_run_request_text` below receives ``text`` alone, so
        ``VALIDATION.md`` §4's ``prompt_number_diff`` keeps diffing the
        operator's own words against the built geometry. Prepending the block to
        ``text`` instead would put the build's own extents into "the request" and
        every one of them would come back ``matched: true`` **against itself** —
        the rung that exists to catch a design that does not meet its brief would
        be measuring the workspace's own context block.
        """
        try:
            interaction_mode = turn_control.interaction_mode(interaction_mode)
            dfm_mode = turn_control.dfm_mode(dfm_mode)
            thinking_level = turn_control.thinking_level(thinking_level)
        except ValueError as exc:
            raise ModelSelectionError("invalid_params", data={"message": str(exc)}) from exc
        if expected_model_revision is not None:
            expected_model_revision = revision(expected_model_revision)
        run_id = run_id or self.new_run_id()
        run = _Run(run_id=run_id, session_id=session_id, on_event=on_event)
        # Internal callers may omit the precondition, but never bypass admission.
        # Reads happen outside the global lock; _admit_turn rechecks atomically.
        if expected_model_revision is not None or session_id in self._model_states:
            self.session_model(session_id)
        with self._lock:
            previous_run = self._latest_runs.get(session_id)
            self._admit_turn(run, answerer, expected_model_revision)
        awaiting_settlement = False
        # Everything from here is inside the ``finally`` that un-registers the
        # run. It has to be: with the §7A.5 guard in place, a turn that leaked
        # its ``_runs`` entry on a failed admission would refuse the session's
        # every later turn ``run_in_flight`` for the life of the process.
        try:
            # VALIDATION.md §4/§5: the prompt IS the request every validation rung
            # judges against, so it is bound here — the only place that sees it —
            # rather than asked for later from a model that has already
            # paraphrased it. INTERFACE.md §7A.4/§19.23: bound to the RUN, not to
            # the ops object. One field on CadOps was shared by every session, so
            # a second concurrent turn clobbered the first and session A's build
            # was critiqued against session B's prompt. Delegated child prompts
            # never pass through this method; they inherit the parent run's text
            # at the dispatcher, so a part agent's build is still critiqued
            # against the original.
            # A DELEGATED child arrives here with its request text already
            # inherited from the parent run (``inherit_run_request_text`` in
            # the dispatcher), and that text must survive: the child's builds
            # are judged against the operator's words, not the orchestrator's
            # hand-off sentence. Bind only when nothing is bound yet.
            if run_request_text(run_id) is None:
                bind_run_request_text(run_id, text)
            self._admission.admit_run(run_id)
            self._sup.track_run(run_id)
            params: dict[str, Any] = {
                "session_id": session_id,
                "run_id": run_id,
                "prompt": text,
                "interaction_mode": interaction_mode,
                "dfm_mode": dfm_mode,
                "thinking_level": thinking_level,
            }
            if expected_model_revision is not None:
                params["expected_model_revision"] = expected_model_revision
            if context is not None:
                # Present only when there is one, so an unmodified sidecar sees
                # the params it always saw and a turn with no workspace context
                # is byte-identical on the wire to one from before this change.
                params["context"] = context
            # Through the self-healing path (§2.8(6)): a prompt for a session
            # the current child has forgotten is re-adopted and re-sent once,
            # rather than refusing a turn whose transcript is intact. The retry
            # is safe for the same reason the read's is — the sidecar refused the
            # frame before running anything, so nothing is re-run.
            result = self._call_for_session(
                "session.prompt",
                params,
                session_id=session_id,
                # A TURN's budget, never the supervisor's tool default: see
                # ``limits.TURN_SECONDS``. A caller that names its own bound
                # (the delegation runner bounds a child at the child's own
                # deadline) still wins.
                timeout=TURN_SECONDS if timeout is None else timeout,
            )
            status = str(result.get("status", "completed"))
            effective_level = turn_control.effective_thinking_level(
                result.get("effective_thinking_level")
            )
        except SupervisorError as exc:
            awaiting_settlement = not exc.error or exc.error.get("code") in (
                ErrorCode.TIMEOUT,
                ErrorCode.PROCESS_DOWN,
            )
            data = _as_dict(exc.error.get("data", {}))
            if data.get("reason") in MODEL_STATUSES or _names_unknown_session(exc):
                # The sidecar promises these refusals precede markers/provider work.
                # Remove ONLY our never-dispatched reservation; never invent a
                # terminal or erase an authoritative terminal winner.
                with self._store.db.transaction() as conn:
                    conn.execute(
                        "DELETE FROM admissions WHERE run_id = ? AND state = 'ADMITTED' "
                        "AND NOT EXISTS (SELECT 1 FROM terminals WHERE run_id = ?)",
                        (run_id, run_id),
                    )
                self._sup.untrack_run(run_id)
                with self._lock:
                    if self._latest_runs.get(session_id) == run_id:
                        if previous_run is None:
                            self._latest_runs.pop(session_id, None)
                        else:
                            self._latest_runs[session_id] = previous_run
                    self._run_sessions.pop(run_id, None)
                    self._runs.pop(run_id, None)
                    self._answerers.pop(run_id, None)
                if "model_state" in data:
                    with self._lock:
                        self._model_states[session_id] = model_state(data["model_state"])
                data["execution"] = self._execution_snapshot(session_id)
            raise
        finally:
            with self._lock:
                if awaiting_settlement and run.terminal is None:
                    # HTTP/RPC timeout is not Pi idle. Keep the same admission
                    # and ask_user context until actual settlement/process loss.
                    self._detached_runs.add(run_id)
                else:
                    release_run_request_text(run_id)
                    self._answerers.pop(run_id, None)
                    self._runs.pop(run_id, None)
        # The durable terminal also wins over the blocking RPC response (for
        # example, backpressure may have failed a run before a late success).
        winner = self._admission.get_terminal(run_id)
        if winner is not None:
            status = str(winner.state)
            run.terminal = {
                "run_id": run_id,
                "terminal_id": winner.terminal_id,
                "state": status,
                "payload": winner.data,
            }
        return PromptResult(
            run_id=run_id,
            status=status,
            events=list(run.events),
            terminal=run.terminal,
            events_dropped=run.events_dropped,
            effective_thinking_level=effective_level,
        )

    def _admit_turn(
        self, run: _Run, answerer: AskUserAnswerer | None, expected: ModelRevision | None = None
    ) -> None:
        """Register a turn, or refuse it ``run_in_flight`` (``INTERFACE.md`` §7A.5).

        Two conditions, one reason, told apart by ``scope``:

        * ``run_id`` — **this run id is already live**, anywhere under the
          runtime. Its request text is bound by run, so a second live turn on one
          id is exactly "the binding cannot be honoured": one key, two requests.
          Before this guard ``_runs[run_id]`` was silently overwritten and the
          first turn's events were routed to the second turn's buffer.
        * ``session`` — **this session already has a live turn.** Two interleaved
          turns on one Pi JSONL is the condition §2.1's lease design exists to
          prevent, and nothing refused it: ``manager.ts`` guards run-id
          uniqueness only.

        §7A.5 scoped the guard project-wide *until* §19.23 bound request text to
        the run, "then narrows to per-session and ``run_in_flight`` keeps its
        meaning — the scope changes, the vocabulary does not". §19.23 is this
        change, so the session clause is per session: a part session and the
        orchestrator may now think at the same time, which is what §7.1's nested
        tabs render and what the interim restriction cost.

        Not ``session_busy``: that means a foreign lease holder owns the session
        (§2.1), a different fact with a different remedy.
        """
        with self._lock:
            if self._closing:
                raise DispatchError("session_busy", "runtime is closing")
            if run.session_id in self._model_operations:
                raise self._model_refusal(run.session_id, "model_change_in_progress")
            state = self._model_states.get(run.session_id)
            if state is not None:
                try:
                    require_ready(state, expected)
                except ModelSelectionError as exc:
                    raise self._model_refusal(run.session_id, exc.reason) from exc
            elif expected is not None:
                raise self._model_refusal(run.session_id, "selection_required")
            live = self._runs.get(run.run_id)
            if live is not None:
                raise RunInFlightError(live.session_id, live.run_id, scope="run_id")
            for other in self._runs.values():
                if other.session_id == run.session_id:
                    raise RunInFlightError(other.session_id, other.run_id, scope="session")
            self._runs[run.run_id] = run
            self._latest_runs[run.session_id] = run.run_id
            self._bind_run_session(run.run_id, run.session_id)
            if answerer is not None:
                self._answerers[run.run_id] = answerer

    def _bind_run_session(self, run_id: str, session_id: str) -> None:
        """Remember which session a run belongs to (caller holds ``_lock``)."""
        self._run_sessions[run_id] = session_id
        self._run_sessions.move_to_end(run_id)
        while len(self._run_sessions) > _RUN_SESSION_BINDINGS_MAX:
            self._run_sessions.popitem(last=False)

    def _revoke_cam_locked(self, run_id: str) -> str:
        """Fence future registration and stop its current owner; caller holds _lock.

        Set the existing run's latch BEFORE fallible persistence. Missing run
        membership already denies registration; no unbounded tombstones needed.
        The token retains commit/cancel authority: a committed result stays so.
        """
        run = self._runs.get(run_id)
        if run is not None:
            run.cam_revoked = True
        token = self._cam_tokens.get(run_id)
        if token is not None:
            return token.cancel()
        return "already_committed" if run_id in self._cam_committed else "no_active_cam"

    def cancel(self, run_id: str) -> str:
        """Request cancellation of a run (aborts only its stream + tool children).

        Safe to call from daemon threads at any time: after :meth:`close` it
        is a quiet no-op instead of a write through a closed store.
        """
        with self._teardown_lock:
            if self._closing or self._closed:
                return "closed"
            with self._lock:
                cam_status = self._revoke_cam_locked(run_id)
                accepted = self._admission.request_cancel(run_id)
        self._sup.notify("cancel", {"run_id": run_id})
        return cam_status if accepted else "already_terminal"

    def history_page(
        self, session_id: str, cursor: str | None = None, after: str | None = None
    ) -> dict[str, Any]:
        """Fetch one normalized, high-water-frozen page of a session's history.

        Opaque tokens and event identities pass through unmodified. Explicitly
        run-linked outcomes are reconciled with durable admission evidence;
        all other sidecar metadata flows through untouched.

        ``after`` is §2.8(5)'s tail read: freeze a new mark now and start at the
        ordinal the token names, so a client that already holds a walked prefix
        can read what was recorded since instead of re-walking the session.
        Forwarded only when present, so an older staged sidecar sees the params
        it always saw. Both together is refused at the HTTP boundary
        (``invalid_cursor``, §2.4) rather than here, where one would silently win.
        """
        params: dict[str, Any] = {"session_id": session_id}
        if cursor is not None:
            params["cursor"] = cursor
        if after is not None:
            params["after"] = after
        page = self._call_for_session("history.page", params, session_id=session_id)
        # Outcome metadata can change without any event ordinal changing. The
        # sidecar carries explicit linkage; never infer it from text or tools.
        for prompt in page.get("user_prompts", []):
            rid = prompt.get("run_id")
            if not isinstance(rid, str):
                continue
            terminal = self._admission.get_terminal(rid)
            if terminal is not None:
                state = str(terminal.state)
                outcome = {"state": "error" if state == "failed" else state}
                if isinstance(terminal.data, dict):
                    reason = terminal.data.get("error") or terminal.data.get("reason")
                    if isinstance(reason, str):
                        outcome["message"] = reason
                prompt["outcome"] = outcome
            else:
                with self._lock:
                    if rid in self._runs:
                        prompt.pop("outcome", None)
        return page

    # -- py.* request handling (sidecar -> python) -------------------------

    def _on_py_request(self, method: str, params: dict[str, Any]) -> Any:
        """Answer one ``py.*`` request. Runs on a supervisor **pool worker**.

        It used to run inline on the supervisor's single reader thread, and the
        wrapper's whole job was to raise a "do not call the sidecar from here"
        flag for everything underneath. J-agent-wiring-13 moved dispatch onto a
        bounded pool, so a handler may now issue ``Supervisor.call`` — which is
        what makes a real delegation and the ``query_snapshot`` vision child
        possible at all — and the flag is gone with the deadlock it described.
        """
        return self._route_py_request(method, params)

    def _route_py_request(self, method: str, params: dict[str, Any]) -> Any:
        if method == "py.tool_dispatch":
            return self._handle_tool_dispatch(params)
        if method == "py.ask_user":
            return self._handle_ask_user(params)
        if method == "py.admission_capacity":
            return {"capacity": self._admission.capacity()}
        if method == "py.delegate":
            return self._handle_delegate(params)
        raise ProtocolError(ErrorCode.METHOD_NOT_FOUND, f"unhandled py request: {method}")

    def _handle_delegate(self, params: dict[str, Any]) -> Any:
        """Route the sidecar's ``py.delegate`` into the one dispatcher (B-3).

        ``delegate_part_agent`` is the single model-visible tool that does NOT
        arrive over ``py.tool_dispatch``: ``agent/src/tools/proxy.ts`` special-
        cases it onto its own method so the sidecar can hold the parent turn
        open. That is why a Stage-2A placeholder here — an unconditional
        ``{"status": "rejected", "reason": "no_run_slot", "part_session_id":
        None}`` — was never reached by any dispatcher test: it shadowed the real
        ``_delegate`` entirely, and it was both illegal (an optional property
        present as ``null`` fails the committed schema in both validators, so
        the model read "result from delegate_part_agent failed its result
        schema") and untrue (no slot was ever contended).

        The wire params carry no ``session_id`` of their own — the trusted
        invocation is the only place the calling session is named — so the
        principal is resolved from there, and an unrecognized session is a
        protocol error rather than a silent orchestrator.
        """
        raw_inv = cast("dict[str, Any]", params.get("invocation") or {})
        session_id = str(raw_inv.get("session_id", ""))
        with self._lock:
            principal = self._principals.get(session_id)
        if principal is None:
            raise ProtocolError(
                ErrorCode.INVALID_PARAMS, f"py.delegate from unknown session {session_id!r}"
            )
        arguments: dict[str, Any] = {
            "part": params.get("part"),
            "prompt": params.get("prompt"),
        }
        for optional in ("delivery", "deadline_seconds"):
            if params.get(optional) is not None:
                arguments[optional] = params[optional]
        # The runner is handed the durable row, which stores the prompt's HASH —
        # the WAL never duplicates payload bytes. So the text is registered here,
        # against the same trusted-invocation key the row carries verbatim, and
        # the runner reads it back (J-agent-wiring-6). Registered before the
        # dispatch, because a synchronous delegation runs the child *inside* it.
        #
        # And forgotten in a ``finally``, on EVERY exit, because the registry is
        # an unbounded dict and the prompt is model-authored text bounded only by
        # ``PROMPT_MAX_UTF8_BYTES``. Only one of the dispatcher's exits ever
        # reaches the runner that forgets for itself; the two early ones — a
        # rejection (unknown part, prompt too large, gate refusal) and a
        # ``follow_up`` delivery, which returns the queued row without running
        # anything — reach no runner at all, so a model looping on
        # ``invalid_part`` would grow this process without limit. Forgetting
        # here is safe for the synchronous case precisely because that runner
        # executes INSIDE ``dispatch`` on this thread: by the time the call
        # returns the prompt has already been consumed.
        #
        # A ``follow_up`` row therefore keeps no text in this process, which is
        # correct today and is the reason to say so: nothing in this bridge ever
        # runs a queued row (``ToolDispatcher._delegate`` returns before it
        # reaches a runner), and a future coordinator that does must re-derive
        # the prompt from its own record rather than from this cache.
        prompt = params.get("prompt")
        invocation_key = Invocation.from_params(session_id, raw_inv).op_id
        if isinstance(prompt, str):
            self._delegation_prompts.remember(invocation_key, prompt)
        try:
            return self._dispatcher.dispatch(
                principal,
                {
                    "session_id": session_id,
                    "run_id": str(params.get("parent_run_id", "")),
                    "tool": "delegate_part_agent",
                    "arguments": arguments,
                    "invocation": raw_inv,
                },
            )
        finally:
            self._delegation_prompts.forget(invocation_key)

    def _handle_tool_dispatch(self, params: dict[str, Any]) -> Any:
        session_id = str(params.get("session_id", ""))
        with self._lock:
            principal = self._principals.get(session_id)
        if principal is None:
            raise DispatchError(
                "session_busy", f"unknown session {session_id!r}", code=ErrorCode.INVALID_PARAMS
            )
        # J-agent-wiring-13's ordering consequence, handled where the facts are.
        # Two ``py.tool_dispatch`` requests from one sidecar used to be serial by
        # construction (one reader thread ran both, one after the other); with
        # the handler pool they are genuinely concurrent for the first time. Two
        # concurrent *reads* are fine and stay concurrent. A tool the contract
        # declares ``sequential`` is one that writes through the project — the
        # journal, the parameter state, the build store — and those are the ones
        # the HTTP surface already serializes with a lock of its own
        # (``http/app.py``); the model-turn path had none because it could not
        # need one. This lock serializes the MODEL-TURN path across this
        # runtime's sessions; it does not span the HTTP tool route's own
        # ``asyncio.Lock``, so an HTTP ``edit_part`` and a model-turn
        # ``edit_part`` can still overlap (as they could before the pool). The
        # per-project guarantee is the store's CAS and the lease manager, not
        # this lock.
        decl = TOOLS_BY_NAME.get(str(params.get("tool", "")))
        if decl is None or decl.name != "check_program":
            if decl is None or not decl.sequential:
                return self._dispatcher.dispatch(principal, params)
            with self._sequential_lock:
                return self._dispatcher.dispatch(principal, params)
        from hephaestus.core.native_cam_cancel import CamCancellation, scoped
        from opstore.types import AdmissionState

        run_id = str(params.get("run_id", ""))
        token = CamCancellation()
        with self._lock:
            if self._closing:
                raise DispatchError("session_busy", "runtime is closing")
            if run_id:
                run = self._runs.get(run_id)
                if self._run_sessions.get(run_id) != session_id or run is None:
                    raise DispatchError("session_busy", "CAM tool run is not active")
                if run_id in self._cam_tokens:
                    raise DispatchError("session_busy", "CAM tool already active for run")
                if run.cam_revoked or self._admission.get(run_id).state in (
                    AdmissionState.CANCEL_REQUESTED, AdmissionState.TERMINAL
                ):
                    token.cancel()
                # Read failures must not leak a token outside the finally below.
                self._cam_tokens[run_id] = token
        try:
            with scoped(token), self._sequential_lock:
                return self._dispatcher.dispatch(principal, params)
        finally:
            if run_id:
                with self._lock:
                    if self._cam_tokens.get(run_id) is token:
                        del self._cam_tokens[run_id]
                        if token.committed:
                            self._cam_committed[run_id] = True
                            while len(self._cam_committed) > _RUN_SESSION_BINDINGS_MAX:
                                self._cam_committed.popitem(last=False)

    def _handle_ask_user(self, params: dict[str, Any]) -> Any:
        """Ask, then record the answer against the ledger (``VALIDATION.md`` §3).

        A question naming ``requirement_ids`` is a *clarification*: its shape is
        enforced before anyone is asked (2-4 options, each stating its geometric
        consequence), and the answer is written back to those entries by the
        runtime — a committal answer as ``resolution``, a declined or
        non-committal one as ``asked: true`` only, leaving the entry assumed and
        unconfirmed for the §5 review. Neither half depends on the model choosing
        to call ``update_requirement`` afterwards, and neither half is reachable
        that way: both fields are refused on model-facing ledger writes.
        """
        run_id = str(params.get("run_id", ""))
        refusal = question_refusal(params)
        if refusal is not None:
            return refusal
        with self._lock:
            answerer = self._answerers.get(run_id) or self._default_answerer
        if answerer is None:
            raise ProtocolError(
                ErrorCode.INVALID_PARAMS, "no ask_user answerer configured for this run"
            )
        selection = answerer(params)
        recorded = record_answers(self._cad, run_id, params, cast("JSONValue", selection))
        if not recorded:
            return {"selection": selection}
        return {"selection": selection, "recorded": recorded}

    # -- notifications (sidecar -> python) ---------------------------------

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        # The pump owns the bounded client queues and the durable terminal
        # channel; the per-run buffers below serve the synchronous prompt caller.
        if method == "terminal":
            # Fence before the pump's durable write AND acknowledgement. Either
            # can fail; neither failure may reauthorize a queued CAM callback.
            with self._lock:
                self._revoke_cam_locked(str(params.get("run_id", "")))
        self._pump.on_notification(method, params)
        if method == "py.tool_cancel":
            run_id = params.get("run_id")
            session_id = params.get("session_id")
            if isinstance(run_id, str) and isinstance(session_id, str):
                with self._lock:
                    bound = self._run_sessions.get(run_id) == session_id and (
                        run_id in self._runs or run_id in self._cam_tokens
                    )
                    if bound:
                        self._revoke_cam_locked(run_id)
                        with contextlib.suppress(NotFoundError):
                            self._admission.request_cancel(run_id)
        if method == "event":
            self._on_event(params)
        elif method == "terminal":
            self._on_terminal(params)

    def _on_event(self, params: dict[str, Any]) -> None:
        run_id = str(params.get("run_id", ""))
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            return
        # Bounded, and the drop is counted (J-http-limits-4). The pump already
        # has this event — `_on_notification` gives it to the live path first —
        # so what this bound discards is never lost to a socket client.
        run.record(params)
        if run.on_event is not None:
            run.on_event(params)

    def _on_terminal(self, params: dict[str, Any]) -> None:
        """Record the terminal for the synchronous caller (the pump made it durable)."""
        run_id = str(params.get("run_id", ""))
        self._sup.untrack_run(run_id)
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                winner = self._admission.get_terminal(run_id)
                run.terminal = (
                    dict(params)
                    if winner is None
                    else {
                        "run_id": run_id,
                        "terminal_id": winner.terminal_id,
                        "state": str(winner.state),
                        "payload": winner.data,
                    }
                )
            if run_id in self._detached_runs:
                self._detached_runs.discard(run_id)
                self._runs.pop(run_id, None)
                self._answerers.pop(run_id, None)
                release_run_request_text(run_id)

    def _ack_terminal(self, run_id: str, terminal_id: str) -> None:
        """Pump callback: the terminal is durable — name it back to the sidecar."""
        self._sup.notify("terminal.ack", {"run_id": run_id, "terminal_id": terminal_id})

    def _backpressure_cancel(self, run_id: str) -> None:
        """Pump callback: a client queue overflowed past coalescing — cancel the run."""
        with self._lock:
            self._revoke_cam_locked(run_id)
        self._sup.notify("cancel", {"run_id": run_id})

    def _on_process_loss(self, event: ProcessLossEvent) -> None:
        """Mark generic tracked runs interrupted when the sidecar is lost.

        J-build-state-2. The ``continue`` is deliberate and is the reason this
        loop catches at all: one run whose terminal cannot be written must not
        cost the *other* tracked runs theirs. What changed is which failures are
        expected and what happens to the rest.

        Two are expected and stay silent, because both mean the row is already
        in the state this loop wants it in: ``NotFoundError`` — a run this
        runtime never admitted, so there is no admission row to terminate — and
        ``TerminalConflictError`` — another writer won the race the
        ``get_terminal`` guard above is already testing for. Anything else (a
        busy database, a full disk, a corrupted state file) leaves the run with
        **no** terminal and its admission slot occupied, which is precisely the
        "job appearing live forever" the digest forbids; it is recorded as
        archived evidence on the supervisor's restart list, naming the run.
        Recorded, not repaired: the next startup reconstruction is what repairs
        it, and pretending here to have written a terminal would be the same
        silence with an extra step.

        The acknowledgement gets the same treatment: an insert that succeeds
        followed by an ack that fails is a distinct state (the terminal exists,
        the slot is still held) that only the next start resolves.
        """
        with self._lock:
            # Fence every affected run before any fallible durable recovery.
            # A failed read/write for one run must not abandon the other owners.
            for run_id in event.tracked_run_ids:
                self._revoke_cam_locked(run_id)
        for run_id in event.tracked_run_ids:
            with self._lock:
                try:
                    existing = self._admission.get_terminal(run_id)
                except Exception as exc:
                    self._record_recovery_fault(run_id, "read", exc, event)
                    continue
                if existing is not None:
                    continue
                terminal_id = f"interrupted:{run_id}"
                try:
                    self._admission.ingest_terminal(
                        run_id,
                        terminal_id,
                        TerminalState.INTERRUPTED,
                        {"reason": "interrupted"},
                    )
                except (NotFoundError, TerminalConflictError):
                    continue
                except Exception as exc:
                    self._record_recovery_fault(run_id, "terminal", exc, event)
                    continue
                try:
                    self._admission.acknowledge(run_id, terminal_id)
                except Exception as exc:
                    self._record_recovery_fault(run_id, "acknowledge", exc, event)

    def _record_recovery_fault(
        self, run_id: str, stage: str, exc: BaseException, event: ProcessLossEvent
    ) -> None:
        """Archive one recovery-path fault; never raise out of the recovery hook.

        The supervisor's ``_fire_recovery`` suppresses whatever this hook throws
        — correctly, since a recovery fault must not wedge the restart path —
        so raising from here would restore the silence this records away.
        """
        with contextlib.suppress(Exception):
            self._sup.record_recovery_fault(
                run_id=run_id,
                detail=f"{stage}: {type(exc).__name__}: {exc}",
                generation=event.restart_generation,
            )

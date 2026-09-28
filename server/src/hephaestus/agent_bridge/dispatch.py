"""``py.tool_dispatch``: session-principal authz -> core call -> idempotent result.

The sidecar sends ``py.tool_dispatch {session_id, run_id, tool, arguments,
invocation}``; this module resolves it against a bound session **principal**:

1. **Profile availability.** A tool is only dispatchable by a session whose
   profile is in ``ToolDecl.profiles`` (orchestrator-only tools — delegation,
   ``edit_globals``/``read_globals``, the project-check family — reject
   part/quick-edit sessions with ``scope_denied``).
2. **Object scope.** A part / quick-edit session is bound to one normalized part
   id; any tool addressing a *different* part — by ``name``, by ``part``, or by a
   cross-part ``"<part>/<selector>"`` measurement selector — as well as a nameless
   ``scope="project"`` ``set_params`` / ``run_checks``, is ``scope_denied``
   (digest §2). The orchestrator addresses every part.
3. **Core routing.** File-CRUD tools go through
   :class:`~hephaestus.core.project_store.store.ProjectStore`; everything
   geometric, parametric, check-related, artifact-related or export-related goes
   through :class:`~hephaestus.agent_bridge.cad_ops.CadOps`; the delegation
   family goes through :class:`~hephaestus.agent_bridge.delegation.DelegationService`;
   ``query_snapshot`` goes through
   :class:`~hephaestus.agent_bridge.query_snapshot.QuerySnapshotService`; the
   registry family (skills / parts store / materials) goes through
   :class:`~hephaestus.core.registry.RegistryOps` over hash-pinned registries.

Every mutation family is idempotent on the **trusted invocation id** via opstore
opkeys: a retry of a committed write replays the recorded outcome, and a
same-id/different-payload presentation is a hard mismatch
(``KeyPayloadMismatchError`` for the file/param WAL, ``key_payload_mismatch`` for
the export and delegation WALs). Two families resolve a retry to a *discriminated
result* rather than a replay, because their compare-and-swap gate runs in front of
an idempotency key owned by ``hephaestus.core``: an ``edit_part``/``write_part``
retry returns ``conflict`` with the live hash it wrote itself, and a project-check
retry returns ``already_exists`` (create) or ``conflict(kind="stale_hash")``
(edit). Neither duplicates work nor discards bytes — the caller reconciles from
the returned live hash — and ``edit_globals`` claims its key *before* the CAS
precisely so it replays ``applied`` instead.

Authz / capability / not-implemented failures raise :class:`DispatchError` (a
:class:`~hephaestus.agent_bridge.protocol.ProtocolError` subclass carrying a
stable ``reason``); the supervisor maps it to a JSON-RPC error frame, and the
sidecar proxy turns recognized ``capability_not_available`` /
``image_model_required`` codes into discriminated tool results.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast, runtime_checkable

from hephaestus.contract.tools_decl import (
    IDENT_PATTERN,
    READ_ARTIFACT_PAGE_MAX,
    TOOLS_BY_NAME,
    ToolDecl,
)
from hephaestus.core.errors import (
    AddressingError,
    HephaestusError,
    IncoherentProjectSnapshotError,
    ValidationError,
)
from hephaestus.core.part_templates import BLANK_TEMPLATES
from hephaestus.core.project_store.layout import ProjectLayout
from hephaestus.core.project_store.store import (
    SNAPSHOT_ARTIFACT_KIND,
    SNAPSHOT_REF_PREFIX,
    ProjectStore,
    WriteConflictError,
)
from hephaestus.core.registry import TEXT_MAX_LINES, RegistryError, RegistryOps
from opstore.errors import BusyError, NotFoundError
from opstore.types import TerminalState

from .cad_ops import (
    CadOpError,
    CadOps,
    ParamConflict,
    active_run,
    check_template,
    clarification_gate,
    inherit_run_request_text,
)
from .cad_ops._base import (
    CHECK_SNAPSHOT_KIND,
    attempted_snapshot,
    conflict_payload,
    near_misses,
    numbered_source,
    page_source,
    paging_fields,
)
from .delegation import (
    DEADLINE_DEFAULT_S,
    DelegationError,
    DelegationPhase,
    DelegationRow,
    DelegationService,
    Delivery,
    Rejected,
    RejectionReason,
)
from .limits import LimitError, enforce_max_utf8_bytes
from .protocol import ErrorCode, ProtocolError
from .query_snapshot import (
    BudgetLedger,
    QuerySnapshotError,
    QuerySnapshotService,
    RenderBundle,
    SnapshotCaller,
    SnapshotUsage,
)

__all__ = [
    "BLANK_TEMPLATES",
    "CAD_TOOLS",
    "DELEGATION_TOOLS",
    "DISPATCH_REFUSAL_REASONS",
    "MUTATION_TOOLS",
    "NOT_IMPLEMENTED_TOOLS",
    "REGISTRY_TOOLS",
    "REVIEWER_PROFILE",
    "STORE_TOOLS",
    "DelegationRunner",
    "DispatchError",
    "Invocation",
    "Principal",
    "SnapshotAvailability",
    "ToolDispatcher",
]

#: The VALIDATION.md §5 termination-review profile: project-wide reads only.
REVIEWER_PROFILE: str = "reviewer"

#: Refusal tokens originated directly by this dispatcher. Exceptions translated
#: from lower layers retain those layers' declared vocabularies and are not
#: duplicated here. A source-walking drift test holds every literal
#: ``DispatchError`` construction equal to this set.
DISPATCH_REFUSAL_REASONS: frozenset[str] = frozenset(
    {
        "already_exists",
        "ambiguous_edit",
        "build_failed",
        "incoherent_project_snapshot",
        "invalid_cursor",
        "invalid_params",
        "invalid_part",
        "not_implemented",
        "scope_denied",
        "unknown_tool",
    }
)

#: Tools whose result never re-does work: idempotency-contract members.
MUTATION_TOOLS: frozenset[str] = frozenset(
    name for name, decl in TOOLS_BY_NAME.items() if decl.idempotent
)

#: Registry-backed tools: contextual skills/materials and the executable parts
#: store, served from hash-pinned registries through :class:`RegistryOps`.
REGISTRY_TOOLS: frozenset[str] = frozenset(
    {"load_skill", "list_skills", "search_parts_store", "instance_store_part", "search_materials"}
)

#: Everything ``py.tool_dispatch`` deliberately does NOT route into the core.
#: ``ask_user`` never reaches this method at all — the sidecar proxy sends it as
#: ``py.ask_user`` so the run can suspend on the human answer.
NOT_IMPLEMENTED_TOOLS: frozenset[str] = frozenset({"ask_user"})

#: The routing table, as four disjoint families (the audit test asserts that
#: these plus :data:`NOT_IMPLEMENTED_TOOLS` exactly cover the declared surface).
STORE_TOOLS: frozenset[str] = frozenset(
    {"read_part", "create_part", "edit_part", "write_part", "read_globals"}
)
CAD_TOOLS: frozenset[str] = frozenset(
    {
        "build_part",
        "inspect_part",
        "set_params",
        "edit_globals",
        "list_project_checks",
        "create_project_check",
        "read_project_check",
        "edit_project_check",
        "measure",
        # COMPARE.md §2 — read-only, freely retryable, stores nothing.
        "compare_solids",
        # MESH_INGEST.md §7.2 — the same terms against a scan target, and the
        # one new tool of the whole stage.
        "compare_to_scan",
        "run_checks",
        "record_requirements",
        "read_requirements",
        "update_requirement",
        # ASSEMBLY.md §3 — the constraint quartet. Model-writable (declaring is
        # cheap, reversible and measured), but never erasing: a withdrawal is a
        # new generation carrying its reason.
        "declare_constraint",
        "update_constraint",
        "read_constraints",
        "check_assembly",
        # KINEMATICS.md §6 (Stage 9A/9B) — the joint, pose and motion-check
        # quartets plus check_motion, on the 8C quartet decision unchanged:
        # model-writable because declaring is cheap, reversible and measured,
        # never erasing.
        "declare_joint",
        "update_joint",
        "read_joints",
        "declare_pose",
        "update_pose",
        "read_poses",
        "declare_motion_check",
        "update_motion_check",
        "read_motion_checks",
        "check_motion",
        # KINEMATICS.md §5/§6 (Stage 9C) — the coupling triplet, same decision.
        "declare_coupling",
        "update_coupling",
        "read_couplings",
        # SOLVER.md §11 (Stage 13A) — the pose solver. Part AND orchestrator on
        # the 8C quartet rationale: cheap, reversible, and measured against
        # geometry the model did not choose. It is the one tool here that is
        # not even reversible-because-writable — it writes NOTHING at all.
        "solve_pose",
        # SOLVER.md §11 (Stage 13B) — the placement proposer and the proposal
        # reader. Both route to CadOps; which PROFILES may call them is a
        # separate decision the declaration carries (`propose_placement` is
        # orchestrator-only, because it reasons across parts and spends a
        # project-scoped budget; `read_proposals` is on both, for the reason
        # every 8C/9A read tool is: generational state is honest only if every
        # generation stays readable). Neither applies anything.
        "propose_placement",
        "read_proposals",
        # CAM.md §3/§9 (Stage 14B) — the five declared-state quartet families,
        # on the 8C quartet decision unchanged: model-writable because
        # declaring is cheap, reversible, generational and measured against
        # geometry the model did not choose; never erasing. There is NO
        # emission tool in this table or anywhere else (§1.4): emission is an
        # operator CLI verb, deferred to 14D under the D2 mandate.
        "declare_setup",
        "update_setup",
        "read_setups",
        "declare_stock",
        "update_stock",
        "read_stock",
        "declare_fixture",
        "update_fixture",
        "read_fixtures",
        "declare_wcs",
        "update_wcs",
        "read_wcs",
        "declare_operation",
        "update_operation",
        "read_operations",
        # CAM.md §5.9/§9 (Stage 14C) — the one CAM measuring verb: simulate
        # and verify. It writes no file and returns no program text; emission
        # stays an operator CLI verb deferred to 14D (§1.4).
        "check_program",
        "read_artifact",
        # INGEST.md §2 — read-only, freely retryable. There is deliberately no
        # `add_reference`: registration is operator-side, so the model's only
        # relationship with references/ is reading them.
        "list_references",
        "read_reference",
        "export_part",
        "query_snapshot",
        "run_dfm",
        "generate_drawing",
        "generate_doc",
    }
)
DELEGATION_TOOLS: frozenset[str] = frozenset(
    {"delegate_part_agent", "get_delegation_status", "cancel_delegation"}
)

# Re-export: the table lives in hephaestus.core.part_templates so `heph part
# create` writes the same bytes as create_part without importing this module.

_IDENT_RE = re.compile(IDENT_PATTERN)

#: Selector-bearing arguments whose ``"<part>/<selector>"`` prefix addresses a part.
_SELECTOR_FIELDS: tuple[str, ...] = ("a", "b")

#: ``compare_solids`` target prefix naming another part (COMPARE.md §2).
_PART_TARGET_PREFIX: str = "part:"

#: Tools whose ``name`` argument is NOT a part id, so object-scope enforcement
#: must not read it as one: a skill name, and (INGEST.md §2) a reference name.
_NON_PART_NAME_TOOLS: frozenset[str] = frozenset(
    {"load_skill", "read_reference", "list_references"}
)


class DispatchError(ProtocolError):
    """A dispatch-layer refusal; ``reason`` is a stable machine token."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        code: int = ErrorCode.INVALID_PARAMS,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message)
        self.reason = reason
        self.data: dict[str, Any] = {"reason": reason, **(data or {})}


@runtime_checkable
class DelegationRunner(Protocol):
    """Executes an admitted child delegation to its single durable terminal.

    Injected by the session/workflow integration (it owns part sessions and the
    sidecar); the delegation *state machine* itself lives in
    :mod:`hephaestus.agent_bridge.delegation`. When no runner is configured a
    synchronous ``delivery="prompt"`` delegation cannot execute, so the dispatcher
    finalizes it as exactly one ``interrupted`` terminal rather than inventing a
    completion.
    """

    def run(self, service: DelegationService, row: DelegationRow) -> None: ...


@dataclass(frozen=True)
class Invocation:
    """Trusted invocation metadata; the idempotency key is derived, never model-set."""

    session_id: str
    entry_id: str
    ordinal: int
    provider_call_id: str

    @classmethod
    def from_params(cls, session_id: str, raw: dict[str, Any] | None) -> Invocation:
        raw = raw or {}
        return cls(
            session_id=str(raw.get("session_id", session_id)),
            entry_id=str(raw.get("entry_id", "")),
            ordinal=int(raw.get("ordinal", 0)),
            provider_call_id=str(raw.get("provider_call_id", "")),
        )

    @property
    def op_id(self) -> str:
        """Stable idempotency raw id: unique across distinct persisted entries.

        Repeated provider ids (``call_0`` across entries) stay distinct because
        the persisted entry id and ordinal are part of the key.
        """
        return f"{self.session_id}|{self.entry_id}|{self.ordinal}|{self.provider_call_id}"


@dataclass(frozen=True)
class Principal:
    """The session identity a dispatch is authorized against."""

    session_id: str
    profile: str  # "part" | "orchestrator" | "quick_edit" | "reviewer"
    part: str | None  # bound part id for part/quick_edit; None for orchestrator/reviewer

    @property
    def is_orchestrator(self) -> bool:
        return self.profile == "orchestrator"

    @property
    def is_reviewer(self) -> bool:
        """VALIDATION.md §5: project-wide *read-only* termination reviewer."""
        return self.profile == REVIEWER_PROFILE


class _NullLedger:
    """Charges nothing (the budget ledger is owned by the session service)."""

    def charge(self, run_id: str, usage: SnapshotUsage) -> None:
        return None


@runtime_checkable
class SnapshotAvailability(Protocol):
    """A :class:`SnapshotCaller` that can say it is *temporarily* unreachable.

    Being configured and being usable are different facts. ``app.py``'s caller
    reaches the vision child over the supervisor, which a ``py.*`` handler may
    not do from the reader thread it is occupying — so the same object is usable
    from an HTTP tool route and not from a model turn, in the same process, at
    the same moment. Optional: a caller that is always usable (a test double, a
    future in-process provider) simply does not implement it.
    """

    def unavailable(self) -> str | None: ...


class _CadBundlePreparer:
    """Adapts :class:`CadOps` render-bundle preparation to the snapshot service."""

    def __init__(self, cad: CadOps, name: str, views: tuple[str, ...], artifact_ref: str | None):
        self._cad = cad
        self._name = name
        self._views = views
        self._artifact_ref = artifact_ref

    def prepare(self, run_id: str, question: str, image_refs: tuple[str, ...]) -> RenderBundle:
        bundle = self._cad.render_bundle(self._name, self._views, self._artifact_ref)
        images_raw = bundle.get("images")
        refs: list[str] = []
        payloads: list[bytes] = []
        if isinstance(images_raw, list):
            for entry in cast("list[Any]", images_raw):
                if not isinstance(entry, dict):
                    continue
                record = cast("dict[str, Any]", entry)
                ref = record.get("render_artifact_ref")
                png = record.get("png")
                if isinstance(ref, str):
                    refs.append(ref)
                if isinstance(png, str):
                    payloads.append(bytes.fromhex(png))
        return RenderBundle(image_refs=tuple(refs), images=tuple(payloads))


def _is_illegal_part_name(layout: ProjectLayout, name: str) -> bool:
    """Is ``name`` outside the part-name grammar at all (not merely absent)?

    Asks the layout rather than re-stating its regex: ``part_path`` is where the
    grammar is defined, and a second copy here would be a second answer to
    "what is a legal part name" the day the first one changes.
    """
    try:
        layout.part_path(name)
    except ValidationError:
        return True
    return False


class ToolDispatcher:
    """Authz + idempotent core routing for one project's ``py.tool_dispatch``."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        cad: CadOps | None = None,
        delegation: DelegationService | None = None,
        delegation_runner: DelegationRunner | None = None,
        snapshot_caller: SnapshotCaller | None = None,
        budget_ledger: BudgetLedger | None = None,
        registry: RegistryOps | None = None,
        registry_unavailable: str | None = None,
    ) -> None:
        self._store = store
        self._cad = cad
        self._registry = registry
        #: Why ``registry`` is absent, when a runtime tried to open one and
        #: could not (a drifted Merkle pin, a missing tree). Carried so the five
        #: registry tools refuse with the *reason* instead of a bare "not wired
        #: in this runtime", which is indistinguishable from "this build has no
        #: registries" and sends the operator looking in the wrong place.
        self._registry_unavailable = registry_unavailable
        self._delegation = delegation
        self._delegation_runner = delegation_runner
        self._snapshot_caller = snapshot_caller
        self._ledger: BudgetLedger = budget_ledger or _NullLedger()

    # -- runtime-bound capabilities ----------------------------------------

    def bind_runtime(
        self,
        *,
        snapshot_caller: SnapshotCaller | None = None,
        delegation_runner: DelegationRunner | None = None,
    ) -> None:
        """Attach the two capabilities that need a **live sidecar** (B-2).

        Everything else the dispatcher routes is decided from the project on
        disk and its opstore, so :func:`~hephaestus.agent_bridge.wiring.build_dispatcher`
        can construct it before any child process exists. These two cannot be:
        the ``query_snapshot`` vision child and the delegation coordinator both
        run a *session*, which only exists once ``Supervisor.start`` has
        succeeded. Separating them from the constructor is what lets one
        construction serve all three shipped runtimes — ``heph mcp`` has no
        sidecar and simply never calls this, so those two families keep their
        honest refusals there rather than pretending to a capability the
        process does not have.

        Idempotent per capability and additive: ``None`` leaves what is already
        bound in place, so a re-bind after a manifest reload (``http/runtime.py``
        ``reload_manifest``) cannot silently drop a live capability.
        """
        if snapshot_caller is not None:
            self._snapshot_caller = snapshot_caller
        if delegation_runner is not None:
            self._delegation_runner = delegation_runner

    # -- entry point -------------------------------------------------------

    def dispatch(self, principal: Principal, params: dict[str, Any]) -> Any:
        """Handle one ``py.tool_dispatch`` request; returns the tool result."""
        tool_name = str(params.get("tool", ""))
        decl = TOOLS_BY_NAME.get(tool_name)
        if decl is None:
            raise DispatchError(
                "unknown_tool", f"no such tool: {tool_name!r}", code=ErrorCode.METHOD_NOT_FOUND
            )
        arguments: dict[str, Any] = dict(params.get("arguments") or {})
        invocation = Invocation.from_params(principal.session_id, params.get("invocation"))
        run_id = str(params.get("run_id", ""))
        self._authorize(principal, decl, arguments)
        try:
            # INTERFACE.md §7A.4/§19.23: the run this call belongs to is the
            # scope ``CadOps.request_text`` answers in. Entered HERE — the one
            # dispatcher every tool rides (mission rule 6) — so no op has to
            # remember to ask, and two overlapping turns cannot read each
            # other's request. An absent run id (an HTTP tool route, MCP) scopes
            # nothing and leaves the ops object's own text in force.
            with active_run(run_id):
                return self._route(principal, decl, arguments, invocation, run_id)
        except ParamConflict as exc:
            # A stale expected_state_hash is a discriminated *result*, not an error.
            return {
                "effective": dict(exc.current.values),
                "rejected": [],
                "stale_parts": [],
                "conflict": {
                    "current_state_hash": exc.current.state_hash,
                    "current_values": dict(exc.current.values),
                },
            }
        except CadOpError as exc:
            raise DispatchError(
                exc.reason,
                exc.message,
                data={
                    **({"code": exc.reason} if exc.reason == "capability_not_available" else {}),
                    **dict(exc.data),
                },
            ) from exc
        except RegistryError as exc:
            # Registry refusals are already typed (unknown_skill, invalid_params,
            # generator_failed, sandbox_denied, registry_integrity, ...); the
            # capability code rides through so the proxy discriminates it.
            raise DispatchError(
                exc.reason,
                exc.message,
                data={
                    **({"code": exc.reason} if exc.reason == "capability_not_available" else {}),
                    **dict(exc.data),
                },
            ) from exc
        except AddressingError as exc:
            # RC-4 / J-http-envelope-4: re-raise the code the ENGINE set. This
            # handler used to rewrite every addressing miss — a bad part
            # prefix, a bad anchor, a bad `focus` — into `invalid_part`,
            # discarding `exc.code`, so `POST /parts/{part}/inspect` with a
            # focus matching nothing answered "the part is invalid" about a
            # part that is fine. `http/errors.py` keeps a row for the correct
            # reason with a comment saying flattening it would make a clause
            # untestable, and the flattening was happening one layer below
            # where that comment is written. The candidates ride through
            # unchanged, so a client that renders them is unaffected.
            raise DispatchError(
                exc.code, exc.message, data={"candidates": list(exc.candidates)}
            ) from exc
        except IncoherentProjectSnapshotError as exc:
            raise DispatchError("incoherent_project_snapshot", exc.message) from exc
        except ValidationError as exc:
            # J-http-envelope-4's third clause, and the last hole in this
            # handler. `ProjectLayout.part_path` refuses a name that is not a
            # python identifier with a `ValidationError`, which nothing here
            # caught — so `read_part(name="Not A Legal Name!!")` left the
            # dispatcher as a raw engine exception, past every envelope the
            # tool surface, MCP and HTTP share.
            #
            # INTERFACE.md §2.4's settled vocabulary decides the reason: a
            # SYNTACTICALLY illegal part name is `invalid_part` (the name itself
            # is the fault), a legal name the project lacks is an addressing
            # miss, and a selector *inside* a part is `addressing_error`. The
            # legality test is the layout's own — re-running it here rather than
            # matching on the message keeps one definition of what a part name
            # is. Every other contract failure that reaches this far is
            # `invalid_params`, which is what `_inspect_part`'s local handler
            # has always answered and is still a named refusal rather than a
            # traceback.
            name = arguments.get("name")
            if isinstance(name, str) and _is_illegal_part_name(self._store.layout, name):
                raise DispatchError("invalid_part", exc.message) from exc
            raise DispatchError("invalid_params", exc.message) from exc

    # -- authorization -----------------------------------------------------

    def _authorize(self, principal: Principal, decl: ToolDecl, arguments: dict[str, Any]) -> None:
        if principal.profile not in decl.profiles:
            raise DispatchError(
                "scope_denied",
                f"tool {decl.name!r} is not available to a {principal.profile} session",
            )
        if principal.is_orchestrator:
            return  # orchestrator addresses every part / project scope
        if principal.is_reviewer:
            # VALIDATION.md §5: the reviewer reads the whole project (it judges
            # every part) and may change none of it. The generated `reviewer`
            # tool profile already excludes mutation and delegation; this is the
            # second, independent enforcement of the same rule, so a future
            # profiles= edit cannot silently hand the reviewer a write.
            if decl.name in MUTATION_TOOLS or decl.name in DELEGATION_TOOLS:
                raise DispatchError(
                    "scope_denied",
                    f"tool {decl.name!r} mutates or delegates; a reviewer session may do neither",
                )
            return
        bound = principal.part
        if bound is None:
            raise DispatchError("scope_denied", f"{principal.profile} session has no bound part")
        # Nameless project-scope operations are orchestrator-only.
        if decl.name in {"set_params", "run_checks"} and arguments.get("scope") == "project":
            raise DispatchError(
                "scope_denied",
                f"{decl.name} scope='project' is not available to a part session",
            )
        for addressed in self._addressed_parts(decl, arguments):
            if addressed != bound:
                raise DispatchError(
                    "scope_denied",
                    f"{principal.profile} session bound to {bound!r} may not address {addressed!r}",
                )

    @staticmethod
    def _addressed_parts(decl: ToolDecl, arguments: dict[str, Any]) -> list[str]:
        """Part ids the arguments address (for object-scope enforcement)."""
        parts: list[str] = []
        name = arguments.get("name")
        if isinstance(name, str) and name and decl.name not in _NON_PART_NAME_TOOLS:
            parts.append(name)
        part = arguments.get("part")
        if isinstance(part, str) and part:
            parts.append(part)
        if decl.name == "compare_solids":
            # COMPARE.md §2: a "part:<name>" target addresses that part, so a
            # bound session may not reach another part through it. An
            # "import:<path>" target addresses no part — confinement for it is
            # the INGEST.md §1 walk, one layer down.
            target = arguments.get("target")
            if isinstance(target, str) and target.startswith(_PART_TARGET_PREFIX):
                name = target[len(_PART_TARGET_PREFIX) :]
                if _IDENT_RE.match(name):
                    parts.append(name)
        if decl.name == "measure":
            # A cross-part "<part>/<selector>" resolves outside a bound session.
            for field in _SELECTOR_FIELDS:
                selector = arguments.get(field)
                if not isinstance(selector, str) or "/" not in selector:
                    continue
                prefix = selector.split("/", 1)[0]
                if _IDENT_RE.match(prefix):
                    parts.append(prefix)
        return parts

    # -- routing -----------------------------------------------------------

    def _route(
        self,
        principal: Principal,
        decl: ToolDecl,
        arguments: dict[str, Any],
        invocation: Invocation,
        run_id: str,
    ) -> Any:
        store_handler = {
            "read_part": self._read_part,
            "create_part": self._create_part,
            "edit_part": self._edit_part,
            "write_part": self._write_part,
            "read_globals": self._read_globals,
        }.get(decl.name)
        if store_handler is not None:
            return store_handler(arguments, invocation)
        if decl.name in NOT_IMPLEMENTED_TOOLS:
            raise DispatchError(
                "not_implemented",
                f"{decl.name!r} is not routed through py.tool_dispatch in this runtime",
                code=ErrorCode.METHOD_NOT_FOUND,
            )
        if decl.name in REGISTRY_TOOLS:
            return self._registry_op(decl, arguments)
        if decl.name in DELEGATION_TOOLS:
            return self._delegation_op(decl, arguments, invocation, run_id)
        cad = self._cad
        if cad is None:
            raise DispatchError(
                "not_implemented",
                f"tool {decl.name!r} needs the CAD core, which is not wired in this runtime",
                code=ErrorCode.METHOD_NOT_FOUND,
            )
        cad_handler = {
            "build_part": self._build_part,
            "inspect_part": self._inspect_part,
            "set_params": self._set_params,
            "edit_globals": self._edit_globals,
            "list_project_checks": self._list_project_checks,
            "create_project_check": self._create_project_check,
            "read_project_check": self._read_project_check,
            "edit_project_check": self._edit_project_check,
            "measure": self._measure,
            "compare_solids": self._compare_solids,
            "compare_to_scan": self._compare_to_scan,
            "run_checks": self._run_checks,
            "record_requirements": self._record_requirements,
            "read_requirements": self._read_requirements,
            "update_requirement": self._update_requirement,
            "declare_constraint": self._declare_constraint,
            "update_constraint": self._update_constraint,
            "read_constraints": self._read_constraints,
            "check_assembly": self._check_assembly,
            "declare_joint": self._declare_joint,
            "update_joint": self._update_joint,
            "read_joints": self._read_joints,
            "declare_pose": self._declare_pose,
            "update_pose": self._update_pose,
            "read_poses": self._read_poses,
            "declare_motion_check": self._declare_motion_check,
            "update_motion_check": self._update_motion_check,
            "read_motion_checks": self._read_motion_checks,
            "check_motion": self._check_motion,
            "declare_coupling": self._declare_coupling,
            "update_coupling": self._update_coupling,
            "read_couplings": self._read_couplings,
            "solve_pose": self._solve_pose,
            "propose_placement": self._propose_placement,
            "read_proposals": self._read_proposals,
            "declare_setup": self._cam_declare("setup"),
            "update_setup": self._cam_update("setup"),
            "read_setups": self._cam_read("setup"),
            "declare_stock": self._cam_declare("stock"),
            "update_stock": self._cam_update("stock"),
            "read_stock": self._cam_read("stock"),
            "declare_fixture": self._cam_declare("fixture"),
            "update_fixture": self._cam_update("fixture"),
            "read_fixtures": self._cam_read("fixture"),
            "declare_wcs": self._cam_declare("wcs"),
            "update_wcs": self._cam_update("wcs"),
            "read_wcs": self._cam_read("wcs"),
            "declare_operation": self._cam_declare("operation"),
            "update_operation": self._cam_update("operation"),
            "read_operations": self._cam_read("operation"),
            "check_program": self._check_program,
            "read_artifact": self._read_artifact,
            "list_references": self._list_references,
            "read_reference": self._read_reference,
            "export_part": self._export_part,
            "query_snapshot": self._query_snapshot,
            "run_dfm": self._run_dfm,
            "generate_drawing": self._generate_drawing,
            "generate_doc": self._generate_doc,
        }.get(decl.name)
        if cad_handler is None:  # pragma: no cover - every declared tool is routed
            raise DispatchError(
                "not_implemented",
                f"tool {decl.name!r} is not wired",
                code=ErrorCode.METHOD_NOT_FOUND,
            )
        return cad_handler(principal, cad, arguments, invocation)

    # -- geometry ----------------------------------------------------------

    def _build_part(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # VALIDATION.md §3: the clarification gate runs BEFORE any geometry, over
        # the ledger's own tags, and refuses with a discriminated result. It is a
        # dispatch-layer rule precisely so no prompt, profile or model choice can
        # route around it — every build path (sidecar, MCP, REST) comes through
        # here. No idempotency key is claimed: the refusal did no work, so the
        # same invocation id may build for real once the assumption is resolved.
        gate = clarification_gate(cad.ledger_state())
        if gate.blocked:
            return gate.to_result()
        raw_params = arguments.get("params")
        params = cast("dict[str, Any]", raw_params) if isinstance(raw_params, dict) else None
        try:
            return cad.build_part(str(arguments["name"]), params, op_id=inv.op_id)
        except AddressingError:
            raise
        except HephaestusError as exc:
            raise DispatchError("build_failed", exc.message) from exc

    def _inspect_part(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        raw_views = arguments.get("views")
        views = (
            [str(v) for v in cast("list[Any]", raw_views)] if isinstance(raw_views, list) else None
        )
        try:
            return cad.inspect_part(
                str(arguments["name"]),
                views=views,
                channel=str(arguments.get("channel", "rgb")),
                mask_mode=str(arguments.get("mask_mode", "solid")),
                section_plane=_opt_str(arguments, "section_plane"),
                explode=float(arguments.get("explode", 0.0)),
                last_good=bool(arguments.get("last_good", False)),
                artifact_ref=_opt_str(arguments, "artifact_ref"),
                focus=_opt_str(arguments, "focus"),
            )
        except AddressingError:
            raise
        except ValidationError as exc:
            raise DispatchError("invalid_params", exc.message) from exc
        except HephaestusError as exc:
            raise DispatchError("build_failed", exc.message) from exc

    # -- parameters --------------------------------------------------------

    def _set_params(
        self, principal: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        scope = str(arguments.get("scope", "part"))
        name = _opt_str(arguments, "name")
        if scope == "project":
            if name is not None:
                raise DispatchError(
                    "invalid_params", "set_params scope='project' must not name a part"
                )
        else:
            name = name or principal.part
            if name is None:
                raise DispatchError("invalid_params", "set_params scope='part' requires a name")
        raw_values = arguments.get("values")
        if not isinstance(raw_values, dict):
            raise DispatchError("invalid_params", "set_params requires a values object")
        values = cast("dict[str, Any]", raw_values)
        try:
            return cad.set_params(
                scope,
                name,
                values,
                expected_state_hash=str(arguments["expected_state_hash"]),
                op_id=inv.op_id,
            )
        except AddressingError:
            raise
        except HephaestusError as exc:
            raise DispatchError("invalid_params", exc.message) from exc

    # -- globals -----------------------------------------------------------

    def _edit_globals(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # The whole discriminated contract (opkey-first CAS, sandbox validation,
        # invalid_overrides vs stale_hash, projection advance) lives in CadOps so
        # the ordering that makes a lost-response retry replay stays in one place.
        return cad.edit_globals(
            expected_hash=str(arguments["expected_hash"]),
            old_str=str(arguments["old_str"]),
            new_str=str(arguments["new_str"]),
            op_id=inv.op_id,
        )

    # -- project checks ----------------------------------------------------

    def _list_project_checks(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        limit = max(1, min(100, int(arguments.get("limit", 100))))
        cursor = _opt_str(arguments, "cursor")
        state = cad.check_state()
        if cursor is None:
            if state.status == "invalid":
                payload: dict[str, Any] = {
                    "status": "invalid_check_generation",
                    "check_set_generation": str(state.generation),
                    "check_set_ref": state.bundle_ref,
                }
                diagnostics = cad.check_diagnostics_ref(state)
                if diagnostics is not None:
                    payload["diagnostics_ref"] = diagnostics
                return payload
            # The first page FREEZES the immutable lexical index; later pages read
            # exactly that content-addressed manifest, so concurrent mutation
            # cannot alter them.
            bundle_ref = state.bundle_ref
            generation = state.generation
            position = 0
        else:
            bundle_ref, generation, position = _decode_cursor(cursor)
        items = cad.check_bundle_items(bundle_ref)
        page = items[position : position + limit]
        result: dict[str, Any] = {
            "status": "ok",
            "items": page,
            "total": len(items),
            "check_set_generation": str(generation),
            "check_set_ref": bundle_ref,
        }
        if position + limit < len(items):
            result["next_cursor"] = _encode_cursor(bundle_ref, generation, position + limit)
        return result

    def _create_project_check(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        name = str(arguments["name"])
        description = str(arguments.get("description", "")).replace("\n", " ").strip()
        if name in cad.check_names():
            raise DispatchError("already_exists", f"project check {name!r} already exists")
        cad.write_check(name, check_template(description), op_id=inv.op_id)
        script, content_hash, snapshot_ref = cad.read_check(name)
        return {
            "path": str(cad.layout.checks_dir / f"{name}.py"),
            "initial_script": script,
            "content_hash": content_hash,
            "snapshot_ref": snapshot_ref,
        }

    def _read_project_check(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        script, content_hash, snapshot_ref = cad.read_check(str(arguments["name"]))
        page = page_source(
            script,
            offset_line=int(arguments.get("offset_line", 1)),
            limit_lines=int(arguments.get("limit_lines", TEXT_MAX_LINES)),
        )
        return {
            "script": page.body,
            "numbered_script": numbered_source(page.body, start=page.first_line),
            "content_hash": content_hash,
            "snapshot_ref": snapshot_ref,
            **paging_fields(page),
        }

    def _edit_project_check(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        name = str(arguments["name"])
        expected_hash = str(arguments["expected_hash"])
        old_str = str(arguments["old_str"])
        new_str = str(arguments["new_str"])
        script, content_hash, snapshot_ref = cad.read_check(name)
        if content_hash != expected_hash:
            return {
                "status": "conflict",
                "kind": "stale_hash",
                # J-agent-results-S5: the base ref is reconstructed from the
                # caller's expected hash and MUST carry the same kind the
                # reader mints, or a client comparing its own reconstruction
                # with the server's finds two different capabilities for one
                # blob.
                **conflict_payload(
                    current_hash=content_hash,
                    current_script=script,
                    current_snapshot_ref=snapshot_ref,
                    base_snapshot_ref=f"artifact:{CHECK_SNAPSHOT_KIND}:{expected_hash}",
                    # The REJECTED contender, replayed against the caller's own
                    # base — never the live snapshot, which is already reported
                    # as `current_snapshot_ref` and is exactly the document the
                    # caller did NOT write (ledger J-agent-results-2). Null
                    # when that base was never registered here or `old_str`
                    # does not match it once: there is no single candidate to
                    # name, and the conflict says so rather than fabricating.
                    attempted_snapshot_ref=cad.attempted_check_snapshot(
                        expected_hash, old_str, new_str
                    ),
                ),
            }
        occurrences = script.count(old_str)
        if occurrences != 1:
            return {
                "status": "validation_error",
                "kind": "contract",
                "diagnostics": f"old_str occurs {occurrences} times in {name!r}; must be unique",
                "candidates": near_misses(script, old_str),
            }
        candidate = script.replace(old_str, new_str, 1)
        kind = cad.validate_check_source(name, candidate)
        if kind is not None:
            return {
                "status": "validation_error",
                "kind": kind,
                "diagnostics": f"checks/{name}.py failed {kind} validation in the check sandbox",
            }
        cad.write_check(name, candidate, op_id=inv.op_id)
        _script, new_hash, new_ref = cad.read_check(name)
        return {
            "status": "applied",
            "diff": _unified_diff(old_str, new_str),
            "content_hash": new_hash,
            "snapshot_ref": new_ref,
            "journal_ref": new_ref,
        }

    # -- measurement / checks ---------------------------------------------

    def _measure(
        self, principal: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        part = _opt_str(arguments, "part") or principal.part
        return cad.measure(
            str(arguments["kind"]),
            str(arguments["a"]),
            _opt_str(arguments, "b"),
            part=part,
            artifact_ref=_opt_str(arguments, "artifact_ref"),
            project_snapshot_ref=_opt_str(arguments, "project_snapshot_ref"),
            density=_opt_float(arguments, "density"),
        )

    def _compare_solids(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.compare_solids(
            str(arguments["part"]),
            str(arguments["target"]),
            align=str(arguments.get("align", "as_posed")),
        )

    def _compare_to_scan(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("declared_transform")
        transform = [float(cast("float", v)) for v in cast("list[Any]", raw)] if raw else None
        return cad.compare_to_scan(
            str(arguments["part"]),
            str(arguments["scan"]),
            units=str(arguments["units"]),
            align=str(arguments.get("align", "as_posed")),
            declared_transform=transform,
        )

    def _run_checks(
        self, principal: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        scope = str(arguments.get("scope", "part"))
        if scope == "project":
            return cad.run_project_checks(_opt_str(arguments, "project_snapshot_ref"))
        name = _opt_str(arguments, "name") or principal.part
        if name is None:
            raise DispatchError("invalid_params", "run_checks scope='part' requires a name")
        try:
            return cad.run_part_checks(name)
        except AddressingError:
            raise
        except HephaestusError as exc:
            raise DispatchError("build_failed", exc.message) from exc

    # -- requirement ledger (VALIDATION.md §2) -----------------------------

    def _record_requirements(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("entries")
        if not isinstance(raw, list):
            raise DispatchError("invalid_params", "record_requirements requires an entries array")
        entries: list[Mapping[str, Any]] = []
        for item in cast("list[Any]", raw):
            if not isinstance(item, dict):
                raise DispatchError("invalid_params", "each requirement entry must be an object")
            entries.append(cast("Mapping[str, Any]", item))
        return cad.record_requirements(entries, op_id=inv.op_id).to_json()

    def _read_requirements(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.ledger_state().to_json()

    def _update_requirement(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # No `provenance` argument: this is the model's own hand on the ledger, so
        # it takes the default and `asked`/`resolution` are refused here with
        # `invalid_requirement` (VALIDATION.md §3 — the clarification record is the
        # runtime's to write). The sidecar's schema already rejects them a layer
        # earlier; py.tool_dispatch is also the MCP/REST path, which does not.
        fields = {key: value for key, value in arguments.items() if key != "id"}
        return cad.update_requirement(
            str(arguments["id"]), cast("Mapping[str, Any]", fields), op_id=inv.op_id
        ).to_json()

    # -- constraints (ASSEMBLY.md §3) --------------------------------------

    def _declare_constraint(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # The whole entry is the argument object: ASSEMBLY.md §1 puts the declared
        # numbers at the entry's top level, so the wire shape and the stored shape
        # are one shape and nothing has to be re-assembled here.
        return cad.declare_constraint(cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

    def _update_constraint(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("patch")
        if not isinstance(raw, dict):
            raise DispatchError("invalid_params", "update_constraint requires a patch object")
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            raise DispatchError("invalid_params", "update_constraint requires a reason")
        return cad.update_constraint(
            str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
        )

    def _read_constraints(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.read_constraints()

    def _check_assembly(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("ids")
        ids: list[str] | None = None
        if isinstance(raw, list):
            ids = [str(item) for item in cast("list[Any]", raw)]
        elif raw is not None:
            raise DispatchError("invalid_params", "check_assembly ids must be an array")
        return cad.check_assembly(ids)

    # -- CAM declared state (CAM.md §3/§9, Stage 14B) ----------------------
    #
    # Fifteen tools, one shape: the five quartet families share the ledger
    # lifecycle exactly, so the handlers are three factories over the kind
    # rather than fifteen restatements. The whole entry is the argument
    # object (the declare_constraint rule): the wire shape and the stored
    # shape are one shape, and nothing is re-assembled here.

    def _cam_declare(
        self, kind: str
    ) -> Callable[[Principal, CadOps, dict[str, Any], Invocation], dict[str, Any]]:
        def handler(
            _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
        ) -> dict[str, Any]:
            return cad.cam_declare(kind, cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

        return handler

    def _cam_update(
        self, kind: str
    ) -> Callable[[Principal, CadOps, dict[str, Any], Invocation], dict[str, Any]]:
        def handler(
            _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
        ) -> dict[str, Any]:
            raw = arguments.get("patch")
            if not isinstance(raw, dict):
                raise DispatchError("invalid_params", f"update_{kind} requires a patch object")
            reason = arguments.get("reason")
            if not isinstance(reason, str):
                raise DispatchError("invalid_params", f"update_{kind} requires a reason")
            return cad.cam_update(
                kind, str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
            )

        return handler

    def _cam_read(
        self, kind: str
    ) -> Callable[[Principal, CadOps, dict[str, Any], Invocation], dict[str, Any]]:
        def handler(
            _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
        ) -> dict[str, Any]:
            return cad.cam_read(kind)

        return handler

    def _check_program(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        # CAM.md §5.9/§9 `check_program(setup_ids?)`, Stage 14C: `setup_ids`
        # narrows which setups run (the check_motion shape). Simulate and
        # verify only — no file, no program text (§1.4, the D2 mandate).
        raw = arguments.get("setup_ids")
        ids: list[str] | None = None
        if isinstance(raw, list):
            ids = [str(item) for item in cast("list[Any]", raw)]
        elif raw is not None:
            raise DispatchError("invalid_params", "check_program setup_ids must be an array")
        return cad.check_program(ids)

    # -- kinematics (KINEMATICS.md §6, Stage 9A) ---------------------------

    def _declare_joint(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # The whole entry is the argument object: KINEMATICS.md §1 writes a
        # joint entry as one JSON shape, so the wire shape and the stored shape
        # are one shape (the declare_constraint rule).
        return cad.declare_joint(cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

    def _update_joint(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("patch")
        if not isinstance(raw, dict):
            raise DispatchError("invalid_params", "update_joint requires a patch object")
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            raise DispatchError("invalid_params", "update_joint requires a reason")
        return cad.update_joint(
            str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
        )

    def _read_joints(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.read_joints()

    def _declare_pose(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        return cad.declare_pose(cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

    def _update_pose(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("patch")
        if not isinstance(raw, dict):
            raise DispatchError("invalid_params", "update_pose requires a patch object")
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            raise DispatchError("invalid_params", "update_pose requires a reason")
        return cad.update_pose(
            str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
        )

    def _read_poses(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.read_poses()

    def _declare_motion_check(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # The whole entry is the argument object: KINEMATICS.md §4 writes a
        # motion check as one JSON shape, so the wire shape and the stored
        # shape are one shape (the declare_joint rule).
        return cad.declare_motion_check(cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

    def _update_motion_check(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("patch")
        if not isinstance(raw, dict):
            raise DispatchError("invalid_params", "update_motion_check requires a patch object")
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            raise DispatchError("invalid_params", "update_motion_check requires a reason")
        return cad.update_motion_check(
            str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
        )

    def _read_motion_checks(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.read_motion_checks()

    def _declare_coupling(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        # The whole entry is the argument object: KINEMATICS.md §5 writes a
        # coupling as one JSON shape, so the wire shape and the stored shape
        # are one shape (the declare_joint rule).
        return cad.declare_coupling(cast("Mapping[str, Any]", arguments), op_id=inv.op_id)

    def _update_coupling(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("patch")
        if not isinstance(raw, dict):
            raise DispatchError("invalid_params", "update_coupling requires a patch object")
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            raise DispatchError("invalid_params", "update_coupling requires a reason")
        return cad.update_coupling(
            str(arguments["id"]), cast("Mapping[str, Any]", raw), reason, op_id=inv.op_id
        )

    def _read_couplings(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        return cad.read_couplings()

    def _check_motion(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        # KINEMATICS.md §6 `check_motion(ids?)`, completed by Stage 9B: `ids`
        # narrows which motion CHECKS run (the check_assembly shape); the
        # joint and pose sections are always evaluated in full.
        raw = arguments.get("ids")
        ids: list[str] | None = None
        if isinstance(raw, list):
            ids = [str(item) for item in cast("list[Any]", raw)]
        elif raw is not None:
            raise DispatchError("invalid_params", "check_motion ids must be an array")
        return cad.check_motion(ids)

    # -- pose solving (SOLVER.md §11) --------------------------------------

    def _solve_pose(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        # SOLVER.md §2A. The whole grammar is validated one layer down, where
        # the refusal names live; passing the arguments through unshaped is
        # deliberate, so this layer cannot quietly repair a request the engine
        # would have refused by name.
        return cad.solve_pose(arguments)

    def _propose_placement(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        # SOLVER.md §2B. The proposal is a MEASUREMENT: nothing here applies
        # it, and there is no path from this call to a script, a parameter or a
        # republished artifact.
        return cad.propose_placement(arguments)

    def _read_proposals(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        raw = arguments.get("ids")
        ids: list[str] | None = None
        if isinstance(raw, list):
            ids = [str(item) for item in cast("list[Any]", raw)]
        elif raw is not None:
            raise DispatchError("invalid_params", "read_proposals ids must be an array")
        return cad.read_proposals(ids, include_documents=bool(arguments.get("include_documents")))

    # -- artifacts ---------------------------------------------------------

    def _read_artifact(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        # Clamp defensively to the canonical schema's bounds; the sidecar proxy
        # already validates them, but py.tool_dispatch is also the MCP/REST path.
        offset = max(0, int(arguments.get("offset_bytes", 0)))
        page = int(arguments.get("max_bytes", READ_ARTIFACT_PAGE_MAX))
        page = max(1, min(READ_ARTIFACT_PAGE_MAX, page))
        return cad.read_artifact(str(arguments["ref"]), offset, page)

    # -- references (INGEST.md §2) -----------------------------------------

    def _list_references(
        self, _p: Principal, cad: CadOps, _arguments: dict[str, Any], _inv: Invocation
    ) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", cad.list_references())

    def _read_reference(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        raw_page = arguments.get("page")
        page = (
            int(raw_page) if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
        )
        return cad.read_reference(
            str(arguments["name"]),
            page=page,
            offset_bytes=max(0, int(arguments.get("offset_bytes", 0))),
        )

    # -- export ------------------------------------------------------------

    def _export_part(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        return cad.export_part(
            str(arguments["name"]),
            str(arguments["format"]),
            artifact_ref=_opt_str(arguments, "artifact_ref"),
            target=_opt_str(arguments, "target"),
            layout=str(arguments.get("layout", "as_built")),
            blank=_opt_mapping(arguments, "blank"),
            kerf_mm=_opt_float(arguments, "kerf_mm"),
            op_id=inv.op_id,
        )

    # -- documents ---------------------------------------------------------

    def _generate_drawing(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        """Mission Stage 6: a dimensioned/assembly/exploded sheet as PDF + SVG.

        Both files land under ``.heph/exports/`` through the same §7 export
        contract ``export_part`` uses, so the drawing is a pinned, provenance-
        hashed artifact and a lost-response retry replays it rather than
        producing a second sheet.
        """
        return cad.generate_drawing(
            str(arguments["name"]),
            str(arguments["kind"]),
            sheet=str(arguments.get("sheet", "A4")),
            artifact_ref=_opt_str(arguments, "artifact_ref"),
            target=_opt_str(arguments, "target"),
            op_id=inv.op_id,
        )

    def _generate_doc(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        """Mission Stage 6: BOM / assembly instructions / spec as markdown + JSON."""
        return cad.generate_doc(
            str(arguments["name"]),
            str(arguments["kind"]),
            artifact_ref=_opt_str(arguments, "artifact_ref"),
            target=_opt_str(arguments, "target"),
            op_id=inv.op_id,
        )

    # -- dfm ---------------------------------------------------------------

    def _run_dfm(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], _inv: Invocation
    ) -> dict[str, Any]:
        """Mission Stage 6: the process rule pack over a resolved artifact.

        Nothing is decided here — artifact/process/material resolution and the
        sandbox boundary all live in :mod:`~.cad_ops._dfm`, so the MCP and REST
        paths get the identical contract. A refusal keeps its typed reason
        (``capability_not_available`` rides through to the proxy as a
        discriminated tool result).
        """
        return cad.run_dfm(
            str(arguments["name"]),
            process=_opt_str(arguments, "process"),
            artifact_ref=_opt_str(arguments, "artifact_ref"),
            project_snapshot_ref=_opt_str(arguments, "project_snapshot_ref"),
        )

    # -- query_snapshot ----------------------------------------------------

    def _query_snapshot(
        self, _p: Principal, cad: CadOps, arguments: dict[str, Any], inv: Invocation
    ) -> dict[str, Any]:
        caller = self._snapshot_caller
        unavailable = caller.unavailable() if isinstance(caller, SnapshotAvailability) else None
        if caller is None or unavailable is not None:
            # Asked BEFORE the render bundle is prepared. Rendering a part to
            # answer a question this runtime cannot ask is wasted work, and —
            # worse — it substitutes the render's own refusal (an unbuilt part)
            # for the true one, so the model would be told its part is the
            # problem when the runtime is.
            return {
                "status": "capability_error",
                "code": "capability_not_available",
                "message": unavailable
                or "no multimodal snapshot provider is configured for this runtime",
            }
        name = str(arguments["name"])
        question = str(arguments["question"])
        raw_views = arguments.get("views")
        views = (
            tuple(str(v) for v in cast("list[Any]", raw_views))
            if isinstance(raw_views, list) and raw_views
            else ("iso",)
        )
        preparer = _CadBundlePreparer(cad, name, views, _opt_str(arguments, "artifact_ref"))
        service = QuerySnapshotService(preparer, caller, self._ledger)
        child_run_id = f"qs-{inv.op_id}"
        try:
            outcome = asyncio.run(
                service.run(inv.session_id, child_run_id, question, image_refs=())
            )
        except QuerySnapshotError as exc:
            if exc.code == "capability_not_available":
                # The SAME discriminated result the absent-caller branch above
                # returns. A runtime can hold a snapshot caller that is not
                # usable from the calling thread (``app.py``'s reader-thread
                # guard: a ``py.*`` handler may not issue a supervisor call, see
                # ``supervisor.py``'s single-reader invariant), and the model
                # must read one shape for "this runtime cannot answer a visual
                # question right now" rather than two.
                return {
                    "status": "capability_error",
                    "code": "capability_not_available",
                    "message": exc.message,
                }
            raise DispatchError(exc.code, exc.message) from exc
        return {
            "status": "ok",
            "answer": outcome.text,
            "render_artifacts": list(outcome.refs),
            "usage": {
                "output_tokens": outcome.usage.output_tokens,
                "input_tokens": outcome.usage.input_tokens,
                "turns": outcome.usage.turns,
                "cost": outcome.usage.cost,
            },
        }

    # -- registries --------------------------------------------------------

    def _registry_op(self, decl: ToolDecl, arguments: dict[str, Any]) -> Any:
        """Route the five registry tools over hash-pinned registry content.

        Contextual results (``load_skill``) already arrive wrapped in the
        provenance delimiters :func:`~hephaestus.core.registry.wrap_reference`
        writes — this layer never unwraps them, and never hands registry text to
        a caller outside that wrapper. Executable results
        (``instance_store_part``) have already been built under the secure
        sandbox by the time they get here; without a sandbox-capable
        :class:`RegistryOps` the core refuses with ``capability_not_available``
        rather than running a generator unsandboxed.
        """
        registry = self._registry
        if registry is None:
            # B-2: a runtime that could not OPEN its registries (a drifted
            # Merkle pin) degrades to this refusal rather than failing to start,
            # so the reason travels with it — otherwise the operator reads the
            # same sentence as a build that ships no registries at all.
            because = f" ({self._registry_unavailable})" if self._registry_unavailable else ""
            raise DispatchError(
                "not_implemented",
                f"tool {decl.name!r} needs the registry stack, "
                f"which is not wired in this runtime{because}",
                code=ErrorCode.METHOD_NOT_FOUND,
            )
        if decl.name == "list_skills":
            return registry.list_skills()
        if decl.name == "load_skill":
            return registry.load_skill(
                str(arguments["name"]),
                int(arguments.get("offset_line", 1)),
                int(arguments.get("limit_lines", TEXT_MAX_LINES)),
            )
        if decl.name == "search_materials":
            return registry.search_materials(str(arguments["query"]))
        if decl.name == "search_parts_store":
            return registry.search_parts_store(
                str(arguments["query"]), int(arguments.get("max_results", 5))
            )
        raw_params = arguments.get("params")
        params = cast("dict[str, Any]", raw_params) if isinstance(raw_params, dict) else {}
        raw_pos = arguments.get("pos")
        pos = cast("dict[str, Any]", raw_pos) if isinstance(raw_pos, dict) else None
        raw_instance = arguments.get("instance")
        instance = raw_instance if isinstance(raw_instance, str) else None
        return registry.instance_store_part(str(arguments["id"]), params, pos, instance)

    # -- delegation --------------------------------------------------------

    def _delegation_op(
        self, decl: ToolDecl, arguments: dict[str, Any], inv: Invocation, run_id: str
    ) -> dict[str, Any]:
        service = self._delegation
        if service is None:
            raise DispatchError(
                "not_implemented",
                f"tool {decl.name!r} needs the delegation service, which is not wired",
                code=ErrorCode.METHOD_NOT_FOUND,
            )
        try:
            if decl.name == "delegate_part_agent":
                return self._delegate_guarded(service, decl, arguments, inv, run_id)
            ref = str(arguments["delegation_ref"])
            if decl.name == "cancel_delegation":
                return _delegation_result(service.cancel(ref))
            return _delegation_result(service.check_deadline(ref))
        except DelegationError as exc:
            raise DispatchError(exc.code, exc.message) from exc

    def _delegate_guarded(
        self,
        service: DelegationService,
        decl: ToolDecl,
        arguments: dict[str, Any],
        inv: Invocation,
        run_id: str,
    ) -> dict[str, Any]:
        """:meth:`_delegate`, with the admission substrate's own errors typed.

        Only ``delegate_part_agent`` writes through admission (``suspend`` /
        ``admit``), and only its result declares a ``rejected`` variant — so
        this translation belongs to it alone and not to the ``get``/``cancel``
        siblings, whose schemas have no such variant to answer with.
        """
        try:
            return self._delegate(service, decl, arguments, inv, run_id)
        except BusyError:
            # The admission substrate refused the child slot on the path the
            # state machine does not classify itself (``suspend``, for a
            # synchronous delegation). That IS a pre-admission rejection with no
            # child run and no ref, so it is answered as the declared
            # ``rejected`` variant rather than as an untyped exception.
            return {"status": "rejected", "reason": str(RejectionReason.NO_RUN_SLOT)}
        except NotFoundError as exc:
            # No admission row for the parent run. Unreachable from a model turn
            # (a prompt is admitted before any tool can be called) and reachable
            # from ``POST /tools/delegate_part_agent``, where the run id comes
            # off the request. B-2 wired delegation into that route for the
            # first time, so the opstore's own exception would otherwise cross
            # the boundary untyped — every dispatcher refusal carries a stable
            # reason, without exception.
            raise DispatchError(
                "invalid_params",
                f"delegate_part_agent needs a live parent run: {exc}",
                code=ErrorCode.INVALID_PARAMS,
            ) from exc

    def _delegate(
        self,
        service: DelegationService,
        decl: ToolDecl,
        arguments: dict[str, Any],
        inv: Invocation,
        run_id: str,
    ) -> dict[str, Any]:
        part = str(arguments["part"])
        prompt = str(arguments["prompt"])
        try:
            enforce_max_utf8_bytes(prompt, decl.max_utf8_fields["prompt"], field="prompt")
        except LimitError as exc:
            if exc.code != "prompt_too_large":
                raise DispatchError(exc.code, exc.message) from exc
            return {
                "status": "rejected",
                "reason": "prompt_too_large",
                "part_session_id": _part_session_id(part),
            }
        delivery = Delivery(str(arguments.get("delivery", "prompt")))
        deadline = int(arguments.get("deadline_seconds", DEADLINE_DEFAULT_S))
        outcome = service.delegate(
            run_id,
            part,
            prompt,
            delivery=delivery,
            deadline_seconds=deadline,
            invocation=inv.op_id,
            # INTERFACE.md §2.8: the two ids the durable session edge is about.
            # This is the layer that holds both — the WAL is keyed by runs, and
            # the conventional part session id is minted here.
            parent_session_id=inv.session_id,
            child_session_id=_part_session_id(part),
        )
        if isinstance(outcome, Rejected):
            return {
                "status": "rejected",
                "reason": str(outcome.reason),
                "part_session_id": _part_session_id(part),
            }
        row = outcome
        # INTERFACE.md §7A.4/§19.23 + ``app.py``'s delegation rule: the child part
        # agent is working the ORIGINAL request, so its build is critiqued against
        # that and not against this hand-off sentence. That used to fall out of one
        # shared ``_request_text``; with the text bound per run it has to be said,
        # and the child's own run id is the only key its tool calls will carry.
        inherit_run_request_text(run_id, row.child_run_id)
        if delivery is Delivery.FOLLOW_UP:
            # The slot is reserved at ADMITTED and held through terminal ack.
            return _delegation_result(row)
        runner = self._delegation_runner
        if row.phase is not DelegationPhase.TERMINAL:
            if runner is None:
                # No coordinator can execute the child: synthesize exactly ONE
                # durable terminal instead of inventing a completion.
                row = service.ingest_terminal(
                    row.delegation_ref,
                    TerminalState.INTERRUPTED,
                    error="no delegation runner configured",
                )
            else:
                try:
                    runner.run(service, row)
                except Exception as exc:
                    # The coordinator died with the child ADMITTED. The
                    # acknowledgement lives on the success path below, so
                    # without this the child holds its admission slot for the
                    # life of the process — a store that admits sixteen runs
                    # silently loses one per failed branch (the leak
                    # `test_workflow_fanout_collapses_to_the_live_admission_
                    # capacity` catches under load). An exception is not a
                    # licence to strand a run: finalize by name, release the
                    # slot, then let the failure through unchanged.
                    with contextlib.suppress(Exception):
                        current = service.recover(row.delegation_ref)
                        if current.phase is not DelegationPhase.TERMINAL:
                            service.ingest_terminal(
                                row.delegation_ref,
                                TerminalState.INTERRUPTED,
                                error=f"{type(exc).__name__}: {exc}",
                            )
                        service.resume_parent(row.delegation_ref)
                    raise
                row = service.get(row.delegation_ref)
        if row.phase is DelegationPhase.TERMINAL:
            row = service.resume_parent(row.delegation_ref)
        return _delegation_result(row)

    # -- wired file-CRUD handlers ------------------------------------------

    def _read_part(self, arguments: dict[str, Any], _inv: Invocation) -> dict[str, Any]:
        name = str(arguments["name"])
        # No local AddressingError handler: the central one in `dispatch`
        # re-raises the engine's own code AND its candidates, and the three
        # local ones here dropped the candidates the same refusal carries on
        # the build path (ledger J-agent-results-11 / RC-4).
        snap = self._store.read_part(name)
        page = page_source(
            snap.content,
            offset_line=int(arguments.get("offset_line", 1)),
            limit_lines=int(arguments.get("limit_lines", TEXT_MAX_LINES)),
        )
        result: dict[str, Any] = {
            "script": page.body,
            "numbered_script": numbered_source(page.body, start=page.first_line),
            "content_hash": snap.content_hash,
            "snapshot_ref": snap.snapshot_ref,
            # A fact about the FILE, not about the page: `total_lines` says the
            # same thing and `last_line` bounds the page.
            "line_count": page.total_lines,
            **paging_fields(page),
        }
        declared = _declared_params(snap.content)
        if declared is not None:
            # The declared `params` member, from the 0.5 ms literal pass the
            # params route's own tier 2 uses — never from the sandboxed probe,
            # which would put a multi-second build inside a read
            # (J-http-limits-3). Omitted, rather than guessed, when the
            # declaration is not fully literal.
            result["params"] = declared
        if self._cad is not None:
            result["part_param_state_hash"] = self._cad.param_state_hash("part", name)
            result["project_param_state_hash"] = self._cad.param_state_hash("project", None)
        return result

    def _create_part(self, arguments: dict[str, Any], inv: Invocation) -> dict[str, Any]:
        name = str(arguments["name"])
        template = str(arguments.get("template", "blank"))
        initial = BLANK_TEMPLATES.get(template, BLANK_TEMPLATES["blank"])
        try:
            outcome = self._store.write_part(name, initial, base_hash=None, op_id=inv.op_id)
        except WriteConflictError as exc:
            # File already exists — create fails without mutation.
            raise DispatchError(
                "already_exists", f"part {name!r} already exists", code=ErrorCode.INVALID_PARAMS
            ) from exc
        snap = outcome.snapshot
        result: dict[str, Any] = {
            "path": str(snap.path),
            "initial_script": snap.content,
            "content_hash": snap.content_hash,
            "snapshot_ref": snap.snapshot_ref,
            "replayed": outcome.replayed,
        }
        if self._cad is not None:
            result["part_param_state_hash"] = self._cad.param_state_hash("part", name)
            result["project_param_state_hash"] = self._cad.param_state_hash("project", None)
        return result

    def _edit_part(self, arguments: dict[str, Any], inv: Invocation) -> dict[str, Any]:
        name = str(arguments["name"])
        expected_hash = str(arguments["expected_hash"])
        old_str = str(arguments["old_str"])
        new_str = str(arguments["new_str"])
        snap = self._store.read_part(name)
        if snap.content_hash != expected_hash:
            return {
                "applied": False,
                # ONE conflict shape for both paths (J-agent-results-2): this
                # pre-check used to build a three-field payload while the
                # store's compare-and-set failure built the declared nine, so
                # one tool answered a stale hash two ways.
                "conflict": conflict_payload(
                    current_hash=snap.content_hash,
                    current_script=snap.content,
                    current_snapshot_ref=snap.snapshot_ref,
                    # `tool_schema.md`: the store materializes the exact
                    # attempted candidate from the immutable snapshot
                    # registered for `expected_hash` before returning a stale
                    # conflict, so the caller can diff what it meant to write
                    # against what is there. The pre-check used to return
                    # neither ref while the compare-and-set path returned both.
                    base_snapshot_ref=SNAPSHOT_REF_PREFIX + expected_hash,
                    attempted_snapshot_ref=attempted_snapshot(
                        self._store.store,
                        expected_hash,
                        old_str,
                        new_str,
                        kind=SNAPSHOT_ARTIFACT_KIND,
                    ),
                ),
            }
        occurrences = snap.content.count(old_str)
        if occurrences == 0:
            # J-agent-results-2: the zero case returned `{applied: false, diff:
            # "", line: 0}` — indistinguishable from a no-op success, with no
            # reason and nothing to act on, while the very next branch already
            # refused an ambiguous match by name and the two sibling editors
            # (written the next day) returned a discriminated validation error.
            # Same vocabulary, same diagnostics shape, plus the candidates
            # `tool_schema.md` has always promised.
            return {
                "applied": False,
                "status": "validation_error",
                "kind": "contract",
                "diagnostics": (f"old_str occurs 0 times in {name!r}; must be unique"),
                "candidates": near_misses(snap.content, old_str),
            }
        if occurrences > 1:
            raise DispatchError(
                "ambiguous_edit",
                f"old_str occurs {occurrences} times in {name!r}; must be unique",
            )
        new_content = snap.content.replace(old_str, new_str, 1)
        line = snap.content[: snap.content.index(old_str)].count("\n") + 1
        return self._commit_write(name, new_content, expected_hash, inv, extra={"line": line})

    def _write_part(self, arguments: dict[str, Any], inv: Invocation) -> dict[str, Any]:
        name = str(arguments["name"])
        expected_hash = str(arguments["expected_hash"])
        script = str(arguments["script"])
        self._store.read_part(name)  # ensure it exists / register drift base
        return self._commit_write(name, script, expected_hash, inv)

    def _commit_write(
        self,
        name: str,
        content: str,
        base_hash: str,
        inv: Invocation,
        *,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            outcome = self._store.write_part(name, content, base_hash=base_hash, op_id=inv.op_id)
        except WriteConflictError as exc:
            return {
                "applied": False,
                "conflict": conflict_payload(
                    current_hash=exc.live_hash,
                    current_script=exc.live_content,
                    current_snapshot_ref=exc.live_snapshot_ref,
                    base_snapshot_ref=exc.base_ref,
                    attempted_snapshot_ref=exc.attempted_ref,
                ),
            }
        snap = outcome.snapshot
        result: dict[str, Any] = {
            "applied": True,
            "content_hash": snap.content_hash,
            "snapshot_ref": snap.snapshot_ref,
            "replayed": outcome.replayed,
        }
        if extra:
            result.update(extra)
        return result

    def _read_globals(self, arguments: dict[str, Any], _inv: Invocation) -> dict[str, Any]:
        snap = self._store.read_globals()
        if snap is None:
            raise DispatchError(
                "invalid_part", "project has no globals.py", code=ErrorCode.INVALID_PARAMS
            )
        # The arguments used to arrive under an underscore — the proof they
        # were discarded (ledger J-http-limits-3).
        page = page_source(
            snap.content,
            offset_line=int(arguments.get("offset_line", 1)),
            limit_lines=int(arguments.get("limit_lines", TEXT_MAX_LINES)),
        )
        result: dict[str, Any] = {
            "script": page.body,
            "numbered_script": numbered_source(page.body, start=page.first_line),
            "content_hash": snap.content_hash,
            "snapshot_ref": snap.snapshot_ref,
            **paging_fields(page),
        }
        if self._cad is not None:
            result["project_param_state_hash"] = self._cad.param_state_hash("project", None)
        return result


# --------------------------------------------------------------------------
# small helpers


def _opt_str(arguments: Mapping[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    return None if value is None else str(value)


def _opt_float(arguments: Mapping[str, Any], key: str) -> float | None:
    """A schema-validated optional number argument (``export_part.kerf_mm``)."""
    value = arguments.get(key)
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, int | float):  # pragma: no cover - schema-constrained
        raise DispatchError("invalid_params", f"{key} must be a number")
    return float(value)


def _opt_mapping(arguments: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    """A schema-validated optional object argument (``export_part.blank``)."""
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, Mapping):  # pragma: no cover - schema-constrained
        raise DispatchError("invalid_params", f"{key} must be an object")
    return cast("Mapping[str, Any]", value)


def _declared_params(script: str) -> dict[str, Any] | None:
    """``read_part.params`` from the script's literals, or None if incomplete.

    ``static_params`` returns the literal declaration and the set of names the
    script declares; when they differ the declaration has a computed member no
    literal pass can evaluate, and the honest answer is to omit the field
    rather than report a partial declaration as the whole one. Tier 2 of
    ``GET /parts/{part}/params`` makes exactly this call for exactly this
    reason.
    """
    from hephaestus.core.params import params_declaration_json, static_params

    literal, declared_names = static_params(script)
    if set(literal) != set(declared_names):
        return None
    return dict(params_declaration_json(literal))


def _unified_diff(old_str: str, new_str: str) -> str:
    return f"-{old_str.rstrip(chr(10))}\n+{new_str.rstrip(chr(10))}"


def _encode_cursor(bundle_ref: str, generation: int, position: int) -> str:
    """Opaque cursor binding the frozen index ref, its generation and position."""
    payload = json.dumps(
        {"ref": bundle_ref, "gen": generation, "pos": position},
        sort_keys=True,
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[str, int, int]:
    padding = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + padding)
        decoded = cast("dict[str, Any]", json.loads(raw.decode("utf-8")))
        return str(decoded["ref"]), int(decoded["gen"]), int(decoded["pos"])
    except Exception as exc:
        raise DispatchError("invalid_cursor", f"malformed cursor {cursor!r}") from exc


def _part_session_id(part: str) -> str:
    """The conventional per-part session id (the session service owns the real map)."""
    return f"part:{part}"


def _delegation_result(row: DelegationRow) -> dict[str, Any]:
    """Project a delegation row onto the tool's discriminated result variants."""
    result: dict[str, Any] = {
        "status": row.status(),
        "part_session_id": _part_session_id(row.part),
        "child_run_id": row.child_run_id,
        "delegation_ref": row.delegation_ref,
    }
    if row.result_artifact_ref is not None:
        result["result_artifact_ref"] = row.result_artifact_ref
    if row.error is not None:
        result["error"] = {"message": row.error}
    return result

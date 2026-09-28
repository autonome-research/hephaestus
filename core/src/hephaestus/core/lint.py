"""§9 style lints, the §4 PARAMS-shadowing error, and the VALIDATION.md §2
ledger rules — AST/token analysis only, never executed.

``heph lint`` nudges part scripts toward the recovered idiom (script
contract §9): geometry unreachable from ``part.geometry``, unlabeled
multi-solid compounds, params never read, tags never referenced, and missing
``description``/``process`` metadata. The one *error* severity finding is a
part ``PARAMS`` name shadowing an ``hc`` name (§4: every tunable has exactly
one home); it reuses :func:`hephaestus.core.executor.globals_exec.shadowed_params`
so lint and build agree on the rule.

Everything is derived from the AST, so findings are deterministic heuristics
(a lint, not law). Geometry-ness is a taint analysis seeded by calls to
known build123d constructors/operations and propagated through the module's
def-use graph; reachability walks the same graph backwards from the
``part.geometry`` assignment, ``tag()`` arguments, ``CHECKS``, and ``part.*``
metadata expressions.

Two rules come from ``VALIDATION.md`` §2 and close the self-referential-spec
gap rather than a style gap. ``unsourced_constant`` reports a numeric literal
inside a ``CHECKS`` predicate that cites no requirement-ledger entry — a
threshold nobody can trace to the request is exactly how a misreading gets
frozen into a passing test. ``unsourced_requirement`` reports a ledger entry
claiming ``source: "specified"`` whose ``quote`` does not actually occur in the
request — or, under ``INGEST.md`` §2, whose ``cite`` does not occur in the named
reference's extracted text. Both are decided mechanically here; neither can be
satisfied by asking the model to be careful. A citation of an *image* reference
has no text to decide against, so it is reported ``unverifiable_citation`` and
handed to the ``VALIDATION.md`` §5 reviewer's vision channel rather than being
silently accepted.

Two more come from ``PARTS_STORE.md`` and close the store⇄project provenance
seam. ``uncited_component_datum`` reports a ``CHECKS`` literal equal to a store
component's declared claim value with no ledger citation — the "retype the
number out of the tool result" path (§6.3), which is what the retired
``mating_features`` field depended on. ``datasheet_digest_mismatch`` reports a
ledger entry that transcribes a component claim from a registered reference
whose bytes are *not* the bytes the component's ``datasheet`` pointer names
(§7.4). Both are decided from data the caller injects, so this module still
imports no registry and executes nothing.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from hephaestus.core.executor.globals_exec import shadowed_params
from hephaestus.core.executor.splitter import GLOBALS_FILENAME, PART_FILENAME
from opstore.types import JSONValue

Severity = Literal["warning", "error"]

#: Nothing cites an empty ledger: this never matches.
_NO_CITATION_RE: re.Pattern[str] = re.compile(r"(?!)")

#: The frozen CAM banned-claim token list (CAM.md §1.1, §11 item 34): these
#: are banned AS CLAIMS from every CAM result serialization, CLI string and
#: tool response this project emits. Frozen — the list grows only by contract
#: amendment, because the lint is a command with an exactly-defined subject.
CAM_BANNED_CLAIM_TOKENS: tuple[str, ...] = (
    "verified",
    "safe",
    "collision-free",
    "validated",
    "ready to run",
)

#: Whole-token, case-insensitive matchers — NEVER substring containment. A
#: token matches only between non-word boundaries, so ``safely`` is not the
#: token ``safe``, ``unverifiable`` is not ``verified``, and
#: ``collision_at_samples`` is not ``collision-free`` — three strings the
#: spec MANDATES, which is exactly why a substring sweep would ban the spec
#: (CAM.md §1.1). Multi-word and hyphenated tokens match as whole phrases
#: under the same boundary rule.
_CAM_BANNED_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        token,
        re.compile(
            r"(?<![A-Za-z0-9_])" + re.escape(token).replace(r"\ ", r"\s+") + r"(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
    )
    for token in CAM_BANNED_CLAIM_TOKENS
)


def cam_banned_claims(text: str) -> tuple[str, ...]:
    """Every banned CAM claim token ``text`` carries, whole-token matched.

    The CAM.md §1.1 lint over one surface string: returns the matched tokens
    in frozen-list order (empty means the surface is clean). Callers sweep it
    over every CAM result serialization and CLI string (Gate G14C clause 18);
    the 14D header lint runs the same matcher over ``lintable_remainder``.
    """
    return tuple(token for token, pattern in _CAM_BANNED_RES if pattern.search(text))


#: build123d names whose call results seed the geometry taint analysis.
GEOMETRY_CALLS: frozenset[str] = frozenset(
    {
        "Box",
        "Cylinder",
        "Sphere",
        "Cone",
        "Torus",
        "Wedge",
        "Hole",
        "CounterBoreHole",
        "CounterSinkHole",
        "extrude",
        "revolve",
        "loft",
        "sweep",
        "make_face",
        "make_hull",
        "fillet",
        "chamfer",
        "offset",
        "mirror",
        "scale",
        "split",
        "section",
        "Compound",
        "Solid",
        "Shell",
        "Face",
        "Wire",
        "Edge",
        "Part",
        "Curve",
        "Sketch",
        "Rectangle",
        "RectangleRounded",
        "Circle",
        "Ellipse",
        "Polygon",
        "RegularPolygon",
        "Polyline",
        "Spline",
        "Bezier",
        "Helix",
        "Line",
        "Arc",
        "CenterArc",
        "ThreePointArc",
        "Text",
    }
)

#: §5.2 metadata fields whose absence lint reports (script contract §9).
REQUIRED_METADATA: tuple[str, ...] = ("description", "process")


@dataclass(frozen=True)
class LintFinding:
    """One structured lint finding.

    ``code`` is machine-stable; ``name`` carries the offending identifier
    (param/tag/binding/metadata field) when the finding is about one.
    """

    code: str
    severity: Severity
    line: int
    col: int
    message: str
    name: str | None = None

    def to_json(self) -> dict[str, JSONValue]:
        return {
            "code": self.code,
            "severity": self.severity,
            "line": self.line,
            "col": self.col,
            "message": self.message,
            "name": self.name,
        }


def hc_names_from_globals(source: str, *, filename: str = GLOBALS_FILENAME) -> tuple[str, ...]:
    """AST projection of the public ``hc`` names a globals.py source declares.

    Mirrors :func:`hephaestus.core.executor.globals_exec.execute_globals`
    without executing: project ``PARAMS`` keys plus every non-underscore
    top-level assigned/def'd name (``PARAMS`` itself excluded). Raises
    ``SyntaxError`` as-is for unparseable source.
    """
    module = ast.parse(source, filename=filename)
    names: dict[str, None] = {}
    for node in module.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _target_names(target):
                    if name == "PARAMS":
                        for key in _dict_str_keys(node.value):
                            names.setdefault(key)
                    elif _is_public(name):
                        names.setdefault(name)
        elif isinstance(node, ast.AnnAssign | ast.AugAssign):
            target = node.target
            if isinstance(target, ast.Name) and _is_public(target.id):
                names.setdefault(target.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if _is_public(node.name):
                names.setdefault(node.name)
        elif isinstance(node, ast.For):
            for name in _target_names(node.target):
                if _is_public(name):
                    names.setdefault(name)
    return tuple(names)


def lint_part_script(
    source: str,
    *,
    globals_source: str | None = None,
    filename: str = PART_FILENAME,
    ledger_ids: Iterable[str] | None = None,
    component_data: Sequence[ComponentDatum] = (),
) -> tuple[LintFinding, ...]:
    """Convenience wrapper: lint a part script against its project globals.py."""
    hc_names: tuple[str, ...] = ()
    if globals_source is not None and globals_source.strip():
        hc_names = hc_names_from_globals(globals_source)
    return lint_script(
        source,
        hc_names=hc_names,
        filename=filename,
        ledger_ids=ledger_ids,
        component_data=component_data,
    )


def lint_script(
    source: str,
    *,
    hc_names: Iterable[str] = (),
    filename: str = PART_FILENAME,
    ledger_ids: Iterable[str] | None = None,
    component_data: Sequence[ComponentDatum] = (),
) -> tuple[LintFinding, ...]:
    """Run every §9 lint (plus the §4 shadowing error) over one part script.

    ``ledger_ids`` are the requirement-ledger entry ids the ``CHECKS``
    thresholds may cite. Passing ``None`` (the default) leaves the
    ``unsourced_constant`` rule **off**: a project with no ledger at all is a
    ``VALIDATION.md`` §3 failure the clarification gate refuses, not a style
    finding here. Passing a sequence — including an empty one — turns it on,
    and an empty ledger cites nothing, so every threshold is reported.

    ``component_data`` are the declared claim values of the components the
    project's registries carry (``PARTS_STORE.md`` §6.3). A ``CHECKS`` literal
    equal to one of them with no ledger citation is ``uncited_component_datum``
    — the "retype the number out of the tool result" path, which is exactly what
    ``mating_features`` used to depend on. Empty by default, which leaves the
    rule off, the same way an absent ledger leaves ``unsourced_constant`` off.

    Returns findings sorted by (line, col, code, name). An unparseable
    script yields a single ``syntax`` error finding — lint never raises for
    bad input source.
    """
    try:
        module = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return (
            LintFinding(
                code="syntax",
                severity="error",
                line=exc.lineno or 1,
                col=max(0, (exc.offset or 1) - 1),
                message=f"syntax error: {exc.msg}",
            ),
        )
    facts = _Facts(module)
    findings: list[LintFinding] = []
    findings.extend(_shadow_findings(facts, hc_names))
    findings.extend(_unread_param_findings(facts))
    findings.extend(_unreferenced_tag_findings(facts))
    findings.extend(_missing_metadata_findings(facts))
    findings.extend(_unlabeled_compound_findings(module))
    findings.extend(_unreachable_geometry_findings(facts))
    findings.extend(_mesh_derived_offset_findings(facts))
    if ledger_ids is not None:
        findings.extend(_unsourced_constant_findings(module, source, ledger_ids))
    if component_data:
        findings.extend(
            _uncited_component_datum_findings(module, source, ledger_ids or (), component_data)
        )
    findings.sort(key=lambda f: (f.line, f.col, f.code, f.name or ""))
    return tuple(findings)


# ---------------------------------------------------------------------------
# fact collection


@dataclass
class _Binding:
    line: int
    col: int
    uses: set[str] = field(default_factory=set[str])
    geometry_seed: bool = False


class _Facts:
    """Single-pass module facts: params, reads, tags, strings, def-use graph."""

    def __init__(self, module: ast.Module) -> None:
        self.params: dict[str, tuple[int, int]] = {}
        self.p_reads: set[str] = set()
        #: (tag name, call line, call col, location of the name argument)
        self.tag_calls: list[tuple[str, int, int, tuple[int, int]]] = []
        self.tag_arg_names: set[str] = set()
        self.string_locs: dict[str, list[tuple[int, int]]] = {}
        self.part_attrs: dict[str, tuple[int, int]] = {}
        self.geometry_roots: set[str] = set()
        self.consumed_names: set[str] = set()
        self.bindings: dict[str, _Binding] = {}
        #: ``MESH_INGEST.md`` §4.3: names bound DIRECTLY by a single assignment
        #: from a ``mesh_to_solid(...)`` call, and nothing else. One hop, no
        #: propagation — the rule's whole documented limitation lives in this
        #: dict being shallow, and a name rebound to anything else drops out.
        self.mesh_derived_names: dict[str, tuple[int, int]] = {}
        #: ``(call node, spelling)`` for every offset/shell/fillet-class call.
        self.mesh_operation_calls: list[tuple[ast.Call, str]] = []
        self.has_geometry_assign = False
        self._collect_expressions(module)
        self._visit_body(module.body, in_function=False)

    # -- expression-level facts (whole module, including nested scopes) ----

    def _collect_expressions(self, module: ast.Module) -> None:
        for node in ast.walk(module):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "p"
                and isinstance(node.ctx, ast.Load)
            ):
                self.p_reads.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.string_locs.setdefault(node.value, []).append((node.lineno, node.col_offset))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "tag" and len(node.args) >= 2:
                    name_arg = node.args[1]
                    if isinstance(name_arg, ast.Constant) and isinstance(name_arg.value, str):
                        self.tag_calls.append(
                            (
                                name_arg.value,
                                node.lineno,
                                node.col_offset,
                                (name_arg.lineno, name_arg.col_offset),
                            )
                        )
                    self.tag_arg_names |= _loaded_names(node.args[0])
                elif node.func.id == "check":
                    for arg in node.args:
                        self.consumed_names |= _loaded_names(arg)
                if node.func.id in MESH_DERIVED_OPERATIONS:
                    self.mesh_operation_calls.append((node, node.func.id))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in MESH_DERIVED_OPERATIONS
                and isinstance(node.func.value, ast.Name)
            ):
                # ``socket.shell(...)`` reaches the same kernel call the free
                # ``offset(socket, …)`` does; the rule must see both spellings
                # or a reader could conclude one of them is sanctioned.
                self.mesh_operation_calls.append((node, node.func.attr))

    # -- statement-level facts (module bindings + part.* assignments) ------

    def _visit_body(self, body: Iterable[ast.stmt], *, in_function: bool) -> None:
        for stmt in body:
            self._visit(stmt, in_function=in_function)

    def _visit(self, stmt: ast.stmt, *, in_function: bool) -> None:
        if isinstance(stmt, ast.Assign):
            self._visit_assign(stmt, in_function=in_function)
        elif isinstance(stmt, ast.AugAssign | ast.AnnAssign):
            value = stmt.value
            names = _loaded_names(value) if value is not None else set()
            seed = value is not None and _has_geometry_call(value)
            if isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                names.add(stmt.target.id)
            self._assign_target(stmt.target, names, seed=seed, stmt=stmt, in_function=in_function)
        elif isinstance(stmt, ast.For | ast.AsyncFor):
            names = _loaded_names(stmt.iter)
            seed = _has_geometry_call(stmt.iter)
            if not in_function:
                for name in _target_names(stmt.target):
                    self._bind(name, stmt, names, seed=seed)
            self._visit_body(stmt.body, in_function=in_function)
            self._visit_body(stmt.orelse, in_function=in_function)
        elif isinstance(stmt, ast.While | ast.If):
            self._visit_body(stmt.body, in_function=in_function)
            self._visit_body(stmt.orelse, in_function=in_function)
        elif isinstance(stmt, ast.With | ast.AsyncWith):
            for item in stmt.items:
                names = _loaded_names(item.context_expr)
                seed = _has_geometry_call(item.context_expr)
                if item.optional_vars is not None and not in_function:
                    for name in _target_names(item.optional_vars):
                        self._bind(name, stmt, names, seed=seed)
            self._visit_body(stmt.body, in_function=in_function)
        elif isinstance(stmt, ast.Try):
            self._visit_body(stmt.body, in_function=in_function)
            for handler in stmt.handlers:
                self._visit_body(handler.body, in_function=in_function)
            self._visit_body(stmt.orelse, in_function=in_function)
            self._visit_body(stmt.finalbody, in_function=in_function)
        elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            if not in_function:
                names: set[str] = set()
                for inner in stmt.body:
                    names |= _loaded_names(inner)
                self._bind(stmt.name, stmt, names, seed=_body_has_geometry_call(stmt))
            self._visit_body(stmt.body, in_function=True)
        elif isinstance(stmt, ast.ClassDef):
            if not in_function:
                names = set()
                for inner in stmt.body:
                    names |= _loaded_names(inner)
                self._bind(stmt.name, stmt, names, seed=False)
            self._visit_body(stmt.body, in_function=True)
        elif isinstance(stmt, ast.Expr):
            self._visit_expr_stmt(stmt, in_function=in_function)

    def _visit_assign(self, stmt: ast.Assign, *, in_function: bool) -> None:
        value_names = _loaded_names(stmt.value)
        seed = _has_geometry_call(stmt.value)
        # MESH_INGEST.md §4.3, the one hop this rule reaches: a single Name
        # target assigned the direct result of mesh_to_solid(...). Anything else
        # assigned to that name — including a later rebinding — takes it back
        # out, because the rule may not claim to have followed what it did not.
        direct = (
            isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Name)
            and stmt.value.func.id == "mesh_to_solid"
        )
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                if direct:
                    self.mesh_derived_names.setdefault(target.id, (stmt.lineno, stmt.col_offset))
                else:
                    self.mesh_derived_names.pop(target.id, None)
        for target in stmt.targets:
            self._assign_target(target, value_names, seed=seed, stmt=stmt, in_function=in_function)
        # PARAMS / CHECKS declarations (top level only, matching the executor)
        if not in_function:
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "PARAMS":
                    for key, loc in _dict_str_key_locs(stmt.value):
                        self.params.setdefault(key, loc)
                if isinstance(target, ast.Name) and target.id == "CHECKS":
                    self.consumed_names |= value_names

    def _assign_target(
        self,
        target: ast.expr,
        value_names: set[str],
        *,
        seed: bool,
        stmt: ast.stmt,
        in_function: bool,
    ) -> None:
        if isinstance(target, ast.Attribute):
            base = target.value
            if isinstance(base, ast.Name) and base.id == "part":
                self.part_attrs.setdefault(target.attr, (stmt.lineno, stmt.col_offset))
                if target.attr == "geometry":
                    self.has_geometry_assign = True
                    self.geometry_roots |= value_names
                else:
                    self.consumed_names |= value_names
            elif isinstance(base, ast.Name) and not in_function:
                # attribute mutation (x.label = ..., x.color = ...) feeds x
                self._bind_use(base.id, value_names, stmt=stmt)
            elif _root_is_part(base):
                # part.feature("x").attr = ... — feature metadata consumption
                self.consumed_names |= value_names
            return
        if in_function:
            return
        for name in _target_names(target):
            self._bind(name, stmt, value_names, seed=seed)

    def _visit_expr_stmt(self, stmt: ast.Expr, *, in_function: bool) -> None:
        call = stmt.value
        if not isinstance(call, ast.Call) or in_function:
            return
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            # method mutation on a binding: posts.append(make_post(x)) etc.
            arg_names: set[str] = set()
            for arg in call.args:
                arg_names |= _loaded_names(arg)
            for kw in call.keywords:
                arg_names |= _loaded_names(kw.value)
            self._bind_use(func.value.id, arg_names, stmt=stmt)

    def _bind(self, name: str, stmt: ast.stmt, uses: set[str], *, seed: bool) -> None:
        binding = self.bindings.setdefault(name, _Binding(line=stmt.lineno, col=stmt.col_offset))
        binding.uses |= uses - {name}
        binding.geometry_seed = binding.geometry_seed or seed

    def _bind_use(self, name: str, uses: set[str], *, stmt: ast.stmt) -> None:
        binding = self.bindings.setdefault(name, _Binding(line=stmt.lineno, col=stmt.col_offset))
        binding.uses |= uses - {name}


# ---------------------------------------------------------------------------
# individual lints


def _shadow_findings(facts: _Facts, hc_names: Iterable[str]) -> list[LintFinding]:
    findings: list[LintFinding] = []
    for name in shadowed_params(facts.params, hc_names):
        line, col = facts.params[name]
        findings.append(
            LintFinding(
                code="shadowed-param",
                severity="error",
                line=line,
                col=col,
                message=(
                    f"part PARAMS name {name!r} shadows an hc name — every tunable "
                    "has exactly one home (script contract §4); rename the part "
                    "param or drop it and read hc instead"
                ),
                name=name,
            )
        )
    return findings


def _unread_param_findings(facts: _Facts) -> list[LintFinding]:
    findings: list[LintFinding] = []
    for name, (line, col) in facts.params.items():
        if name not in facts.p_reads:
            findings.append(
                LintFinding(
                    code="unread-param",
                    severity="warning",
                    line=line,
                    col=col,
                    message=f"PARAMS declares {name!r} but the script never reads p.{name}",
                    name=name,
                )
            )
    return findings


def _unreferenced_tag_findings(facts: _Facts) -> list[LintFinding]:
    findings: list[LintFinding] = []
    for name, line, col, name_loc in facts.tag_calls:
        locs = facts.string_locs.get(name, [])
        if not any(loc != name_loc for loc in locs):
            findings.append(
                LintFinding(
                    code="unreferenced-tag",
                    severity="warning",
                    line=line,
                    col=col,
                    message=(
                        f"tag {name!r} is never referenced (no CHECKS selector, "
                        "part.feature() metadata, or other use names it)"
                    ),
                    name=name,
                )
            )
    return findings


def _missing_metadata_findings(facts: _Facts) -> list[LintFinding]:
    findings: list[LintFinding] = []
    for attr in REQUIRED_METADATA:
        if attr not in facts.part_attrs:
            findings.append(
                LintFinding(
                    code="missing-metadata",
                    severity="warning",
                    line=1,
                    col=0,
                    message=f"part.{attr} is never assigned (script contract §5.2/§9)",
                    name=attr,
                )
            )
    return findings


def _unlabeled_compound_findings(module: ast.Module) -> list[LintFinding]:
    findings: list[LintFinding] = []
    for node in ast.walk(module):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Compound"
        ):
            continue
        children = _compound_children(node)
        if children is None or len(children.elts) < 2:
            continue
        for position, element in enumerate(children.elts):
            anonymous = not (
                isinstance(element, ast.Name)
                or (isinstance(element, ast.Starred) and isinstance(element.value, ast.Name))
            )
            if anonymous:
                findings.append(
                    LintFinding(
                        code="unlabeled-compound",
                        severity="warning",
                        line=element.lineno,
                        col=element.col_offset,
                        message=(
                            f"child {position + 1} of this multi-solid Compound is "
                            "anonymous — bind it to a name or set .label so it "
                            "appears in the geometry tree (§5.1)"
                        ),
                    )
                )
    return findings


def _unreachable_geometry_findings(facts: _Facts) -> list[LintFinding]:
    if not facts.has_geometry_assign:
        return []  # missing part.geometry is a build error, not lint noise
    geometryish = _propagate_geometry(facts.bindings)
    reachable = _reach(
        facts.bindings,
        facts.geometry_roots | facts.tag_arg_names | facts.consumed_names,
    )
    findings: list[LintFinding] = []
    for name, binding in facts.bindings.items():
        if name in geometryish and name not in reachable:
            findings.append(
                LintFinding(
                    code="unreachable-geometry",
                    severity="warning",
                    line=binding.line,
                    col=binding.col,
                    message=(
                        f"{name!r} looks like geometry but is unreachable from "
                        "part.geometry — include it in the compound or remove it"
                    ),
                    name=name,
                )
            )
    return findings


# ---------------------------------------------------------------------------
# MESH_INGEST.md §4.3 — the syntactic half of the mesh-derived split


#: The build123d spellings that offset, hollow or blend a solid. Both the free
#: functions and the method forms, because a script may write either.
MESH_DERIVED_OPERATIONS: tuple[str, ...] = (
    "chamfer",
    "fillet",
    "offset",
    "offset_3d",
    "shell",
    "thicken",
)


def _mesh_derived_offset_findings(facts: _Facts) -> list[LintFinding]:
    """``mesh_derived_offset``: an offset/shell/fillet whose operand is a scan.

    **This rule is syntactic, and its reach is exactly one hop of single
    assignment.** It sees ``socket = mesh_to_solid(scan, …)`` followed by
    ``offset(socket, amount=2)`` and nothing subtler: put the solid in a list,
    return it from a helper, rebind it through a second name, or pass it
    through a boolean first, and this rule says nothing. That is stated here
    rather than in a release note because a lint that overclaims its reach is
    the same defect one level down from the one it is trying to catch.

    The reach it does have is not the enforcement. The enforcement is the
    ``BRepCheck_Analyzer`` gate in ``mesh_to_solid``, which withholds the object
    that would poison the operation, and
    :class:`hephaestus.geom.mesh_solid.MeshDerivedSolid`, which refuses the
    methods build123d's own free functions dispatch to. This rule is a warning
    on top of those, for the script a reader is looking at rather than the build
    they are running (``MESH_INGEST.md`` §4.3).
    """
    derived = facts.mesh_derived_names
    if not derived:
        return []
    findings: list[LintFinding] = []
    for call, operation in facts.mesh_operation_calls:
        operands: list[ast.expr] = [*call.args, *(keyword.value for keyword in call.keywords)]
        if isinstance(call.func, ast.Attribute):
            operands.append(call.func.value)
        for argument in operands:
            if isinstance(argument, ast.Name) and argument.id in derived:
                findings.append(
                    LintFinding(
                        code="mesh_derived_offset",
                        severity="warning",
                        line=call.lineno,
                        col=call.col_offset,
                        message=(
                            f"{operation}() operand {argument.id!r} traces by single "
                            "assignment to a mesh_to_solid result. Offsetting a "
                            "mesh-derived solid was measured returning a sealed, "
                            "genus-0, plausible solid whose volume is five million "
                            "times too small (MESH_INGEST.md §4.2). Section the scan "
                            "and author geometry through the sections instead (§5.2). "
                            "This rule is syntactic and defeatable by indirection — it "
                            "is a warning, never a guarantee."
                        ),
                        name=argument.id,
                    )
                )
    return findings


# ---------------------------------------------------------------------------
# VALIDATION.md §2 — ledger-sourced thresholds


def _comments_by_line(source: str) -> dict[int, str]:
    """``{line: comment text}`` for every comment token in the source."""
    comments: dict[int, str] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                comments[token.start[0]] = token.string
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # The module already parsed; a tokenizer disagreement means no citations
        # are visible, which fails toward reporting rather than toward silence.
        return comments
    return comments


def _citation_re(ledger_ids: Iterable[str]) -> re.Pattern[str]:
    """Match any ledger id verbatim (``_`` counts as a boundary: ``y_env_R2``)."""
    ids = sorted({entry for entry in ledger_ids if entry}, key=len, reverse=True)
    if not ids:
        return _NO_CITATION_RE
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(i) for i in ids) + r")\b")


def _checks_dicts(module: ast.Module) -> list[ast.Dict]:
    """Every top-level ``CHECKS = {...}`` mapping literal."""
    out: list[ast.Dict] = []
    for stmt in module.body:
        if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Dict):
            continue
        if any(isinstance(t, ast.Name) and t.id == "CHECKS" for t in stmt.targets):
            out.append(stmt.value)
    return out


def _numeric_literals(node: ast.AST) -> list[ast.Constant]:
    """Non-boolean int/float constants under ``node``, excluding index literals.

    A subscript index (``m.bbox("part")[1]``) selects an axis; it is not a
    threshold and has nothing to cite.
    """
    indices: set[int] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Subscript):
            indices.update(id(sub) for sub in ast.walk(inner.slice))
    return [
        inner
        for inner in ast.walk(node)
        if isinstance(inner, ast.Constant)
        and not isinstance(inner.value, bool)
        and isinstance(inner.value, int | float)
        and id(inner) not in indices
    ]


def _unsourced_constant_findings(
    module: ast.Module, source: str, ledger_ids: Iterable[str]
) -> list[LintFinding]:
    """VALIDATION.md §2: every ``CHECKS`` threshold must cite a ledger entry.

    A literal is *cited* when a ledger id appears either in a comment on the
    literal's own line (the trailing-comment form, ``<= 40.0  # R3``) or in the
    check's own name in the map (``"y_envelope_R3"``). Nothing else counts:
    a threshold whose provenance is not written down next to it is precisely the
    self-referential spec this stage exists to break.
    """
    comments = _comments_by_line(source)
    citation = _citation_re(ledger_ids)
    findings: list[LintFinding] = []
    for checks in _checks_dicts(module):
        for key, value in zip(checks.keys, checks.values, strict=True):
            name: str | None = None
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                name = key.value
            key_cited = name is not None and bool(citation.search(name))
            for literal in _numeric_literals(value):
                comment = comments.get(literal.lineno, "")
                if key_cited or citation.search(comment):
                    continue
                findings.append(
                    LintFinding(
                        code="unsourced_constant",
                        severity="warning",
                        line=literal.lineno,
                        col=literal.col_offset,
                        message=(
                            f"CHECKS threshold {literal.value!r} cites no requirement-ledger "
                            "entry — add a trailing '# <id>' comment or name the check after "
                            "the entry it tests (VALIDATION.md §2)"
                        ),
                        name=name,
                    )
                )
    return findings


# ---------------------------------------------------------------------------
# PARTS_STORE.md §6.3 / §7.4 — component claims and the declared datasheet join


@dataclass(frozen=True)
class ComponentDatum:
    """One declared claim value of one store component (``PARTS_STORE.md`` §6.1).

    A claim sample is a pair, and both coordinates are vendor-asserted numbers:
    an operating point retyped into a ``CHECKS`` threshold is as unsourced as the
    torque read off against it.
    """

    value: float
    component: str
    claim: str


@dataclass(frozen=True)
class ComponentClaimFacts:
    """What ``datasheet_digest_mismatch`` needs to know about one component.

    Injected rather than read, so this module stays AST/JSON analysis with no
    registry import: the caller resolves the pinned registries once and hands
    over the join's right-hand side. ``datasheet_sha256`` is ``None`` only for a
    component with no ``datasheet`` block, which §6.1's first closure rule makes
    unreachable for any component that declares a claim — the field is optional
    here because this function must stay total over whatever it is given, not
    because the state is expected.
    """

    claim_ids: frozenset[str]
    datasheet_sha256: str | None


#: Claim values carrying no information for the §6.3 match: every ``CHECKS`` map
#: contains zeros, so a claim sample at the origin would report every one of them
#: and the rule would be noise rather than evidence. A NAMED limit, not a silent
#: one: a threshold that really is a retyped zero is not caught here.
_UNINFORMATIVE_CLAIM_VALUES: frozenset[float] = frozenset({0.0})


def _uncited_component_datum_findings(
    module: ast.Module,
    source: str,
    ledger_ids: Iterable[str],
    component_data: Sequence[ComponentDatum],
) -> list[LintFinding]:
    """``PARTS_STORE.md`` §6.3: a retyped vendor number in ``CHECKS``, uncited.

    ``instance_store_part`` hands a component's ``claims`` to the model as
    reference material, and §6 is explicit that nothing in Hephaestus can
    evaluate one. The failure mode that leaves is not evaluation, it is
    *transcription*: the model reads 0.44 out of the tool result and writes it
    into a ``CHECKS`` predicate, where it now looks exactly like a number the
    harness derived. This rule catches that, and the citation is the escape: a
    ledger entry recording the datum (which §7.4 makes a citation of the
    datasheet reference) is named beside the literal, and the finding stops.

    It is deliberately *narrower* than ``unsourced_constant``, which already
    reports any uncited threshold. This one names the component and claim the
    number came from, which is what turns "cite something" into "cite this".
    Both fire on the same literal when both apply; they say different things.
    """
    comments = _comments_by_line(source)
    citation = _citation_re(ledger_ids)
    by_value: dict[float, ComponentDatum] = {}
    for datum in component_data:
        if datum.value in _UNINFORMATIVE_CLAIM_VALUES:
            continue
        # First declaration wins, so the report is stable when two components
        # happen to assert the same number.
        by_value.setdefault(float(datum.value), datum)
    findings: list[LintFinding] = []
    for checks in _checks_dicts(module):
        for key, value in zip(checks.keys, checks.values, strict=True):
            name: str | None = None
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                name = key.value
            key_cited = name is not None and bool(citation.search(name))
            for literal in _numeric_literals(value):
                datum = by_value.get(float(cast("int | float", literal.value)))
                if datum is None:
                    continue
                comment = comments.get(literal.lineno, "")
                if key_cited or citation.search(comment):
                    continue
                findings.append(
                    LintFinding(
                        code="uncited_component_datum",
                        severity="warning",
                        line=literal.lineno,
                        col=literal.col_offset,
                        message=(
                            f"CHECKS threshold {literal.value!r} is the declared value of "
                            f"claim {datum.claim!r} of store component {datum.component!r} "
                            "and cites no requirement-ledger entry — a vendor assertion "
                            "retyped into a predicate reads as something the harness "
                            "derived. Record it as a ledger entry citing the datasheet "
                            "reference, then name that entry here (PARTS_STORE.md §6.3)"
                        ),
                        name=name,
                    )
                )
    return findings


def lint_component_citations(
    entries: Sequence[Mapping[str, Any]],
    *,
    reference_digests: Mapping[str, str],
    components: Mapping[str, ComponentClaimFacts],
) -> tuple[LintFinding, ...]:
    """``PARTS_STORE.md`` §7.4: the one cross-system provenance join, both ways.

    For each ledger entry whose ``cite`` names component claim ``C`` in component
    ``K`` **and** reference ``R``, ``datasheet_digest_mismatch`` fires **iff**
    ``ReferenceEntry(R).sha256 != K.datasheet.sha256`` — same document, different
    bytes, which is the revision drift that silently poisons transcribed numbers.

    The negative half is the load-bearing one. An earlier draft of §7.4 proposed
    to *infer* the join by selecting the candidate reference by ``sha256``
    equality and then reporting a mismatch if the digests differed: a set defined
    by equality contains no unequal member, so the rule could never fire, and no
    pytest could be written to it. Read the other way it fired on every project
    carrying any unrelated drawing. So the join is **operator-declared** — the
    ledger cite names it — and this rule is silent whenever no entry does: an
    unrelated registered reference whose digest differs from some component's
    produces no finding, ever, and nothing is inferred from the mere co-presence
    of a reference and a component (G11C clause 7).

    ``reference_digests`` maps a registered reference name to its ``sha256:…``
    payload digest; ``components`` maps a component id to its claim ids and its
    datasheet digest. A cite naming a reference this project does not carry is
    already ``unsourced_requirement`` from :func:`lint_requirements`, so it is
    skipped here rather than reported twice.
    """
    findings: list[LintFinding] = []
    for index, entry in enumerate(entries):
        raw_cite = entry.get("cite")
        if not isinstance(raw_cite, Mapping):
            continue
        cite = cast("Mapping[str, Any]", raw_cite)
        component_id = cite.get("component")
        claim_id = cite.get("claim")
        if not isinstance(component_id, str) or not isinstance(claim_id, str):
            # Neither field, or half of one — the ledger op refuses the half case
            # with `incomplete_component_cite` before it can be stored, and a
            # citation carrying neither declares no join to check.
            continue
        entry_id = str(entry.get("id", f"#{index}"))
        reference = str(cite.get("reference", ""))
        digest = reference_digests.get(reference)
        if digest is None:
            continue
        facts = components.get(component_id)
        if facts is None or claim_id not in facts.claim_ids or facts.datasheet_sha256 is None:
            findings.append(
                LintFinding(
                    code="unsourced_requirement",
                    severity="error",
                    line=0,
                    col=0,
                    message=(
                        f"requirement {entry_id} cites claim {claim_id!r} of store component "
                        f"{component_id!r}, which the pinned registries do not carry with "
                        "that claim and a datasheet — the citation resolves to nothing "
                        "(PARTS_STORE.md §7.4)"
                    ),
                    name=entry_id,
                )
            )
            continue
        if digest == facts.datasheet_sha256:
            continue
        findings.append(
            LintFinding(
                code="datasheet_digest_mismatch",
                severity="error",
                line=0,
                col=0,
                message=(
                    f"requirement {entry_id} transcribes claim {claim_id!r} of component "
                    f"{component_id!r} from reference {reference!r}, but the registered "
                    f"reference is {digest} while the component's datasheet pointer names "
                    f"{facts.datasheet_sha256} — same document, different bytes. One of them "
                    "is a different revision, and the numbers taken from it may not be the "
                    "numbers this component declares (PARTS_STORE.md §7.4)"
                ),
                name=entry_id,
            )
        )
    return tuple(findings)


def _normalize(text: str) -> str:
    """Whitespace-collapsed, case-folded text for substring citation matching."""
    return " ".join(text.split()).casefold()


def lint_requirements(
    entries: Sequence[Mapping[str, Any]],
    request: str,
    *,
    references: Mapping[str, Sequence[str]] | None = None,
    image_references: Sequence[str] | None = None,
) -> tuple[LintFinding, ...]:
    """VALIDATION.md §2 / INGEST.md §2: a ``specified`` entry must cite something real.

    ``entries`` are ledger entries as plain JSON objects (``id``/``source``/
    ``quote``/``cite``); ``request`` is the original request text. Comparison
    collapses whitespace and case so a quote spanning a line break still
    matches, and nothing else is forgiven — an entry whose quote is absent from
    the request is a fabricated citation, reported as an ``error``.

    An entry may instead carry an ``INGEST.md`` §2 ``cite``
    (``{reference, page?, quote}``), because a real spec often lives on the
    drawing rather than in the prompt. Then:

    * a **document** citation is verified exactly like a prompt quote, against
      the reference's extracted text passed in ``references`` (``{name: pages}``,
      page 1 first) — a quote that is not there is the same ``error``;
    * an **image** citation is *unverifiable here by construction*: no text
      exists to match. It is reported as ``unverifiable_citation`` (a warning,
      not a pass) precisely so it is routed onward — ``VALIDATION.md`` §5's
      termination reviewer verifies it through the vision channel.

    Findings carry ``line=0``: a ledger entry has no position in a source file.
    """
    haystack = _normalize(request)
    pages_by_name = {name: list(pages) for name, pages in (references or {}).items()}
    images = set(image_references or ())
    findings: list[LintFinding] = []
    for index, entry in enumerate(entries):
        if str(entry.get("source", "")) != "specified":
            continue
        entry_id = str(entry.get("id", f"#{index}"))
        raw_cite = entry.get("cite")
        if isinstance(raw_cite, Mapping):
            finding = _lint_cite(
                entry_id, cast("Mapping[str, Any]", raw_cite), pages_by_name, images
            )
            if finding is not None:
                findings.append(finding)
            continue
        raw_quote = entry.get("quote")
        quote = "" if raw_quote is None else str(raw_quote)
        if quote.strip() and _normalize(quote) in haystack:
            continue
        detail = "has no quote" if not quote.strip() else f"quote {quote!r} is not in the request"
        findings.append(
            LintFinding(
                code="unsourced_requirement",
                severity="error",
                line=0,
                col=0,
                message=(
                    f"requirement {entry_id} claims source='specified' but {detail} — "
                    "it is an assumption, not a specification (VALIDATION.md §2)"
                ),
                name=entry_id,
            )
        )
    return tuple(findings)


def _lint_cite(
    entry_id: str,
    cite: Mapping[str, Any],
    pages_by_name: Mapping[str, Sequence[str]],
    images: Container[str],
) -> LintFinding | None:
    """Verify one ``INGEST.md`` §2 reference citation (``None`` when it holds)."""
    name = str(cite.get("reference", ""))
    quote = str(cite.get("quote") or "")
    raw_page = cite.get("page")
    page = raw_page if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
    if name in images:
        return LintFinding(
            code="unverifiable_citation",
            severity="warning",
            line=0,
            col=0,
            message=(
                f"requirement {entry_id} cites the image reference {name!r}, which has no "
                "extracted text — the termination reviewer must confirm it on the vision "
                "channel (INGEST.md §2)"
            ),
            name=entry_id,
        )
    pages = pages_by_name.get(name)
    if pages is None:
        return LintFinding(
            code="unsourced_requirement",
            severity="error",
            line=0,
            col=0,
            message=(
                f"requirement {entry_id} cites reference {name!r}, which this project does "
                "not carry — it is an assumption, not a specification (INGEST.md §2)"
            ),
            name=entry_id,
        )
    if not quote.strip():
        return LintFinding(
            code="unsourced_requirement",
            severity="error",
            line=0,
            col=0,
            message=(
                f"requirement {entry_id} cites {name!r} but quotes nothing from it (INGEST.md §2)"
            ),
            name=entry_id,
        )
    # A page number narrows the search; without one the whole document counts.
    if page is not None and 1 <= page <= len(pages):
        candidates = [pages[page - 1]]
    elif page is not None:
        return LintFinding(
            code="unsourced_requirement",
            severity="error",
            line=0,
            col=0,
            message=(
                f"requirement {entry_id} cites {name!r} page {page}, which does not exist "
                f"({len(pages)} page(s)) (INGEST.md §2)"
            ),
            name=entry_id,
        )
    else:
        candidates = list(pages)
    needle = _normalize(quote)
    if any(needle in _normalize(text) for text in candidates):
        return None
    where = "" if page is None else f" page {page}"
    return LintFinding(
        code="unsourced_requirement",
        severity="error",
        line=0,
        col=0,
        message=(
            f"requirement {entry_id} claims source='specified' but quote {quote!r} is not in "
            f"{name!r}{where} — it is an assumption, not a specification (INGEST.md §2)"
        ),
        name=entry_id,
    )


def requirement_entries(document: Any) -> list[Mapping[str, Any]]:
    """Ledger entries from either a bare list or a stored generation document."""
    if isinstance(document, list):
        return [
            cast("Mapping[str, Any]", item)
            for item in cast("list[Any]", document)
            if isinstance(item, dict)
        ]
    if isinstance(document, dict):
        return requirement_entries(cast("Mapping[str, Any]", document).get("entries", []))
    return []


def checks_thresholds(source: str, *, filename: str = PART_FILENAME) -> tuple[float, ...]:
    """Every numeric threshold literal in the script's ``CHECKS`` predicates.

    The same literals ``unsourced_constant`` reports on, without the citation
    question: ``VALIDATION.md`` §4 compares them (as dimensions the script
    itself claims) against the numbers in the original request. Unparseable
    source yields ``()`` — the caller is critiquing a build, not linting.
    """
    try:
        module = ast.parse(source, filename=filename)
    except SyntaxError:
        return ()
    values: dict[float, None] = {}
    for checks in _checks_dicts(module):
        for value in checks.values:
            for literal in _numeric_literals(value):
                values.setdefault(float(cast("int | float", literal.value)))
    return tuple(values)


# ---------------------------------------------------------------------------
# graph helpers


def _propagate_geometry(bindings: dict[str, _Binding]) -> set[str]:
    geometryish = {name for name, binding in bindings.items() if binding.geometry_seed}
    changed = True
    while changed:
        changed = False
        for name, binding in bindings.items():
            if name not in geometryish and binding.uses & geometryish:
                geometryish.add(name)
                changed = True
    return geometryish


def _reach(bindings: dict[str, _Binding], roots: set[str]) -> set[str]:
    reachable: set[str] = set()
    stack = [name for name in roots if name in bindings]
    while stack:
        name = stack.pop()
        if name in reachable:
            continue
        reachable.add(name)
        stack.extend(use for use in bindings[name].uses if use in bindings)
    return reachable


# ---------------------------------------------------------------------------
# small AST utilities


def _is_public(name: str) -> bool:
    return bool(name) and not name.startswith("_") and name != "PARAMS"


def _target_names(target: ast.expr) -> tuple[str, ...]:
    if isinstance(target, ast.Name):
        return (target.id,)
    if isinstance(target, ast.Tuple | ast.List):
        names: list[str] = []
        for element in target.elts:
            names.extend(_target_names(element))
        return tuple(names)
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return ()


def _loaded_names(node: ast.AST) -> set[str]:
    return {
        inner.id
        for inner in ast.walk(node)
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)
    }


def _has_geometry_call(node: ast.AST) -> bool:
    return any(
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Name)
        and inner.func.id in GEOMETRY_CALLS
        for inner in ast.walk(node)
    )


def _body_has_geometry_call(stmt: ast.stmt) -> bool:
    return _has_geometry_call(stmt)


def _dict_str_keys(node: ast.expr) -> tuple[str, ...]:
    return tuple(key for key, _ in _dict_str_key_locs(node))


def _dict_str_key_locs(node: ast.expr) -> tuple[tuple[str, tuple[int, int]], ...]:
    if not isinstance(node, ast.Dict):
        return ()
    out: list[tuple[str, tuple[int, int]]] = []
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            out.append((key.value, (key.lineno, key.col_offset)))
    return tuple(out)


def _compound_children(call: ast.Call) -> ast.List | None:
    """The literal children list of a ``Compound(...)`` call, if statically visible."""
    for keyword in call.keywords:
        if keyword.arg == "children":
            return keyword.value if isinstance(keyword.value, ast.List) else None
    if call.args and isinstance(call.args[0], ast.List):
        return call.args[0]
    return None


def _root_is_part(node: ast.expr) -> bool:
    current: ast.expr = node
    while True:
        if isinstance(current, ast.Attribute):
            current = current.value
        elif isinstance(current, ast.Call):
            current = current.func
        elif isinstance(current, ast.Name):
            return current.id == "part"
        else:
            return False
